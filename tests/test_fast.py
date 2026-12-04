"""Headless run for the speed paths and integrity fixes."""
import os, sys, tempfile, hashlib, time, shutil, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()
_load.skip_before((5, 2, 0), "tabs keep unsaved changes from Blender 5.2 on; see test_legacy.py")

d = tempfile.mkdtemp(prefix="pt-fast-")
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
    native_dirty[0] = False
    bpy.ops.ed.undo_push(message="Original")
@bpy.app.handlers.persistent
def _saved(*_): native_dirty[0] = False
bpy.app.handlers.load_post.append(_like_the_application); bpy.app.handlers.save_post.append(_saved)
def patch():
    pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
    pt._blender_modified = lambda: native_dirty[0]
patch()
x = lambda: bpy.data.objects["Cube"].location.x
def edit(value):
    bpy.data.objects["Cube"].location.x = value
    bpy.ops.ed.undo_push(message=f"x={value}"); native_dirty[0] = True
def settle(): pass                      # settling now happens as each load ends
import atexit; atexit.register(lambda: pt._tabs and pt.unregister())
def make(name, value):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = value
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
A, B, C, D = make("alpha", 0.0), make("beta", 50.0), make("gamma", 80.0), make("delta", 90.0)
bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register()
for p in (A, B, C): bpy.ops.project_tabs.open(filepath=p)
tabA, tabB, tabC = pt._tabs
go = lambda tab: bpy.ops.project_tabs.switch(tab_id=tab.tab_id)
session_files = lambda: sorted(os.listdir(pt._draft_directory)) if pt._draft_directory and os.path.isdir(pt._draft_directory) else []

# --- looking at a tab costs nothing: no save on the way out, its own file on the way back
writes = []
real_write = pt._write_working_copy
pt._write_working_copy = lambda *a, **k: (writes.append(a[0].label), real_write(*a, **k))[1]
go(tabA); settle()
before = session_files(); writes.clear()
go(tabB)
check("leaving an untouched tab writes nothing", not writes and session_files() == before, writes)
bpy.ops.project_tabs.open(filepath=D); tabD = pt._active; settle(); writes.clear()
go(tabA)
check("a tab opened from its file and only looked at keeps no working copy", not writes and not tabD.draft_path and tabD in pt._tabs, (writes, tabD.draft_path))
settle(); go(tabD)
check("and it comes back from its own file", x() == 90.0 and bpy.data.filepath == D and not writes)
settle(); bpy.ops.project_tabs.close()
check("closed again", tabD not in pt._tabs and len(pt._tabs) == 3)
go(tabB); go(tabA); writes.clear()
check("a tab left the moment it arrives is already settled: nothing is written", (go(tabB), go(tabA))[1] == {"FINISHED"} and writes == [], writes)
writes.clear()

# --- a change of any kind brings the working copy back
settle(); pt._mark_touched()
go(tabB)
check("a re-evaluated scene (script edit, frame change) is written", writes == ["alpha"] and tabA.draft_path and not tabA.draft_dirty, writes)
go(tabA); settle(); writes.clear()
go(tabB)
check("resumed and untouched: the working copy is reused as it is", not writes and os.path.isfile(tabA.draft_path))
go(tabA); edit(1.0); edit(2.0); settle(); writes.clear()
go(tabB)
check("edits are written; the copy this visit started from becomes the oldest undo step for free",
      writes.count("alpha") == 2 and tabA.draft_dirty and len(tabA.undo_states) == 2, writes)
go(tabA); settle(); writes.clear()
kept = (tabA.draft_path, tabA.draft_stamp, [s[0] for s in tabA.undo_states])
go(tabB); go(tabA)
check("unsaved tab, visited without touching: nothing rewritten, undo steps intact",
      "alpha" not in writes and (tabA.draft_path, tabA.draft_stamp, [s[0] for s in tabA.undo_states]) == kept and x() == 2.0 and pt._tab_unsaved(tabA), writes)
check("Ctrl+Z still reaches the steps from before", bpy.ops.project_tabs.undo() == {"FINISHED"} and x() == 1.0)
writes.clear()
check("down to the reused one, and back up, without writing anything",
      bpy.ops.project_tabs.undo() == {"FINISHED"} and x() == 0.0 and not bpy.ops.project_tabs.undo.poll()
      and bpy.ops.project_tabs.redo() == {"FINISHED"} and x() == 1.0 and not writes, (x(), writes))
settle(); writes.clear(); go(tabB); go(tabA)
check("stepped back and untouched: still nothing rewritten, redo intact", "alpha" not in writes and x() == 1.0 and bpy.ops.project_tabs.redo.poll() and bpy.ops.project_tabs.redo() == {"FINISHED"} and x() == 2.0, writes)
bpy.ops.wm.save_mainfile()
check("saving makes the file the working copy again", not tabA.draft_path and not pt._touched and pt._resumed_from is None)
pt._write_working_copy = real_write

# --- Blender's autosave is taken, not copied
go(tabB); edit(51.0)
native = pt._native_autosave_path()
copies = []
real_copy = pt._copy_draft_bytes
pt._copy_draft_bytes = lambda *a, **k: (copies.append(a[0]), real_copy(*a, **k))[1]
go(tabC)
check("working copy made by renaming the autosave", not copies and not os.path.exists(native) and os.path.isfile(tabB.draft_path))
go(tabB)
check("and it restores", x() == 51.0 and bpy.data.filepath == B)
edit(52.0)
real_replace = os.replace
def refuse_once(src, dst, _state=[True]):
    if _state[0] and src.endswith("_autosave.blend") and os.path.dirname(src) != pt._draft_directory:
        _state[0] = False; raise PermissionError("held by a scanner")
    return real_replace(src, dst)
os.replace = refuse_once
go(tabC); os.replace = real_replace
check("falls back to copying when the rename is refused", len(copies) == 1 and os.path.isfile(tabB.draft_path))
go(tabB)
check("copied working copy restores too", x() == 52.0)
pt._copy_draft_bytes = real_copy
check("no stray files in the session folder", not [f for f in session_files() if f.endswith(".part") or f.startswith(("read-", "write-"))], session_files())

# --- aggregate and interface data do not belong to project-content scans
check("datablock scans exclude the aggregate and interface collections",
      not {"all_ids", "window_managers", "screens", "workspaces", "libraries"}.intersection(pt._datablock_collections()))
before_ui = pt._content_signature()
manager, workspace = bpy.context.window_manager, bpy.data.workspaces[0]
manager["project_tabs_test_ui"] = True; workspace["project_tabs_test_ui"] = True
check("interface custom properties do not change the project-content signature", pt._content_signature() == before_ui)
del manager["project_tabs_test_ui"]; del workspace["project_tabs_test_ui"]

# --- orphaned datablocks survive without building a user map
bpy.data.meshes.new("Spare"); bpy.data.materials.new("Loose"); native_dirty[0] = True
real_user_map = bpy.data.user_map
go(tabC)
check("orphans recorded by collection", ("meshes", "Spare") in tabB.draft_orphans and ("materials", "Loose") in tabB.draft_orphans, tabB.draft_orphans)
go(tabB)
spare, loose = bpy.data.meshes.get("Spare"), bpy.data.materials.get("Loose")
check("orphans come back, still without users or fake users", spare is not None and loose is not None and spare.users == 0 and not spare.use_fake_user and not loose.use_fake_user)
bpy.ops.wm.save_mainfile()

# --- a clean tab whose file changed on disk can still be left
go(tabC)
time.sleep(0.01); shutil.copy(A, C)
check("clean tab over a changed file: switching away works", go(tabA) == {"FINISHED"} and pt._active is tabA)
check("and coming back opens the newer file", go(tabC) == {"FINISHED"} and x() == 2.0 and bpy.data.filepath == C, x())

# --- one file, one tab, however its path is spelled
real_normcase = os.path.normcase
os.path.normcase = lambda p: p.lower()          # how Windows compares paths
shout = os.path.join(os.path.dirname(A), "ALPHA.BLEND")
check("a differently-cased path finds the same tab", pt._find(shout) is tabA and pt._same_path(shout, A))
os.path.normcase = real_normcase
check("distinct files stay distinct", pt._find(os.path.join(d, "alphabet.blend")) is None)

# --- the tab strip: stable numbers, strings kept alive, one pass per redraw
wm = bpy.context.window_manager
pt._strip_rebuild()
ids = [i[0] for i in pt._strip_items]
check("strip lists the tabs with stable numbers", ids == [t.tab_id for t in pt._tabs] and [i[3] for i in pt._strip_items] == [t.number for t in pt._tabs] and len({t.number for t in pt._tabs}) == 3)
check("every string handed to Blender is kept alive", all(i[k] is pt._strings[i[k]] for i in pt._strip_items for k in range(3)))
pt._tabs.reverse()                               # reordered before the next redraw
check("a stale strip still selects the right tab", wm.project_tabs_strip_a == pt._active.tab_id)
pt._strip_enum_set(None, tabB.number)
check("a press is matched by number, not by position", pt._pressed_tab == tabB.tab_id)
pt._pressed_tab = ""; pt._tabs.reverse()
scans = []
real_images = pt._images_have_edits
pt._images_have_edits = lambda: (scans.append(1), real_images())[1]
calls = []
class Rec:
    def __init__(self): object.__setattr__(self, "props", {})
    def __setattr__(self, k, v): self.props[k] = v
    def __getattr__(self, name):
        if name.startswith("__"): raise AttributeError(name)
        return lambda *a, **k: (calls.append(name), Rec())[1]
ctx = types.SimpleNamespace(window_manager=wm, region=types.SimpleNamespace(alignment="NONE", width=1600),
                            preferences=types.SimpleNamespace(system=types.SimpleNamespace(ui_scale=1.0)))
pt._draw_topbar(types.SimpleNamespace(layout=Rec()), ctx)
check("one redraw scans the project's images once", len(scans) == 1 and calls.count("prop_enum") == 3, (len(scans), calls))
pt._images_have_edits = real_images

# --- a save queue can never stay stuck
pt._review = pt._Review([tabA], "CLOSE", pt._review_source(), tabA)
check("a save queue without its timer is dropped instead of blocking the tabs", not pt._review_busy() and pt._review is None)
pt._review = pt._Review([tabA], "CLOSE", pt._review_source(), tabA, waiting=True)
check("a queue waiting on Save As counts as busy", pt._review_busy()); pt._review = None
pt._popup_message = lambda *a: calls.append("popup")
real_step = pt._review_step
pt._review_step = lambda context, review: (_ for _ in ()).throw(KeyError("boom"))
pt._review = pt._Review([tabA], "CLOSE", pt._review_source(), tabA); calls.clear()
import io, contextlib
with contextlib.redirect_stderr(io.StringIO()):
    r = pt._continue_review()
check("an unexpected error ends the queue cleanly", r is None and pt._review is None and calls == ["popup"])
pt._review_step = real_step

# --- updating or re-enabling the add-on keeps the tabs
go(tabA); edit(5.0); go(tabB); edit(53.0)
before = [(t.label, t.path, t.draft_dirty, t.tab_id) for t in pt._tabs]
hA, draftA = sha(A), tabA.draft_path
pt.unregister()
check("disabled: no tabs, unsaved working copy still on disk", not pt._tabs and os.path.isfile(draftA) and pt._SESSION_KEY in sys.modules)
pt.register(); patch()
after = [(t.label, t.path, t.draft_dirty, t.tab_id) for t in pt._tabs]
check("re-enabled: the same tabs, in order, with their unsaved state", after == before and pt._active.path == B and pt._recovered is False and pt._SESSION_KEY not in sys.modules, after)
native_dirty[0] = True
tabA, tabB, tabC = pt._tabs
check("the tab in front still counts as unsaved", pt._tab_unsaved(tabB) and x() == 53.0)
go(tabA)
check("a background tab's unsaved work survives the reload", x() == 5.0 and bpy.data.filepath == A and sha(A) == hA and pt._tab_unsaved(tabA))
go(tabB)
check("and so does the one that was in front", x() == 53.0)
pt.unregister(); sys.modules[pt._SESSION_KEY].state["pid"] = -1; pt.register(); patch()
check("tabs from another Blender process are never adopted", len(pt._tabs) == 1)
for t in list(pt._tabs): t.draft_dirty = False
pt.unregister(); sys.modules.pop(pt._SESSION_KEY, None)
print(f"\n{len(passed)} checks passed")
