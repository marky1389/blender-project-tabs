"""Headless regression run for Project Tabs (Blender 5.2 Python module)."""
import os, sys, tempfile, hashlib, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()
_load.skip_before((5, 2, 0), "tabs keep unsaved changes from Blender 5.2 on; see test_legacy.py")

d = tempfile.mkdtemp(prefix="pt-test-")
os.environ["BLENDER_USER_CONFIG"] = os.path.join(d, "config")
passed = []
def check(name, cond, extra=""):
    if not cond:
        print("FAIL:", name, extra); sys.exit(1)
    passed.append(name); print("ok  :", name)
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def labels(): return [t.label + ("*" if pt._tab_unsaved(t) else "") for t in pt._tabs]
def run_timers(fn, limit=50):
    # bpy.app.timers do not fire in the Python module, so step them by hand.
    for _ in range(limit):
        if fn() is None: return
    raise AssertionError("timer did not finish")

def make(name, x):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = x
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
A, B, C = make("alpha", 1.0), make("beta", 2.0), make("gamma", 3.0)
bpy.ops.wm.read_factory_settings(use_empty=False)

# The Python module has no event loop, so Blender never processes the
# file-read notifier that clears its "modified" flag in the real application.
# Emulate that: the flag is set by touch() and cleared by every load and save.
native_dirty = [False]
@bpy.app.handlers.persistent
def _clear_native(*_): native_dirty[0] = False
bpy.app.handlers.load_post.append(_clear_native); bpy.app.handlers.save_post.append(_clear_native)
pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
def touch(): native_dirty[0] = True
import atexit; atexit.register(lambda: pt._tabs and pt.unregister())

pt.register()
check("starts with one Untitled tab", labels() == ["Untitled"])

# --- opening replaces the untouched Untitled tab
check("open A", bpy.ops.project_tabs.open(filepath=A) == {"FINISHED"})
check("untouched Untitled tab was replaced", labels() == ["alpha"], labels())
bpy.ops.project_tabs.open(filepath=B); bpy.ops.project_tabs.open(filepath=C)
check("three tabs", labels() == ["alpha", "beta", "gamma"] and pt._active.label == "gamma")
check("opening an open file switches to its tab", bpy.ops.project_tabs.open(filepath=A) == {"FINISHED"} and pt._active.label == "alpha" and len(pt._tabs) == 3)

# --- switch from Edit Mode with unsaved edits, originals untouched
hA = sha(A)
ob = bpy.data.objects["Cube"]; bpy.context.view_layer.objects.active = ob
bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.mesh.subdivide(number_cuts=2)
touch()
tabA, tabB, tabC = pt._tabs
check("switch away from Edit Mode", bpy.ops.project_tabs.switch(tab_id=tabB.tab_id) == {"FINISHED"} and pt._active is tabB, bpy.context.mode)
check("B loaded at its own path", bpy.data.filepath == B and bpy.data.objects["Cube"].location.x == 2.0)
check("A file untouched on disk", sha(A) == hA)
check("A marked unsaved in background", labels() == ["alpha*", "beta", "gamma"], labels())
check("switch back", bpy.ops.project_tabs.switch(tab_id=tabA.tab_id) == {"FINISHED"})
check("A resumes in Edit Mode with edits and its save path", bpy.context.mode == "EDIT_MESH" and bpy.data.filepath == A)
bpy.ops.object.mode_set(mode="OBJECT")
check("edit-mode geometry kept", len(bpy.data.objects["Cube"].data.vertices) > 8, len(bpy.data.objects["Cube"].data.vertices))
check("A still unsaved after resume", pt._tab_unsaved(tabA))

# --- sculpt mode + unsaved image edits no longer block
img = bpy.data.images.new("Paint", 4, 4); img.pixels = [1.0, 0.0, 1.0, 1.0] * 16
check("image dirty", img.is_dirty)
bpy.ops.object.mode_set(mode="SCULPT")
check("switch from Sculpt Mode with dirty image", bpy.ops.project_tabs.cycle(direction="NEXT") == {"FINISHED"} and pt._active is tabB)
check("cycle previous returns", bpy.ops.project_tabs.cycle(direction="PREVIOUS") == {"FINISHED"} and pt._active is tabA)
img = bpy.data.images["Paint"]
check("sculpt mode + painted pixels restored", bpy.context.mode == "SCULPT" and img.is_dirty and tuple(round(v, 2) for v in img.pixels[:4]) == (1.0, 0.0, 1.0, 1.0))
bpy.ops.object.mode_set(mode="OBJECT")

# --- native save clears the mark and removes the working copy
draft = tabA.draft_path
check("draft exists while unsaved", os.path.isfile(draft))
img.pack()
bpy.ops.wm.save_mainfile()
check("save clears unsaved state and draft", not pt._tab_unsaved(tabA) and not tabA.draft_path and not os.path.exists(draft), (pt._recovered, pt._history_changed, bpy.data.is_dirty, pt._images_have_edits()))
check("saved file changed", sha(A) != hA)

# --- reorder
bpy.ops.project_tabs.move(tab_id=tabC.tab_id, direction="FIRST")
check("move first", labels() == ["gamma", "alpha", "beta"])
bpy.ops.project_tabs.move(direction="RIGHT")
check("move active right", labels() == ["gamma", "beta", "alpha"] and pt._active is tabA)
check("move past the end is a no-op", bpy.ops.project_tabs.move(direction="RIGHT") == {"CANCELLED"})

# --- close: clean tabs close at once, no dialogs
check("close clean inactive", bpy.ops.project_tabs.close(tab_id=tabB.tab_id) == {"FINISHED"} and labels() == ["gamma", "alpha"])
check("close clean active goes to neighbor", bpy.ops.project_tabs.close() == {"FINISHED"} and labels() == ["gamma"] and bpy.data.filepath == C)

# --- close dirty: ask, then discard
bpy.ops.project_tabs.open(filepath=A); bpy.ops.project_tabs.open(filepath=B)
tabC, tabA, tabB = pt._tabs
bpy.data.objects["Cube"].location.x = 22.0; touch()
hB = sha(B)
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id)
check("B unsaved in background", labels() == ["gamma", "alpha", "beta*"], labels())
asked = []
orig_show = pt._show_dialog
def fake_show(context, dialog):
    # Blender's dialogs need a window; record the question instead.
    dialog.generation = pt._load_generation
    pt._dialogs[dialog.token] = dialog
    asked.append(dialog); return True
def answer(choice, dialog=None):
    assert pt._answer(dialog or asked[-1], choice)
    pt._deliver_answers()
pt._show_dialog = fake_show
check("close dirty asks first, in Blender's own words", bpy.ops.project_tabs.close(tab_id=tabB.tab_id) == {"FINISHED"} and len(asked) == 1 and tabB in pt._tabs
      and asked[0].question and asked[0].title == "Save changes before closing?" and asked[0].lines == ("beta.blend",), [(q.title, q.lines) for q in asked])
answer("CANCEL")
check("Cancel in the question keeps the tab", tabB in pt._tabs and not pt._dialogs and pt._active is tabA)
check("cancel keeps tab", bpy.ops.project_tabs.close(tab_id=tabB.tab_id, action="CANCEL") == {"CANCELLED"} and tabB in pt._tabs)
# save-and-close of a background tab: come back to where we were
bpy.ops.project_tabs.close(tab_id=tabB.tab_id, action="SAVE")
check("save review queued", pt._review is not None)
run_timers(pt._continue_review)
check("background tab saved, closed, and we are back on A", labels() == ["gamma", "alpha"] and pt._active is tabA and bpy.data.filepath == A and sha(B) != hB, (labels(), bpy.data.filepath))
bpy.ops.wm.open_mainfile(filepath=B)   # native open also becomes a tab
check("native open adds a tab", labels() == ["gamma", "alpha", "beta"] and bpy.data.objects["Cube"].location.x == 22.0)
tabB = pt._active
bpy.data.objects["Cube"].location.x = 99.0; touch()
hB = sha(B)
bpy.ops.project_tabs.switch(tab_id=tabC.tab_id)
draftB = tabB.draft_path
check("discard closes without saving and deletes working copy", bpy.ops.project_tabs.close(tab_id=tabB.tab_id, action="DISCARD") == {"FINISHED"} and labels() == ["gamma", "alpha"] and sha(B) == hB and not os.path.exists(draftB))

# --- new project tabs, untitled keeps state, save-as via review
bpy.ops.project_tabs.new()
check("new untitled tab", labels() == ["gamma", "alpha", "Untitled"] and bpy.data.filepath == "")
tabU = pt._active
bpy.data.objects["Cube"].location.x = 7.0; touch()
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id)
check("untitled kept in background", labels() == ["gamma", "alpha", "Untitled*"], labels())
bpy.ops.project_tabs.switch(tab_id=tabU.tab_id)
check("untitled resumes untitled with edits", bpy.data.filepath == "" and bpy.data.objects["Cube"].location.x == 7.0)
bpy.ops.project_tabs.close_others()
check("close others keeps current, and only it", labels() == ["Untitled*"], labels())

# --- quit prompt logic
asked.clear()
check("quit asks about the tab in front", bpy.ops.project_tabs.quit() == {"FINISHED"} and run_timers(pt._continue_review) is None
      and len(asked) == 1 and asked[0].title == "Save changes before quitting?" and asked[0].lines == ("Untitled.blend",)
      and asked[0].save_text == "Save As…", [(q.title, q.lines) for q in asked])
answer("CANCEL")
check("Cancel ends the quit, nothing else changes", pt._review is None and labels() == ["Untitled*"])
pt._show_dialog = orig_show

# --- project file rewritten by something else while its tab was in the background
bpy.ops.project_tabs.open(filepath=A); tabA = pt._active
bpy.ops.project_tabs.open(filepath=C); tabC = pt._active
import shutil
time.sleep(0.01); shutil.copy(B, A)             # alpha.blend replaced; tab A has no unsaved work
check("clean tab simply loads the newer file", bpy.ops.project_tabs.switch(tab_id=tabA.tab_id) == {"FINISHED"} and bpy.data.objects["Cube"].location.x == 22.0 and len(pt._tabs) == 3, labels())
bpy.data.objects["Cube"].location.x = 5.0; touch()
bpy.ops.project_tabs.switch(tab_id=tabC.tab_id)
time.sleep(0.01); shutil.copy(C, A); hA = sha(A)   # replaced again, now behind unsaved work
r = bpy.ops.project_tabs.switch(tab_id=tabA.tab_id)
check("unsaved tab is set aside, newer file opens, nothing overwritten",
      r == {"FINISHED"} and labels() == ["Untitled*", "alpha", "Recovery · alpha", "gamma"] and bpy.data.filepath == A
      and bpy.data.objects["Cube"].location.x == 3.0 and sha(A) == hA and os.path.isfile(tabA.draft_path), labels())
check("recovery tab reports how to recover instead of loading", "CANCELLED" in bpy.ops.project_tabs.switch("EXEC_DEFAULT", tab_id=tabA.tab_id) and bpy.data.filepath == A)

# --- cleanup of working copies
session = pt._draft_directory
clean = [t for t in pt._tabs if t.draft_path and not t.draft_dirty]
pt._cleanup_drafts()
left = sorted(f for f in os.listdir(session) if f not in pt._SESSION_FILES and f != pt._MANIFEST_FILE) if os.path.isdir(session) else []
check("cleanup keeps only unsaved working copies", all(not t.draft_path for t in clean) and len(left) == sum(1 for t in pt._tabs if t.draft_dirty), left)
import json
listed = json.load(open(os.path.join(session, pt._MANIFEST_FILE)))["tabs"]
check("the list of unsaved tabs names exactly those copies",
      sorted(e["draft"] for e in listed) == left and sorted((e["path"], e["recovery"]) for e in listed) == [("", False), (A, True)], listed)
old = os.path.join(pt._draft_root(), "session-old"); os.makedirs(old); f = os.path.join(old, "x_autosave.blend"); open(f, "w").write("x")
past = time.time() - 40 * 86400; os.utime(f, (past, past)); os.utime(old, (past, past))
pt._prune_old_drafts()
check("old sessions pruned, current kept", not os.path.exists(old) and os.path.isdir(session))

pt.unregister()
check("unregister leaves no handlers", pt._load_post not in bpy.app.handlers.load_post and not pt._tabs)
pt.register(); pt.unregister()
print(f"\n{len(passed)} checks passed")
