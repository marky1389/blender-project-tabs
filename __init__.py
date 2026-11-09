# SPDX-License-Identifier: GPL-3.0-or-later
"""A session tab strip for independent Blender project files."""

import os
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from itertools import chain, islice

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator, Panel


@dataclass(eq=False)
class Project:
    path: str
    nickname: str = ""
    preload_assets: tuple[str, ...] = ()

    @property
    def file_label(self):
        return os.path.splitext(os.path.basename(self.path))[0] if self.path else "Untitled"

    @property
    def label(self):
        return self.nickname or self.file_label


_tabs = []
_active = None
_recovered = False
_preload_process = None
_preload_label = ""
_preload_status = ""


def _project_path(path):
    # Keep the pathname selected in Blender. Resolving links can change both
    # the target of a native Save and the base for relative assets.
    return os.path.abspath(path) if path else ""


def _find(path):
    return next((tab for tab in _tabs if tab.path == path), None)


def _redraw_topbar():
    area = getattr(bpy.context, "area", None)
    if area and area.type == "TOPBAR":
        area.tag_redraw()


def _remember_preload_assets():
    tab = _active
    if tab is None or not tab.path or _recovered:
        return

    # Blender stores library paths relative to the current project, including
    # indirect libraries. Image paths are relative to their owning library.
    libraries = (
        bpy.path.abspath(library.filepath)
        for library in islice(bpy.data.libraries, 128)
        if library.filepath and library.packed_file is None
    )
    textures = (
        bpy.path.abspath(image.filepath, library=image.library)
        for image in islice(bpy.data.images, 256)
        if image.source == "FILE" and image.filepath and image.packed_file is None
    )
    paths = {}
    for path in chain(libraries, textures):
        if not os.path.isabs(path) or len(os.fsencode(path)) > 1024:
            continue
        path = _project_path(path)
        if path != tab.path:
            paths[path] = None
        if len(paths) == 24:
            break
    tab.preload_assets = tuple(paths)


def _schedule_preload_assets():
    if not bpy.app.background and not bpy.app.timers.is_registered(_remember_preload_assets):
        bpy.app.timers.register(_remember_preload_assets, first_interval=0.25)


def _poll_preload():
    global _preload_process, _preload_status
    if _preload_process is None:
        return None
    result = _preload_process.poll()
    if result is None:
        return 0.25
    _preload_process = None
    if _preload_label:
        action = "Preloaded" if result == 0 else "Could not preload"
        _preload_status = f"{action} {_preload_label}"
        _redraw_topbar()
    return None


@persistent
def _stop_preload(_filepath=None):
    global _preload_label, _preload_status
    _preload_label = ""
    _preload_status = ""
    if _preload_process is not None and _preload_process.poll() is None:
        try:
            _preload_process.terminate()
        except OSError:
            pass


@persistent
def _stop_preload_before_save(_filepath):
    _stop_preload()
    if sys.platform == "win32" and _preload_process is not None:
        # Give Windows a chance to release file handles before Blender
        # replaces its save destination. Switches never wait on the reader.
        try:
            _preload_process.wait(timeout=0.25)
        except (OSError, subprocess.TimeoutExpired):
            pass


@persistent
def _load_post(filepath):
    global _active, _recovered

    path = _project_path(bpy.data.filepath)
    # Recover reads a backup but restores the original native save path.
    # Blender can report those recovered edits as clean.
    _recovered = bool(filepath and _project_path(filepath) != path)
    if _active and not _active.path:
        _tabs.remove(_active)
    tab = _find(path)
    if tab is None:
        tab = Project(path)
        _tabs.append(tab)
    _active = tab
    _schedule_preload_assets()
    _redraw_topbar()


@persistent
def _save_post(filepath):
    global _active, _recovered

    # Save Copy leaves this native path unchanged. Save As updates it.
    path = _project_path(bpy.data.filepath)
    if path and _project_path(filepath) == path:
        _recovered = False
        _schedule_preload_assets()
    if _active is None or not path or path == _active.path:
        return

    tab = _find(path)
    if tab is not None and tab is not _active:
        tab.nickname = _active.nickname or tab.nickname
        _tabs.remove(_active)
        _active = tab
    _active.path = path
    _redraw_topbar()


def _initialize():
    if _active is None:
        _load_post("")


def _has_edits():
    return _recovered or bpy.data.is_dirty or any(image.is_dirty for image in bpy.data.images)


def _can_change(context):
    return context.window is not None and not context.window_manager.is_interface_locked


def _load(path, mode):
    if path:
        return bpy.ops.wm.open_mainfile(
            mode, filepath=path, display_file_selector=False, load_ui=True, use_scripts=False
        )
    return bpy.ops.wm.read_homefile(mode)


def _load_with_save_prompt(context, path):
    preferences = context.preferences
    view = preferences.view
    if view.use_save_prompt:
        return _load(path, "INVOKE_DEFAULT")

    # Blender's native prompt can detect pending asset catalogs that are
    # absent from bpy.data.is_dirty. It only checks this preference on invoke.
    was_dirty = preferences.is_dirty
    restored = False

    def restore(_filepath=None):
        nonlocal restored
        if restored:
            return
        dirty = preferences.is_dirty
        view.use_save_prompt = False
        preferences.is_dirty = dirty
        restored = True

    # Restore before other load handlers run on an immediate load. A prompt
    # returns before file loading starts, so finally handles that case.
    load_pre = bpy.app.handlers.load_pre
    load_pre.insert(0, restore)
    try:
        view.use_save_prompt = True
        preferences.is_dirty = was_dirty
        return _load(path, "INVOKE_DEFAULT")
    finally:
        if restore in load_pre:
            load_pre.remove(restore)
        restore()


def _validate_path(operator, path):
    max_length = bpy.ops.wm.open_mainfile.get_rna_type().properties["filepath"].length_max
    if max_length and len(os.fsencode(path)) >= max_length:
        operator.report({"ERROR"}, "This project path is too long for Blender to open safely.")
        return False
    if not path.lower().endswith(".blend") or not os.path.isfile(path):
        operator.report({"ERROR"}, f"Blender project not found: {path}")
        return False
    return True


class _ProjectTransition:
    discard_confirmed: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def _run(self, context, path, event=None):
        use_save_prompt = context.preferences.view.use_save_prompt
        if event is not None:
            self.discard_confirmed = False
        if not self.discard_confirmed and (
            _recovered or (not use_save_prompt and _has_edits())
        ):
            if event is None:
                self.report({"WARNING"}, "Save the current project before switching tabs.")
                return {"CANCELLED"}
            self.discard_confirmed = True
            return context.window_manager.invoke_confirm(
                self, event,
                title="Leave Project Without Saving?",
                message=(
                    "This project has recovered changes. Cancel to save before switching."
                    if _recovered else
                    "This project has unsaved changes. Cancel to save before switching."
                ),
                confirm_text="Discard and Continue",
                icon="WARNING",
            )
        try:
            if self.discard_confirmed:
                result = _load(path, "EXEC_DEFAULT")
            else:
                result = _load_with_save_prompt(context, path)
        except RuntimeError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if "CANCELLED" in result:
            return {"CANCELLED"}
        # Blender owns any native Save/Discard/Cancel popup and its continuation.
        return {"FINISHED"}


class PROJECT_TABS_OT_switch(_ProjectTransition, Operator):
    bl_idname = "project_tabs.switch"
    bl_label = "Switch Project Tab"
    bl_description = "Load this project's .blend file and its saved workspaces"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def description(cls, _context, properties):
        return properties.filepath or "Current unsaved project"

    def invoke(self, context, event):
        return self._switch(context, event)

    def execute(self, context):
        return self._switch(context)

    def _switch(self, context, event=None):
        path = _project_path(self.filepath)
        if _active is not None and path == _active.path:
            return {"FINISHED"}
        if not _validate_path(self, path):
            return {"CANCELLED"}
        return self._run(context, path, event)


class PROJECT_TABS_OT_open(Operator):
    bl_idname = "project_tabs.open"
    bl_label = "Open Project in a Tab"
    bl_description = "Choose a .blend file to open in the project tab strip"

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    filename: StringProperty(subtype="FILE_NAME", options={"HIDDEN", "SKIP_SAVE"})
    filter_glob: StringProperty(default="*.blend", options={"HIDDEN", "SKIP_SAVE"})
    filter_blender: BoolProperty(default=True, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def invoke(self, context, _event):
        if self.filepath or (self.directory and self.filename):
            return self.execute(context)
        if bpy.data.filepath:
            self.filepath = os.path.dirname(bpy.data.filepath) + os.sep
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, _context):
        path = self.filepath
        if self.directory and self.filename:
            # The file picker can truncate its combined filepath. The
            # separate fields let the switch operator validate the full path.
            path = os.path.join(self.directory, self.filename)
        if not path:
            return {"CANCELLED"}
        try:
            return bpy.ops.project_tabs.switch("INVOKE_DEFAULT", filepath=path)
        except RuntimeError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}


class PROJECT_TABS_OT_new(_ProjectTransition, Operator):
    bl_idname = "project_tabs.new"
    bl_label = "New Project Tab"
    bl_description = "Start a new project using Blender's startup file"

    def invoke(self, context, event):
        return self._run(context, "", event)

    def execute(self, context):
        return self._run(context, "")


class PROJECT_TABS_OT_close(Operator):
    bl_idname = "project_tabs.close"
    bl_label = "Close Project Tab"
    bl_description = "Close this project's tab"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    discard_confirmed: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def invoke(self, context, event):
        self.discard_confirmed = False
        if _find(_project_path(self.filepath)) is _active:
            dirty = _has_edits()
            self.discard_confirmed = True
            return context.window_manager.invoke_confirm(
                self, event,
                title="Close Project Without Saving?" if dirty else "Close Project Tab?",
                message="Save project, image, and asset catalog changes before closing.",
                confirm_text="Discard and Close" if dirty else "Close Tab",
                icon="WARNING" if dirty else "QUESTION",
            )
        return self.execute(context)

    def execute(self, _context):
        tab = _find(_project_path(self.filepath))
        if tab is None:
            return {"CANCELLED"}
        if tab is not _active:
            _tabs.remove(tab)
            _redraw_topbar()
            return {"FINISHED"}
        if not self.discard_confirmed and _has_edits():
            self.report({"WARNING"}, "Save the current project before closing its tab.")
            return {"CANCELLED"}

        index = _tabs.index(tab)
        neighbors = _tabs[index + 1:] + list(reversed(_tabs[:index]))
        skipped = 0
        for neighbor in [*neighbors, None]:
            path = neighbor.path if neighbor is not None else ""
            if path and not os.path.isfile(path):
                skipped += 1
                continue
            try:
                if "FINISHED" in _load(path, "EXEC_DEFAULT"):
                    break
            except RuntimeError as error:
                if not path:
                    self.report({"ERROR"}, str(error))
                    return {"CANCELLED"}
            skipped += 1
        else:
            return {"CANCELLED"}

        if tab in _tabs and tab is not _active:
            _tabs.remove(tab)
        if skipped:
            self.report({"WARNING"}, "Skipped unavailable project tabs while closing.")
        _redraw_topbar()
        return {"FINISHED"}


class PROJECT_TABS_OT_nickname(Operator):
    bl_idname = "project_tabs.nickname"
    bl_label = "Nickname Tab"
    bl_description = "Set a display name for this project tab"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    nickname: StringProperty(name="Nickname", maxlen=80, options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def invoke(self, context, _event):
        tab = _find(_project_path(self.filepath))
        if tab is None:
            return {"CANCELLED"}
        self._tab = tab
        self.nickname = tab.nickname
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, _context):
        field = self.layout.row()
        field.activate_init = True
        field.prop(self, "nickname")
        self.layout.label(text="Leave blank to use the file name.")

    def execute(self, _context):
        tab = getattr(self, "_tab", None)
        if tab is None:
            tab = _find(_project_path(self.filepath))
        if tab is None or tab not in _tabs:
            return {"CANCELLED"}
        tab.nickname = self.nickname.strip()
        _redraw_topbar()
        return {"FINISHED"}


class PROJECT_TABS_OT_preload(Operator):
    bl_idname = "project_tabs.preload"
    bl_label = "Preload Tab Files"
    bl_description = "Read ahead up to 512 MiB of the project, linked libraries, and textures"
    bl_options = {"INTERNAL"}

    filepath: StringProperty(subtype="FILE_PATH", options={"HIDDEN", "SKIP_SAVE"})
    cancel: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _can_change(context)

    def execute(self, _context):
        global _preload_process, _preload_label, _preload_status
        if self.cancel:
            _stop_preload()
            return {"FINISHED"}
        tab = _find(_project_path(self.filepath))
        if tab is None or not tab.path or not _validate_path(self, tab.path):
            return {"CANCELLED"}

        _poll_preload()
        if _preload_process is not None:
            self.report({"INFO"}, "A tab preload is already running.")
            return {"CANCELLED"}

        python = sys.executable
        if not python or not os.path.basename(python).lower().startswith("python"):
            self.report({"WARNING"}, "Blender's standalone Python executable is unavailable.")
            return {"CANCELLED"}

        if tab is _active:
            _remember_preload_assets()
        worker = os.path.join(os.path.dirname(__file__), "_preload.py")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        try:
            _preload_process = subprocess.Popen(
                [python, "-I", "-B", worker, tab.path, *tab.preload_assets],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as error:
            self.report({"WARNING"}, f"Could not start file read-ahead: {error}")
            return {"CANCELLED"}
        _preload_label = tab.label
        _preload_status = f"Preloading {_preload_label}…"
        if not bpy.app.timers.is_registered(_poll_preload):
            bpy.app.timers.register(_poll_preload, first_interval=0.25, persistent=True)
        self.report({"INFO"}, _preload_status)
        return {"FINISHED"}


def _draw_tab_context_menu(self, context):
    button = getattr(context, "button_operator", None)
    if button is None or button.bl_rna.identifier != "PROJECT_TABS_OT_switch":
        return
    if _find(button.filepath) is None:
        return
    row = self.layout.row()
    row.operator_context = "INVOKE_DEFAULT"
    row.operator(
        PROJECT_TABS_OT_nickname.bl_idname, text="Nickname Tab…", icon="GREASEPENCIL"
    ).filepath = button.filepath
    if button.filepath:
        row = self.layout.row()
        row.operator(PROJECT_TABS_OT_preload.bl_idname, icon="IMPORT").filepath = button.filepath
    self.layout.separator()


def _tab_button(layout, tab, label, dirty):
    layout.operator(
        PROJECT_TABS_OT_switch.bl_idname,
        text=label,
        depress=tab is _active,
        icon="DOT" if dirty else "NONE",
        translate=False,
    ).filepath = tab.path


def _close_button(layout, tab):
    layout.operator(PROJECT_TABS_OT_close.bl_idname, text="", icon="X").filepath = tab.path


def _tab_labels(tabs, limit=None):
    def shorten(text, width):
        return text[:width - 1] + "…" if width is not None and len(text) > width else text

    names = [shorten(tab.label, limit) for tab in tabs]
    counts = Counter(names)
    used = set(names)
    numbers = Counter()
    for tab, name in zip(tabs, names):
        if counts[name] > 1:
            while True:
                numbers[name] += 1
                suffix = f" ({numbers[name]})"
                width = limit - len(suffix) if limit is not None else None
                label = shorten(tab.label, width) + suffix
                if label not in used:
                    break
            used.add(label)
            yield tab, label
        else:
            yield tab, name


class TOPBAR_PT_project_tabs(Panel):
    bl_idname = "TOPBAR_PT_project_tabs"
    bl_label = "Project Tabs"
    bl_description = "Show all project tabs and create or open projects"
    bl_space_type = "TOPBAR"
    bl_region_type = "HEADER"
    bl_ui_units_x = 19

    def draw(self, _context):
        layout = self.layout
        layout.operator_context = "INVOKE_DEFAULT"
        actions = layout.row(align=True)
        actions.operator(PROJECT_TABS_OT_open.bl_idname, text="Open Project", icon="FILE_FOLDER")
        actions.operator(PROJECT_TABS_OT_new.bl_idname, text="New Project", icon="ADD")
        layout.separator()

        dirty = _recovered or bpy.data.is_dirty
        column = layout.column(align=True)
        for tab, label in _tab_labels(_tabs):
            row = column.row(align=True)
            _tab_button(row, tab, label, tab is _active and dirty)
            _close_button(row, tab)
        if _preload_status:
            status = layout.row(align=True)
            status.label(text=_preload_status, translate=False)
            if _preload_process is not None:
                status.operator(PROJECT_TABS_OT_preload.bl_idname, text="", icon="X").cancel = True


def _draw_topbar(self, context):
    if context.region.alignment == "RIGHT" or _active is None:
        return

    layout = self.layout
    row = layout.row(align=True)
    row.operator_context = "INVOKE_DEFAULT"
    row.popover(panel=TOPBAR_PT_project_tabs.bl_idname, text="")
    row.operator(PROJECT_TABS_OT_open.bl_idname, text="", icon="ADD")

    # Keep the full list in the popover, even when the header is narrow.
    available_width = context.region.width / max(context.preferences.system.ui_scale, 0.1)
    count = min(len(_tabs), 4 if available_width >= 1450 else 3 if available_width >= 1000 else 2)
    index = _tabs.index(_active)
    start = max(0, min(index - count // 2, len(_tabs) - count))
    dirty = _recovered or bpy.data.is_dirty
    labels = list(_tab_labels(_tabs, limit=17))
    for tab, label in labels[start:start + count]:
        item = row.row(align=True)
        _tab_button(item, tab, label, tab is _active and dirty)
        if tab is _active:
            _close_button(item, tab)
    layout.separator()


_CLASSES = (
    PROJECT_TABS_OT_switch,
    PROJECT_TABS_OT_open,
    PROJECT_TABS_OT_new,
    PROJECT_TABS_OT_close,
    PROJECT_TABS_OT_nickname,
    PROJECT_TABS_OT_preload,
    TOPBAR_PT_project_tabs,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.app.handlers.load_pre.append(_stop_preload)
    bpy.app.handlers.save_pre.append(_stop_preload_before_save)
    bpy.app.handlers.load_post.append(_load_post)
    bpy.app.handlers.save_post.append(_save_post)
    bpy.types.TOPBAR_HT_upper_bar.prepend(_draw_topbar)
    bpy.types.UI_MT_button_context_menu.prepend(_draw_tab_context_menu)
    if hasattr(bpy.data, "filepath"):
        _initialize()
    else:
        # Blender restricts access to the current file while enabling add-ons.
        bpy.app.timers.register(_initialize, first_interval=0.0)


def unregister():
    global _active, _recovered

    bpy.types.UI_MT_button_context_menu.remove(_draw_tab_context_menu)
    bpy.types.TOPBAR_HT_upper_bar.remove(_draw_topbar)
    if bpy.app.timers.is_registered(_initialize):
        bpy.app.timers.unregister(_initialize)
    if bpy.app.timers.is_registered(_remember_preload_assets):
        bpy.app.timers.unregister(_remember_preload_assets)
    _stop_preload()
    bpy.app.handlers.save_pre.remove(_stop_preload_before_save)
    bpy.app.handlers.load_pre.remove(_stop_preload)
    bpy.app.handlers.save_post.remove(_save_post)
    bpy.app.handlers.load_post.remove(_load_post)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    _tabs.clear()
    _active = None
    _recovered = False
    _redraw_topbar()
