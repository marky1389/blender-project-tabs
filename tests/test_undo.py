"""Headless run for undo across tab switches (real Blender undo, real files)."""
import os, sys, tempfile, hashlib, time, shutil
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()
_load.skip_before((5, 2, 0), "tabs keep unsaved changes from Blender 5.2 on; see test_legacy.py")

d = tempfile.mkdtemp(prefix="pt-undo-")
os.environ["BLENDER_USER_CONFIG"] = os.path.join(d, "config")
passed = []
def check(name, cond, extra=""):
    if not cond:
        print("FAIL:", name, extra); sys.exit(1)
    passed.append(name); print("ok  :", name)
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def labels(): return [t.label + ("*" if pt._tab_unsaved(t) else "") for t in pt._tabs]
native_dirty = [False]
@bpy.app.handlers.persistent
def _like_the_application(*_):
    # A windowed Blender clears its "modified" flag and starts a fresh undo
    # history with one step whenever a file loads. The Python module does neither.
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
can_undo = lambda: bpy.ops.project_tabs.undo.poll()
can_redo = lambda: bpy.ops.project_tabs.redo.poll()
undo = lambda: bpy.ops.project_tabs.undo()
redo = lambda: bpy.ops.project_tabs.redo()
_load.unregister_at_exit(pt)
def make(name, value):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = value
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
A, B = make("alpha", 0.0), make("beta", 50.0)
bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register()
bpy.ops.project_tabs.open(filepath=A); bpy.ops.project_tabs.open(filepath=B)
tabA, tabB = pt._tabs
go = lambda tab: bpy.ops.project_tabs.switch(tab_id=tab.tab_id)

# --- the reported case: change, switch away, switch back, Ctrl+Z
go(tabA); hA = sha(A)
for v in (1.0, 2.0, 3.0): edit(v)
check("three edits in A, nothing kept yet", x() == 3.0 and not can_undo() and bpy.ops.ed.undo.poll())
go(tabB)
check("B opens untouched and A's file is not written", x() == 50.0 and sha(A) == hA and len(tabA.undo_states) == 3, len(tabA.undo_states))
check("B has nothing to undo across a switch", not can_undo() and not can_redo())
go(tabA)
check("back in A: changes intact, Blender's own history is empty", x() == 3.0 and not bpy.ops.ed.undo.poll() and bpy.data.filepath == A)
check("Ctrl+Z is available after the switch", can_undo() and not can_redo())
check("undo 1 -> 2.0", undo() == {"FINISHED"} and x() == 2.0 and bpy.data.filepath == A)
check("undo 2 -> 1.0", undo() == {"FINISHED"} and x() == 1.0)
check("undo 3 -> the state the tab was opened in", undo() == {"FINISHED"} and x() == 0.0 and not can_undo())
check("tab still counts as unsaved, file untouched", pt._tab_unsaved(tabA) and sha(A) == hA)
check("redo walks forward again", can_redo() and redo() == {"FINISHED"} and x() == 1.0 and redo() == {"FINISHED"} and x() == 2.0 and redo() == {"FINISHED"} and x() == 3.0 and not can_redo())
check("and back once more", undo() == {"FINISHED"} and x() == 2.0)

# --- a new edit after stepping back ends redo, as in any editor
edit(9.0)
check("new edit: redo across the switch is gone, Blender's undo handles the edit", not can_redo() and not can_undo() and bpy.ops.ed.undo.poll())
bpy.ops.ed.undo()
check("Blender's own undo first (9 -> 2), then ours continues", x() == 2.0 and can_undo())
check("stepping back past newer work keeps that work", undo() == {"FINISHED"} and x() == 1.0)
check("redo returns through 2.0 to the newest edit 9.0", redo() == {"FINISHED"} and x() == 2.0 and redo() == {"FINISHED"} and x() == 9.0, x())

# --- history accumulates over several visits, and each tab has its own
go(tabB); edit(51.0); edit(52.0)
go(tabA)
check("A after second visit", x() == 9.0 and can_undo())
edit(10.0)
go(tabB)
check("B keeps its own steps", x() == 52.0 and undo() == {"FINISHED"} and x() == 51.0 and undo() == {"FINISHED"} and x() == 50.0 and not can_undo())
redo(); redo()
go(tabA)
seen = [x()]
while bpy.ops.ed.undo.poll() or can_undo():
    bpy.ops.ed.undo() if bpy.ops.ed.undo.poll() else undo()
    seen.append(x())
check("A walks back through both visits in order", seen == [10.0, 9.0, 2.0, 1.0, 0.0], seen)

# --- modes: an Edit Mode step comes back as an Edit Mode step
go(tabB)
ob = bpy.data.objects["Cube"]; bpy.context.view_layer.objects.active = ob
bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.ed.undo_push(message="enter edit")
bpy.ops.mesh.subdivide(); bpy.ops.ed.undo_push(message="subdivide"); native_dirty[0] = True
go(tabA); go(tabB)
bpy.ops.object.mode_set(mode="OBJECT"); verts = len(bpy.data.objects["Cube"].data.vertices); bpy.ops.object.mode_set(mode="EDIT")
check("B returns in Edit Mode, subdivided", bpy.context.mode == "EDIT_MESH" and verts > 8)
# leaving Edit Mode above made no undo step, so Ctrl+Z goes to the kept states
check("undo the subdivide across the switch", undo() == {"FINISHED"} and bpy.context.mode == "EDIT_MESH")
bpy.ops.object.mode_set(mode="OBJECT")
check("geometry is back to the cube", len(bpy.data.objects["Cube"].data.vertices) == 8)
bpy.ops.object.mode_set(mode="EDIT")
check("undo entering Edit Mode", undo() == {"FINISHED"} and bpy.context.mode == "OBJECT")

# --- limits
pt._UNDO_STEPS = 2
go(tabA); bpy.ops.wm.revert_mainfile() if False else None
for v in (20.0, 21.0, 22.0, 23.0): edit(v)
go(tabB); go(tabA)
seen = [x()]
while can_undo(): undo(); seen.append(x())
check("only the newest steps are kept when limited to 2", seen == [23.0, 22.0, 21.0], seen)
files = lambda: sorted(f for f in os.listdir(pt._draft_directory) if "undo-" in f)
kept = sum(len(t.undo_states) + len(t.redo_states) + ("undo-" in os.path.basename(t.draft_path)) for t in pt._tabs)   # a step being worked on is the tab's working copy
check("every kept step is one file, none orphaned", len(files()) == kept, (files(), kept))
pt._UNDO_SECONDS = 0.0
while can_redo(): redo()
edit(30.0); edit(30.5); go(tabB); go(tabA)
check("no time allowed: the latest step is still kept, and undo never skips over missing ones",
      x() == 30.5 and can_undo() and undo() == {"FINISHED"} and x() == 30.0 and not can_undo(), x())
redo()
pt._UNDO_SECONDS = 4.0; pt._UNDO_STEPS = 0
edit(31.0); go(tabB); go(tabA)
check("turned off: no steps kept", x() == 31.0 and not can_undo() and not [f for f in files() if f.startswith("alpha")], files())
pt._UNDO_STEPS = 8

# --- an Untitled project gets the same treatment
bpy.ops.project_tabs.new(); tabU = pt._active
edit(70.0); edit(71.0)
go(tabB); go(tabU)
check("Untitled: back with its changes and no file name", x() == 71.0 and bpy.data.filepath == "" and can_undo())
check("Untitled: undo and redo across the switch", undo() == {"FINISHED"} and x() == 70.0 and bpy.data.filepath == "" and redo() == {"FINISHED"} and x() == 71.0)
bpy.ops.project_tabs.close(tab_id=tabU.tab_id, action="DISCARD")
check("back on a named tab", pt._active in (tabA, tabB) and tabU not in pt._tabs)
go(tabA)

# --- a switch that fails puts Blender's history back
edit(40.0); edit(41.0)
gone = os.path.join(d, "gone.blend"); shutil.copy(B, gone)
bpy.ops.project_tabs.open(filepath=gone); ghost = pt._active
go(tabA); edit(42.0)
pt._clear_draft(ghost); os.remove(gone); open(gone, "w").write("not a blend file")
try: r = go(ghost)
except RuntimeError: r = {"CANCELLED"}
check("failed switch: still on A, newest state on screen", pt._active is tabA and x() == 42.0, (pt._active.label, x()))
check("failed switch: Blender's undo still works", bpy.ops.ed.undo.poll() and bpy.ops.ed.undo() == {"FINISHED"} and x() == 41.0)
bpy.ops.ed.redo(); os.remove(gone)
bpy.ops.project_tabs.close(tab_id=ghost.tab_id)
go(tabB); go(tabA)
seen = [x()]
while can_undo(): undo(); seen.append(x())
check("steps from a failed switch are not kept twice", seen[:3] == [42.0, 41.0, 40.0] and len(seen) == len(set(seen)), seen)
while can_redo(): redo()

# --- saving keeps the steps; Save As and closing drop them
go(tabB); go(tabA)
bpy.ops.wm.save_mainfile()
check("after Save: Ctrl+Z across the switch still works", can_undo() and undo() == {"FINISHED"} and x() == 41.0 and pt._tab_unsaved(tabA))
redo()
go(tabB); go(tabA)
A2 = os.path.join(d, "alpha2.blend"); bpy.ops.wm.save_as_mainfile(filepath=A2)
check("after Save As: steps for the old path are dropped", not can_undo() and tabA.path == A2 and not tabA.undo_states)
edit(60.0); go(tabB); go(tabA)
n = len(files()); check("steps exist before closing", n > 0 and can_undo())
bpy.ops.project_tabs.close(tab_id=tabB.tab_id, action="DISCARD")
bpy.ops.project_tabs.close(action="DISCARD")
check("closing tabs removes their kept steps", not files(), files())

# --- registration: operators, shortcuts, preferences
ids = set()
if bpy.context.window_manager.keyconfigs.addon is not None:
    pt._register_keys()
    ids = {(i.idname, i.type, i.oskey if sys.platform == "darwin" else i.ctrl, i.shift) for _, i in pt._file_keymap_items}
    pt._unregister_keys()
    check("Ctrl+Z and Ctrl+Shift+Z are bound (Cmd on macOS)",
          ("project_tabs.undo", "Z", True, False) in ids and ("project_tabs.redo", "Z", True, True) in ids)
props = pt.PROJECT_TABS_preferences.bl_rna.properties
check("preferences expose the two settings", props["undo_steps"].default == 8 and abs(props["undo_seconds"].default - 4.0) < 1e-6)
pt.unregister()
print(f"\n{len(passed)} checks passed")
