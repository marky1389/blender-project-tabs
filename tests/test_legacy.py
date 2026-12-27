"""Headless run for Blender 4.2 to 5.1, where tabs switch through Blender's own save prompt.

These versions have no autosave operator that keeps a tab's unsaved state with
its save path, so a tab with unsaved changes is never left without asking.
"""
import os, sys, tempfile, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()

if pt._can_suspend():
    print(f"skip: Blender {bpy.app.version_string} keeps unsaved tabs (see the other test runs)")
    sys.exit(0)

d = tempfile.mkdtemp(prefix="pt-legacy-")
os.environ["BLENDER_USER_CONFIG"] = os.path.join(d, "config")
passed = []
def check(name, cond, extra=""):
    if not cond:
        print("FAIL:", name, extra); sys.exit(1)
    passed.append(name); print("ok  :", name)
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def labels(): return [t.label for t in pt._tabs]
native_dirty = [False]
@bpy.app.handlers.persistent
def _clear_native(*_): native_dirty[0] = False
bpy.app.handlers.load_post.append(_clear_native); bpy.app.handlers.save_post.append(_clear_native)
pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
x = lambda: bpy.data.objects["Cube"].location.x
def make(name, value):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = value
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
A, B, C = make("alpha", 1.0), make("beta", 2.0), make("gamma", 3.0)
bpy.ops.wm.read_factory_settings(use_empty=False)

pt.register()
check("registers with one Untitled tab", labels() == ["Untitled"])
check("open A", bpy.ops.project_tabs.open(filepath=A) == {"FINISHED"} and bpy.data.filepath == A)
check("open B and C", bpy.ops.project_tabs.open(filepath=B) == {"FINISHED"}
      and bpy.ops.project_tabs.open(filepath=C) == {"FINISHED"} and bpy.data.filepath == C)
check("three tabs, Untitled replaced", labels() == ["alpha", "beta", "gamma"], labels())
tabA, tabB, tabC = pt._tabs
go = lambda tab, **kw: bpy.ops.project_tabs.switch(tab_id=tab.tab_id, **kw)
check("switch between clean tabs", go(tabA) == {"FINISHED"} and bpy.data.filepath == A and x() == 1.0)

# --- unsaved changes are never left behind without asking. With Blender's own
# save prompt turned on, Blender asks (it cannot in this windowless run), so
# test Project Tabs' own question, which it asks when that prompt is off.
view = bpy.context.preferences.view
view.use_save_prompt = False
hA = sha(A)
bpy.data.objects["Cube"].location.x = 9.0; native_dirty[0] = True
try:
    result = go(tabB)
except RuntimeError as error:
    result = {"CANCELLED"}
check("a scripted switch away from unsaved changes stops", result == {"CANCELLED"} and pt._active is tabA and x() == 9.0)
check("and writes nothing", sha(A) == hA and not tabA.draft_path)
check("a confirmed discard goes ahead", go(tabB, discard_confirmed=True) == {"FINISHED"} and bpy.data.filepath == B)
check("the discarded edit is gone from A's file", sha(A) == hA and go(tabA) == {"FINISHED"} and x() == 1.0)

view.use_save_prompt = True

# --- tab management
check("cycle", bpy.ops.project_tabs.cycle(direction="NEXT") == {"FINISHED"} and pt._active is tabB)
check("move", bpy.ops.project_tabs.move(tab_id=tabB.tab_id, direction="FIRST") == {"FINISHED"}
      and labels() == ["beta", "alpha", "gamma"])
bpy.ops.project_tabs.rename("EXEC_DEFAULT", tab_id=tabC.tab_id, nickname="Final")
check("rename", labels() == ["beta", "alpha", "Final"] and os.path.basename(bpy.data.filepath) == "beta.blend")
check("close a background tab", bpy.ops.project_tabs.close(tab_id=tabA.tab_id) == {"FINISHED"} and labels() == ["beta", "Final"])
check("close the front tab opens its neighbour", bpy.ops.project_tabs.close(tab_id=tabB.tab_id) == {"FINISHED"}
      and labels() == ["Final"] and bpy.data.filepath == C)
check("new tab", bpy.ops.project_tabs.new() == {"FINISHED"} and bpy.data.filepath == "" and len(pt._tabs) == 2)

# --- Ctrl+Z, Quit and the recovery folder stay Blender's own on these versions
check("no undo across switches", not bpy.ops.project_tabs.undo.poll())
pt.unregister()
check("unregisters cleanly", not pt._tabs and not hasattr(bpy.types.WindowManager, "project_tabs_strip_a"))
pt.register()
check("registers again with the open file", pt._active is not None and pt._active.path == bpy.data.filepath)
pt.unregister()
# Blender 4.2's Python module can crash on exit while a script's own handlers
# are still registered, after every check has passed.
bpy.app.handlers.load_post.remove(_clear_native); bpy.app.handlers.save_post.remove(_clear_native)

print(f"\nALL {len(passed)} LEGACY CHECKS PASSED")
