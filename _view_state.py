# SPDX-License-Identifier: GPL-3.0-or-later
"""Read and restore project views while Blender keeps its current windows."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import bpy


_REGION_FIELDS = (
    "view_location", "view_rotation", "view_distance", "view_perspective",
    "view_camera_zoom", "view_camera_offset",
)
_OPTIONAL_REGION = {"view_camera_roll": 0.0, "use_view_flip_x": False}
_SPACE_DEFAULTS = {
    "clip_start": 0.01, "clip_end": 1000.0, "lens": 50.0, "show_gizmo": True,
    "use_render_border": False, "render_border_min_x": 0.0, "render_border_min_y": 0.0,
    "render_border_max_x": 1.0, "render_border_max_y": 1.0,
}
# Only viewport properties belong here. Never assign the scene's render
# settings or a project-wide material while restoring an editor.
_DISPLAY = {
    "overlay": (
        "show_overlays", "show_floor", "show_ortho_grid", "show_axis_x", "show_axis_y",
        "show_axis_z", "show_cursor", "show_text", "show_stats", "show_outline_selected",
        "show_relationship_lines", "show_extras", "show_bones", "show_wireframes",
        "show_face_orientation", "show_camera_guides", "show_camera_passepartout",
    ),
    "shading": (
        "type", "light", "color_type", "wireframe_color_type", "show_backface_culling",
        "single_color", "background_type", "background_color", "object_outline_color",
        "show_xray", "xray_alpha", "show_xray_wireframe", "xray_alpha_wireframe",
        "show_cavity", "show_shadows", "use_scene_world", "use_scene_lights",
    ),
}
_EDITORS = {"IMAGE_EDITOR": ("image", "images"), "TEXT_EDITOR": ("text", "texts")}


def _id_key(data):
    if data is None:
        return None
    return data.name, data.library.filepath if data.library else None


def _areas(screen):
    return sorted((area for area in screen.areas if area.type == "VIEW_3D"),
                  key=lambda area: (-area.y, area.x))


def _spaces(screen, types):
    # Changing an area's editor type leaves the previous space in its stack.
    # That space is still shared across load_ui=False file loads.
    for area in sorted(screen.areas, key=lambda a: (-a.y, a.x)):
        for space in area.spaces:
            if space.type in types:
                yield area, space


def _regions(space):
    return tuple(space.region_quadviews) or (space.region_3d,)


def _region_values(region):
    values = {}
    for name in _REGION_FIELDS:
        value = getattr(region, name)
        values[name] = value if isinstance(value, (float, str)) else tuple(value)
    for name in _OPTIONAL_REGION:
        if hasattr(region, name):
            values[name] = getattr(region, name)
    if region.use_clip_planes:
        values["clip_planes"] = tuple(tuple(plane) for plane in region.clip_planes)
    return values


def _display_values(space):
    for group, names in _DISPLAY.items():
        settings = getattr(space, group)
        for name in names:
            # Older Blender releases expose an invalid wire color enum for
            # some dormant workspaces, even in factory startup files.
            if name == "wireframe_color_type" and bpy.app.version < (5, 0, 0):
                continue
            value = getattr(settings, name, None)
            if value is not None:
                yield group, name, value if isinstance(value, (bool, str, float)) else tuple(value)


def _restore_display(space, view):
    for group, name, current in _display_values(space):
        target = getattr(space, group)
        value = view.get(group, {}).get(name)
        if value is None:
            prop = target.bl_rna.properties[name]
            if group == "overlay":
                # Legacy RNA lists all flags as False even when startup
                # enables them. A blank tab should still show the grid.
                value = name not in {"show_stats", "show_axis_z", "show_wireframes", "show_face_orientation"}
            else:
                value = tuple(prop.default_array) if isinstance(current, tuple) else prop.default
        if current != value:
            try:
                setattr(target, name, value)
            except (TypeError, ValueError, RuntimeError):
                # A shading mode may be unavailable with a different engine.
                # This must not prevent restoring the rest of the tab.
                if group == "shading" and name == "type":
                    target.type = "SOLID"


def _editor_values(screen):
    result = {}
    for area, space in _spaces(screen, _EDITORS):
        field, _ = _EDITORS[space.type]
        item = {"area": area.as_pointer(), "data": _id_key(getattr(space, field))}
        if field == "image":
            item["pin"] = space.use_image_pin
        else:
            item["top"] = space.top
        result.setdefault(space.type, []).append(item)
    return result


def _restore_editors(screen, saved, live):
    # Resolve keys only in the newly loaded Main. No pointers, text contents
    # or image pixels from a departing file may be reused here.
    offsets = {}
    for area, space in _spaces(screen, _EDITORS):
        kind = space.type
        index = offsets.get(kind, 0)
        offsets[kind] = index + 1
        items = saved.get(kind, ())
        item = items[index] if index < len(items) else {}
        if live:
            item = next((i for i in items if i["area"] == area.as_pointer()), {})
        field, collection = _EDITORS[kind]
        key = item.get("data")
        data = getattr(bpy.data, collection).get(tuple(key)) if key else None
        if field == "text" and space.use_live_edit:
            # Live Edit is never trusted across a file boundary.
            space.use_live_edit = False
        if getattr(space, field) != data:
            setattr(space, field, data)
        if field == "image":
            space.use_image_pin = bool(data and item.get("pin"))
        elif data is not None:
            space.top = item.get("top", 0)


def _local_objects(context, window, area, space):
    if not space.local_view:
        return []
    region = next((region for region in area.regions if region.type == "WINDOW"), None)
    with context.temp_override(window=window, area=area, region=region):
        # Use the evaluated objects for this window's view layer. The original
        # objects can still carry isolation bits from a different view layer.
        graph = context.evaluated_depsgraph_get()
        return [_id_key(obj) for obj in window.view_layer.objects if obj.evaluated_get(graph).local_view_get(space)]


def _collection_tree(siblings, parent=()):
    # The native hide-collection operator numbers siblings before descending
    # into each sibling's children in order.
    entries = [(parent + (_id_key(collection.collection),), collection) for collection in siblings]
    yield from entries
    for path, collection in entries:
        yield from _collection_tree(collection.children, path)


def _local_collections(context, window, area, space):
    if not space.use_local_collections:
        return None
    region = next((region for region in area.regions if region.type == "WINDOW"), None)
    with context.temp_override(window=window, area=area, region=region):
        root = window.view_layer.layer_collection
        return [(path, collection.visible_get()) for path, collection in _collection_tree((root,))
                if len(path) > 1 and not collection.exclude]


def _restore_local_collections(context, window, area, space, states):
    enabled = states is not None
    if not enabled and not space.use_local_collections:
        return
    region = next((region for region in area.regions if region.type == "WINDOW"), None)
    if region is None:
        return
    with context.temp_override(window=window, area=area, region=region):
        if context.space_data != space:
            return
        if space.use_local_collections != enabled:
            space.use_local_collections = enabled
        # The same operator also changes global visibility outside this mode.
        if not space.use_local_collections or not states or not bpy.ops.object.hide_collection.poll():
            return
        root = window.view_layer.layer_collection
        collections = {path: (index, collection)
                       for index, (path, collection) in enumerate(_collection_tree((root,))) if index}
        for path, visible in states:
            entry = collections.get(tuple(tuple(key) for key in path))
            if entry is not None:
                index, collection = entry
                if not collection.exclude and collection.visible_get() != visible:
                    bpy.ops.object.hide_collection("EXEC_DEFAULT", False, collection_index=index, toggle=True)


def _screen_views(context, screen, window=None):
    views = []
    for area, space in _spaces(screen, {"VIEW_3D"}):
        view = {
            "area": area.as_pointer(),
            "hidden": space != area.spaces.active,
            "regions": [_region_values(region) for region in _regions(space) if region is not None],
            "camera": _id_key(space.camera) if space.use_local_camera else None,
            "lock_camera": space.lock_camera,
            "lock_object": _id_key(space.lock_object),
            "lock_bone": space.lock_bone,
            "lock_cursor": space.lock_cursor,
            "settings": {name: getattr(space, name) for name in _SPACE_DEFAULTS},
            "visibility": {name: getattr(space, name) for name in _visibility_fields(space)},
        }
        for group, name, value in _display_values(space):
            view.setdefault(group, {})[name] = value
        if window is not None and not view["hidden"]:
            # Only a visible screen has a valid context for isolation operators.
            view["local_collections"] = _local_collections(context, window, area, space)
            view["local_objects"] = _local_objects(context, window, area, space)
        views.append(view)
    return views


def _other_screens(windows):
    visible = {window.screen for window in windows}
    return (screen for screen in bpy.data.screens
            if screen not in visible and not screen.is_temporary and screen.library is None)


def capture(context):
    """Snapshot plain values only. A file load invalidates Blender's RNA objects."""
    states = []
    for window in context.window_manager.windows:
        if window.screen is None or window.screen.is_temporary:
            continue
        states.append({
            "window": window.as_pointer(),
            "screen": window.screen.name,
            "scene": _id_key(window.scene),
            "layer": window.view_layer.name,
            "views": _screen_views(context, window.screen, window),
        })
    if states:
        # load_ui=False also retains screens on the other workspace tabs.
        # Leaving these out made their views follow whichever file was last open.
        states[0]["other_screens"] = {
            screen.name: _screen_views(context, screen)
            for screen in _other_screens(context.window_manager.windows)
        }
        states[0]["editors"] = {
            screen.name: _editor_values(screen) for screen in bpy.data.screens
            if not screen.is_temporary and screen.library is None
        }
    return states


def startup_file():
    template = bpy.context.preferences.app_template
    path = bpy.utils.user_resource("CONFIG", path=os.path.join(template, "startup.blend"))
    if os.path.isfile(path):
        return path
    if template:
        for folder in bpy.utils.app_template_paths(path=template):
            path = os.path.join(folder, "startup.blend")
            if os.path.isfile(path):
                return path
    return ""


class SavedViewReader:
    """Read a project's saved view in a second, windowless Blender.

    Blender can read view settings from compressed and older files without
    applying their window layout in the running editor. The reader runs beside
    the main load so a tab never waits for it, and never executes scripts
    from the selected file.
    """

    TIMEOUT = 30.0

    def __init__(self, path):
        self.path = path
        self.views = None
        self.baseline = None
        self._started = time.monotonic()
        self._directory = None
        self._process = None
        binary = bpy.app.binary_path
        if not binary or not os.path.isfile(binary) or not os.access(binary, os.X_OK):
            # No Blender to start: the scene is framed instead.
            self.views = []
            return
        try:
            self._directory = tempfile.TemporaryDirectory(
                prefix="project-tabs-view-", ignore_cleanup_errors=True
            )
            self._output = os.path.join(self._directory.name, "view.json")
            command = [binary, "--background", "--factory-startup", "--disable-autoexec",
                       "-t", "1", "--python-exit-code", "37", "--python", __file__, "--", path, self._output]
            nice = shutil.which("nice") if os.name == "posix" else None
            if nice:
                # Give way to the Blender the user is working in.
                command = [nice, "-n", "10", *command]
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)),
            )
        except OSError:
            self.close()

    @property
    def done(self):
        return self.views is not None

    def poll(self, wait=0.0):
        """Return the saved views once the reader has finished, else None."""
        if self.views is not None:
            return self.views
        try:
            code = self._process.wait(timeout=wait) if wait > 0.0 else self._process.poll()
        except subprocess.TimeoutExpired:
            code = None
        if code is None:
            if time.monotonic() - self._started > self.TIMEOUT:
                self.close()
            return self.views
        views = []
        if code == 0:
            try:
                with open(self._output, encoding="utf-8") as stream:
                    views = json.load(stream)
                for state in views:
                    state.pop("window", None)
            except (OSError, ValueError, AttributeError):
                views = []
        self.views = views
        self.close()
        return self.views

    def close(self):
        process, self._process = self._process, None
        if process is not None and process.poll() is None:
            try:
                process.kill()
                process.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self._directory is not None:
            self._directory.cleanup()
            self._directory = None
        if self.views is None:
            self.views = []


def signature(context):
    """A cheap fingerprint of every 3D view, to tell if the user has navigated."""
    values = []
    for window in context.window_manager.windows:
        if window.screen is None or window.screen.is_temporary:
            continue
        values.append((window.as_pointer(), window.screen.as_pointer(), _id_key(window.scene),
                       window.view_layer.name, _id_key(window.scene.camera)))
    for screen in bpy.data.screens:
        if screen.is_temporary or screen.library is not None:
            continue
        for area, editor in _spaces(screen, _EDITORS):
            field, _ = _EDITORS[editor.type]
            values.append((area.as_pointer(), editor.type, _id_key(getattr(editor, field)),
                           editor.use_image_pin if field == "image" else editor.top))
        for area, space in _spaces(screen, {"VIEW_3D"}):
            values.append((area.as_pointer(), area.type, _id_key(space.camera), space.use_local_camera,
                           space.lock_camera, _id_key(space.lock_object), space.lock_bone,
                           space.lock_cursor, bool(space.local_view), space.use_local_collections,
                           tuple(getattr(space, name) for name in _SPACE_DEFAULTS),
                           tuple(value for _, _, value in _display_values(space)),
                           tuple(getattr(space, name) for name in _visibility_fields(space))))
            for region in _regions(space):
                if region is not None:
                    values.append((
                        tuple(round(value, 4) for value in region.view_location),
                        tuple(round(value, 4) for value in region.view_rotation),
                        round(region.view_distance, 4), region.view_perspective,
                        region.view_camera_zoom, tuple(region.view_camera_offset),
                        tuple(getattr(region, name, None) for name in _OPTIONAL_REGION),
                        region.use_clip_planes,
                    ))
    return tuple(values)


def _visibility_fields(space):
    return (prop.identifier for prop in space.bl_rna.properties
            if prop.identifier.startswith(("show_object_viewport_", "show_object_select_")))


def _restore_local_view(context, window, area, space, members):
    if not space.local_view and not members:
        return
    region = next((region for region in area.regions if region.type == "WINDOW"), None)
    if region is None:
        return
    layer = window.view_layer
    previous = {obj for obj in layer.objects if obj.select_get(view_layer=layer)}
    active = layer.objects.active
    with context.temp_override(window=window, area=area, region=region):
        try:
            if not bpy.ops.view3d.localview.poll():
                return
            if space.local_view:
                bpy.ops.view3d.localview(frame_selected=False)
            if not members:
                return
            layer_objects = set(layer.objects)
            objects = (bpy.data.objects.get(tuple(key)) for key in members)
            local = {obj for obj in objects if obj in layer_objects and obj.visible_get(view_layer=layer, viewport=space)}
            if local:
                _select(layer, local)
                bpy.ops.view3d.localview(frame_selected=False)
        finally:
            _select(layer, previous)
            if layer.objects.active != active:
                layer.objects.active = active


def _select(layer, selection):
    for obj in layer.objects:
        selected = obj in selection
        if obj.select_get(view_layer=layer) != selected:
            obj.select_set(selected, view_layer=layer)


def _restore_area(context, window, area, space, view, visible=True):
    space.lock_camera = False
    visibility = view.get("visibility", {})
    fields = tuple(_visibility_fields(space))
    local = view.get("local_objects", ())
    try:
        settings = view.get("settings", {})
        _restore_display(space, view)
        for name, default in _SPACE_DEFAULTS.items():
            value = settings.get(name, default)
            if getattr(space, name) != value:
                setattr(space, name, value)
        isolating = bool(space.local_view or local)
        for name in fields:
            value = True if isolating else visibility.get(name, True)
            if getattr(space, name) != value:
                setattr(space, name, value)
        if visible:
            _restore_local_view(context, window, area, space, ())
            _restore_local_collections(context, window, area, space, view.get("local_collections"))
        _restore_view_geometry(context, window, area, space, view, frame=visible)
        # Blender remembers the pre-isolation view when entering Local View.
        # Seed it with this project so exiting isolation cannot jump to the
        # departing project's view.
        if visible and local:
            _restore_local_view(context, window, area, space, local)
            _restore_view_geometry(context, window, area, space, view)
    finally:
        for name in fields:
            value = visibility.get(name, True)
            if getattr(space, name) != value:
                setattr(space, name, value)
        space.lock_camera = view.get("lock_camera", False)
        area.tag_redraw()


def _restore_view_geometry(context, window, area, space, view, *, frame=True):
    camera = _scene_object(window.scene, view.get("camera"))
    use_local = camera is not None and camera.type == "CAMERA"
    camera = camera if use_local else window.scene.camera
    # Assigning space.camera in scene-camera mode changes scene.camera too.
    # Bind only through local mode, including on offscreen workspace screens.
    if space.camera != camera:
        space.use_local_camera = True
        space.camera = camera
    if space.use_local_camera != use_local:
        space.use_local_camera = use_local
    locked = _scene_object(window.scene, view.get("lock_object"))
    space.lock_object = locked
    space.lock_bone = view.get("lock_bone", "") if locked is not None else ""
    space.lock_cursor = view.get("lock_cursor", False)

    views = view.get("regions", ())
    regions = _regions(space)
    if len(regions) == 1:
        # Blender stores the primary camera region last in a quad view.
        views = views[-1:]
    for index, region in enumerate(regions):
        if region is None:
            continue
        keep_axis = region.lock_rotation and len(views) < len(regions)
        for name, default in _OPTIONAL_REGION.items():
            if hasattr(region, name):
                setattr(region, name, default)
        if views:
            saved = views[min(index, len(views) - 1)]
            for name, value in saved.items():
                if name in _OPTIONAL_REGION and not hasattr(region, name):
                    continue
                if keep_axis and name in {"view_rotation", "view_perspective"}:
                    continue
                if name == "view_perspective" and value == "CAMERA" and camera is None:
                    value = "PERSP"
                setattr(region, name, value)
            region.use_clip_planes = "clip_planes" in saved
        else:
            region.view_location = (0.0, 0.0, 0.0)
            region.view_distance = 10.0
            if not keep_axis:
                region.view_rotation = (0.712, 0.441, 0.231, 0.492)
                region.view_perspective = "PERSP"
            region.view_camera_zoom = 0.0
            region.view_camera_offset = (0.0, 0.0)
            region.use_clip_planes = False
    if frame and not views:
        window_regions = [region for region in area.regions if region.type == "WINDOW"]
        if window_regions:
            with context.temp_override(window=window, area=area, region=window_regions[-1]):
                if bpy.ops.view3d.view_all.poll():
                    # No navigation animation should outlive the placeholder.
                    bpy.ops.view3d.view_all("EXEC_DEFAULT", center=False)


def _scene_object(scene, key):
    if key is None:
        return None
    obj = bpy.data.objects.get(tuple(key))
    if obj is not None and (scene.objects.get(obj.name) == obj or
                            any(item == obj for item in scene.objects)):
        return obj
    return None


def _restore_screen(context, window, screen, views, *, visible, live):
    # Live pointers survive the add-on's load_ui=False switches, but never
    # compare pointers read by another process. Use visual order as fallback.
    by_area = {view.get("area"): view for view in views} if live else {}
    groups = {hidden: [v for v in views if bool(v.get("hidden")) == hidden] for hidden in (False, True)}
    indices = {False: 0, True: 0}
    for area, space in _spaces(screen, {"VIEW_3D"}):
        hidden = space != area.spaces.active
        view = by_area.get(area.as_pointer())
        if view is None:
            # A user may have switched the file's only viewport to another
            # editor. Its saved geometry still belongs to that stacked view.
            entries = groups[hidden] or views
            view = entries[min(indices[hidden], len(entries) - 1)] if entries else {}
        indices[hidden] += 1
        _restore_area(context, window, area, space, view, visible=visible and not hidden)


def restore(context, states):
    windows = [window for window in context.window_manager.windows
               if window.screen is not None and not window.screen.is_temporary]
    if not windows:
        return
    by_window = {state.get("window"): state for state in states if "window" in state}
    by_screen = dict(states[0].get("other_screens", {})) if states else {}
    by_screen.update((state["screen"], state["views"]) for state in states if "screen" in state)
    for index, window in enumerate(windows):
        state = by_window.get(window.as_pointer())
        if state is None:
            state = states[min(index, len(states) - 1)] if states else {}
        key = state.get("scene")
        if key is not None and tuple(key) != _id_key(window.scene):
            scene = bpy.data.scenes.get(tuple(key))
            if scene is not None:
                window.scene = scene
        layer = window.scene.view_layers.get(state.get("layer", ""))
        if layer is not None and layer != window.view_layer:
            window.view_layer = layer
        # A file saved with Layout in front can be opened while Modeling is
        # visible. The helper has no local pointers but still has both screens.
        views = by_screen.get(window.screen.name, state.get("views", ()))
        _restore_screen(context, window, window.screen, views, visible=True, live=bool(by_window))
    for screen in _other_screens(context.window_manager.windows):
        _restore_screen(context, windows[0], screen, by_screen.get(screen.name, ()),
                        visible=False, live=bool(by_window))
    editors = states[0].get("editors", {}) if states else {}
    for screen in bpy.data.screens:
        if not screen.is_temporary and screen.library is None:
            _restore_editors(screen, editors.get(screen.name, {}), live=bool(by_window))


def _write_saved():
    path, output = sys.argv[sys.argv.index("--") + 1:]
    if path and "FINISHED" not in bpy.ops.wm.open_mainfile(filepath=path, load_ui=True, use_scripts=False):
        raise RuntimeError("Blender could not read the saved project view.")
    with open(output, "w", encoding="utf-8") as stream:
        json.dump(capture(bpy.context), stream, allow_nan=False)


if __name__ == "__main__":
    _write_saved()
