# SPDX-License-Identifier: GPL-3.0-or-later
"""A session tab strip for independent Blender project files."""

import os
from dataclasses import dataclass

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator, Panel


@dataclass(eq=False)
class Project:
    path: str

    @property
    def label(self):
        return os.path.splitext(os.path.basename(self.path))[0] if self.path else "Untitled"


_tabs = []
_active = None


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


@persistent
def _load_post(_filepath):
    global _active

    path = _project_path(bpy.data.filepath)
    if _active and not _active.path:
        _tabs.remove(_active)
    tab = _find(path)
    if tab is None:
        tab = Project(path)
        _tabs.append(tab)
    _active = tab
    _redraw_topbar()


@persistent
def _save_post(_filepath):
    global _active

    # Save Copy leaves this native path unchanged. Save As updates it.
    path = _project_path(bpy.data.filepath)
    if _active is None or not path or path == _active.path:
        return

    tab = _find(path)
    if tab is not None and tab is not _active:
        _tabs.remove(_active)
        _active = tab
    _active.path = path
    _redraw_topbar()


def _initialize():
    if _active is None:
        _load_post("")


def _has_edits():
    return bpy.data.is_dirty or any(image.is_dirty for image in bpy.data.images)


def _can_change(context):
    return context.window is not None and not context.window_manager.is_interface_locked


def _load(path, mode):
    if path:
        return bpy.ops.wm.open_mainfile(
            mode, filepath=path, display_file_selector=False, load_ui=True, use_scripts=False
        )
    return bpy.ops.wm.read_homefile(mode)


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

    def _confirm_if_needed(self, context, event):
        self.discard_confirmed = False
        if not context.preferences.view.use_save_prompt and _has_edits():
            self.discard_confirmed = True
            return context.window_manager.invoke_confirm(
                self, event,
                title="Leave Project Without Saving?",
                message="This project has unsaved changes. Cancel to save before switching.",
                confirm_text="Discard and Continue",
                icon="WARNING",
            )
        return self.execute(context)

    def _run(self, context, path):
        if self.discard_confirmed:
            mode = "EXEC_DEFAULT"
        elif context.preferences.view.use_save_prompt:
            mode = "INVOKE_DEFAULT"
        elif _has_edits():
            self.report({"WARNING"}, "Save the current project before switching tabs.")
            return {"CANCELLED"}
        else:
            mode = "EXEC_DEFAULT"

        try:
            result = _load(path, mode)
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
        path = _project_path(self.filepath)
        if _find(path) is _active:
            return {"FINISHED"}
        if not _validate_path(self, path):
            return {"CANCELLED"}
        return self._confirm_if_needed(context, event)

    def execute(self, context):
        path = _project_path(self.filepath)
        if _find(path) is _active:
            return {"FINISHED"}
        if not _validate_path(self, path):
            return {"CANCELLED"}
        return self._run(context, path)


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
        return self._confirm_if_needed(context, event)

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
                message="Save any pending changes before closing this project.",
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
        path = next((neighbor.path for neighbor in neighbors if os.path.isfile(neighbor.path)), "")
        try:
            result = _load(path, "EXEC_DEFAULT")
        except RuntimeError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if "FINISHED" not in result:
            return {"CANCELLED"}
        if tab in _tabs and tab is not _active:
            _tabs.remove(tab)
        _redraw_topbar()
        return {"FINISHED"}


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

        dirty = bpy.data.is_dirty
        duplicates = {}
        for tab in _tabs:
            duplicates[tab.label] = duplicates.get(tab.label, 0) + 1
        column = layout.column(align=True)
        for tab in _tabs:
            row = column.row(align=True)
            label = tab.label
            if duplicates[label] > 1:
                label += f" — {os.path.basename(os.path.dirname(tab.path))}"
            _tab_button(row, tab, label, tab is _active and dirty)
            _close_button(row, tab)


def _draw_topbar(self, context):
    if context.region.alignment == "RIGHT" or _active is None:
        return

    layout = self.layout
    row = layout.row(align=True)
    row.operator_context = "INVOKE_DEFAULT"
    row.popover(panel=TOPBAR_PT_project_tabs.bl_idname, text="", icon="DOWNARROW_HLT")
    row.operator(PROJECT_TABS_OT_open.bl_idname, text="", icon="ADD")

    # Keep the full list in the popover, even when the header is narrow.
    available_width = context.region.width / max(context.preferences.system.ui_scale, 0.1)
    count = min(len(_tabs), 4 if available_width >= 1450 else 3 if available_width >= 1000 else 2)
    index = _tabs.index(_active)
    start = max(0, min(index - count // 2, len(_tabs) - count))
    dirty = bpy.data.is_dirty
    for tab in _tabs[start:start + count]:
        item = row.row(align=True)
        label = tab.label
        if len(label) > 17:
            label = label[:15] + "…"
        _tab_button(item, tab, label, tab is _active and dirty)
        if tab is _active:
            _close_button(item, tab)
    layout.separator()


_CLASSES = (
    PROJECT_TABS_OT_switch,
    PROJECT_TABS_OT_open,
    PROJECT_TABS_OT_new,
    PROJECT_TABS_OT_close,
    TOPBAR_PT_project_tabs,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.app.handlers.load_post.append(_load_post)
    bpy.app.handlers.save_post.append(_save_post)
    bpy.types.TOPBAR_HT_upper_bar.prepend(_draw_topbar)
    if hasattr(bpy.data, "filepath"):
        _initialize()
    else:
        # Blender restricts access to the current file while enabling add-ons.
        bpy.app.timers.register(_initialize, first_interval=0.0)


def unregister():
    global _active

    bpy.types.TOPBAR_HT_upper_bar.remove(_draw_topbar)
    if bpy.app.timers.is_registered(_initialize):
        bpy.app.timers.unregister(_initialize)
    bpy.app.handlers.save_post.remove(_save_post)
    bpy.app.handlers.load_post.remove(_load_post)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    _tabs.clear()
    _active = None
    _redraw_topbar()
