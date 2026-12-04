"""Headless run: per-file settings that Blender's autosave recovery drops come back with the tab (Blender 5.2+)."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()

_load.skip_before((5, 2, 0), "tabs keep unsaved changes from Blender 5.2 on; see test_legacy.py")

d = tempfile.mkdtemp(prefix="pt-settings-")
os.environ["BLENDER_USER_CONFIG"] = os.path.join(d, "config")
passed = []
def check(name, cond, extra=""):
    if not cond:
        print("FAIL:", name, extra); sys.exit(1)
    passed.append(name); print("ok  :", name)
native_dirty = [False]
@bpy.app.handlers.persistent
def _like_the_application(*_):
    native_dirty[0] = False
    bpy.ops.ed.undo_push(message="Original")
@bpy.app.handlers.persistent
def _saved(*_): native_dirty[0] = False
bpy.app.handlers.load_post.append(_like_the_application); bpy.app.handlers.save_post.append(_saved)
pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
x = lambda: bpy.data.objects["Cube"].location.x
def edit(value):
    bpy.data.objects["Cube"].location.x = value
    bpy.ops.ed.undo_push(message=f"x={value}"); native_dirty[0] = True
import atexit; atexit.register(lambda: pt._tabs and pt.unregister())
def make(name, value, autopack):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = value
    bpy.data.use_autopack = autopack
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
A, B = make("alpha", 1.0, False), make("beta", 2.0, True)
bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register()
bpy.ops.project_tabs.open(filepath=A); bpy.ops.project_tabs.open(filepath=B)
tabA, tabB = pt._tabs
go = lambda tab: bpy.ops.project_tabs.switch(tab_id=tab.tab_id)

check("each file opens with its own Auto Pack setting",
      go(tabA) == {"FINISHED"} and bpy.data.use_autopack is False
      and go(tabB) == {"FINISHED"} and bpy.data.use_autopack is True)

# --- turned on in a tab with unsaved changes, then away and back
go(tabA); edit(5.0); bpy.data.use_autopack = True
go(tabB); go(tabA)
check("Auto Pack turned on before leaving is still on", x() == 5.0 and bpy.data.use_autopack is True)

# --- turned off in a tab whose file has it on
edit(6.0); bpy.data.use_autopack = False
go(tabB)
check("the other tab keeps its own setting", bpy.data.use_autopack is True)
edit(7.0)
go(tabA)
check("and the first tab its own", x() == 6.0 and bpy.data.use_autopack is False)
go(tabB)
check("the second tab, restored from its working copy, keeps Auto Pack on", x() == 7.0 and bpy.data.use_autopack is True)

# --- Ctrl+Z across a switch loads working copies as well
go(tabA)
check("undo across the switch", bpy.ops.project_tabs.undo.poll() and bpy.ops.project_tabs.undo() == {"FINISHED"})
check("keeps the tab's Auto Pack setting", bpy.data.use_autopack is False)

print(f"\nALL {len(passed)} FILE SETTING CHECKS PASSED")
