"""Headless run for the integrity fixes: failure paths that used to block or mislead."""
import os, sys, tempfile, hashlib, time, shutil, subprocess, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()
_load.skip_before((5, 2, 0), "tabs keep unsaved changes from Blender 5.2 on; see test_legacy.py")

d = tempfile.mkdtemp(prefix="pt-integrity-")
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
    # history with one step whenever a file loads.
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
import atexit; atexit.register(lambda: pt._tabs and pt.unregister())
def make(name, value):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = value
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
A, B, C, D = make("alpha", 0.0), make("beta", 50.0), make("gamma", 80.0), make("delta", 90.0)
bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register()
go = lambda tab: bpy.ops.project_tabs.switch(tab_id=tab.tab_id)
def messages(action):
    pt._report_sink = sink = []
    try:
        result = action()
    finally:
        pt._report_sink = None
    return result, sink
for p in (A, B): bpy.ops.project_tabs.open(filepath=p)
tabA, tabB = pt._tabs

# --- a project whose file changed on disk while it had unsaved changes can still be left
go(tabA); edit(5.0)
time.sleep(0.01); shutil.copy(C, A); hA = sha(A)
r, said = messages(lambda: go(tabB))
check("leaving is not blocked", r == {"FINISHED"} and pt._active is tabB and tabA.draft_dirty, (r, labels()))
check("the user is told what will happen", any("changed on disk by another program" in m for m in said), said)
check("the newer file is not touched", sha(A) == hA)
r, said = messages(lambda: go(tabA))
recovery = [t for t in pt._tabs if t.recovery_only]
check("coming back opens the newer file, with the unsaved state beside it as a Recovery tab",
      r == {"FINISHED"} and bpy.data.filepath == A and x() == 80.0 and len(recovery) == 1
      and os.path.isfile(recovery[0].draft_path) and sha(A) == hA, (labels(), x()))
editable = pt._active
check("the Recovery tab still refuses to load as the project", "CANCELLED" in bpy.ops.project_tabs.switch("EXEC_DEFAULT", tab_id=recovery[0].tab_id))
bpy.ops.project_tabs.close(tab_id=recovery[0].tab_id)
tabA = editable

# --- working copies removed or replaced outside the add-on
bpy.ops.project_tabs.open(filepath=C); tabC = pt._active; edit(7.0)
bpy.ops.project_tabs.new(); tabU = pt._active; edit(8.0)
bpy.ops.project_tabs.open(filepath=D); tabD = pt._active; edit(9.0)
go(tabB)
check("three tabs with unsaved working copies", tabC.draft_dirty and tabU.draft_dirty and tabD.draft_dirty)
with open(tabD.draft_path, "ab") as stream:
    stream.write(b"tampered")                           # something rewrote one copy
session = pt._draft_directory
for name in os.listdir(session):
    if name.startswith(("gamma", "Untitled")):
        os.unlink(os.path.join(session, name))          # the user cleaned the recovery folder
r, said = messages(lambda: go(tabC))
check("a removed copy: the saved file opens instead, and the user is told",
      r == {"FINISHED"} and bpy.data.filepath == C and x() == 80.0 and not pt._tab_unsaved(tabC)
      and any("removed from the recovery folder" in m for m in said), (r, said, x()))
r, said = messages(lambda: go(tabU))
check("a removed Untitled copy: the tab closes, nothing is loaded",
      r == {"CANCELLED"} and tabU not in pt._tabs and pt._active is tabC and any("was closed" in m for m in said), (r, said, labels()))
r, said = messages(lambda: go(tabD))
check("a replaced copy: never loaded as the project; kept as a Recovery tab, the saved file opens",
      r == {"FINISHED"} and bpy.data.filepath == D and x() == 90.0 and tabD.recovery_only
      and any("changed outside Project Tabs" in m for m in said), (r, said, labels()))
bpy.ops.project_tabs.close(tab_id=tabD.tab_id)

# --- the session folder itself was removed: it comes back
go(tabC); edit(10.0)
shutil.rmtree(pt._draft_directory)
r = go(tabB)
check("the session folder is created again, with its owner marker",
      r == {"FINISHED"} and os.path.isdir(pt._draft_directory) and os.path.isfile(tabC.draft_path)
      and open(os.path.join(pt._draft_directory, pt._OWNER_FILE)).read() == str(os.getpid()), (r, labels()))
check("a tab whose clean copy went with the folder opens from its file", bpy.data.filepath == B and x() == 50.0)
go(tabC)
check("and the copy written there restores", x() == 10.0 and bpy.data.filepath == C)
bpy.ops.wm.save_mainfile()

# --- old session folders: removed only when no Blender owns them
root = pt._draft_root()
sleeper = subprocess.Popen(["sleep", "60"])
gone = subprocess.Popen(["true"]); gone.wait()
def old_session(name, owner):
    folder = os.path.join(root, name); os.makedirs(folder, exist_ok=True)
    draft = os.path.join(folder, "x_autosave.blend"); open(draft, "w").write("x")
    if owner is not None:
        open(os.path.join(folder, pt._OWNER_FILE), "w").write(str(owner))
    past = time.time() - 40 * 86400
    for path in os.listdir(folder):
        os.utime(os.path.join(folder, path), (past, past))
    os.utime(folder, (past, past))
    return folder
live, dead, unowned = old_session("session-live", sleeper.pid), old_session("session-dead", gone.pid), old_session("session-unowned", None)
pt._prune_old_drafts()
check("an old folder whose Blender still runs is kept", os.path.isdir(live))
check("old folders whose Blender is gone are removed", not os.path.exists(dead) and not os.path.exists(unowned))
check("this session's folder is kept", os.path.isdir(pt._draft_directory))
check("our own process counts as running", pt._process_alive(os.getpid()) and not pt._process_alive(gone.pid) and not pt._process_alive(0))
sleeper.kill(); sleeper.wait(); shutil.rmtree(live)

# --- a staging file left by a crash during an autosave
go(tabA); edit(11.0)
stage = pt._native_autosave_path() + "@"
open(stage, "w").write("partial")
r = go(tabB)
check("a leftover staging file no longer blocks leaving the tab", r == {"FINISHED"} and not os.path.lexists(stage) and tabA.draft_dirty)
go(tabA); edit(12.0)
target = os.path.join(d, "victim.blend"); open(target, "w").write("keep me")
if not _load.try_link(os.symlink, target, stage):
    # Windows without Developer Mode: a link cannot be planted, so put a folder
    # there instead, which is refused the same way.
    os.mkdir(stage)
def refused():
    try:
        return go(tabB)
    except RuntimeError as error:                         # an operator error raises in Python
        return {"CANCELLED", str(error)}
r, said = messages(refused)
check("a link there is refused, and nothing is written through it",
      "CANCELLED" in r and pt._active is tabA and open(target).read() == "keep me"
      and any("staging path" in m for m in said), (r, said))
os.rmdir(stage) if os.path.isdir(stage) and not os.path.islink(stage) else os.unlink(stage)
check("with the link gone, leaving works again", go(tabB) == {"FINISHED"})

# --- Save As over a file another tab holds drops that tab's undo steps
go(tabA); edit(13.0); go(tabB); go(tabA)
steps = [s[0] for s in tabA.undo_states]
check("tab A has undo steps across the switch", steps and all(os.path.isfile(p) for p in steps))
bpy.ops.wm.save_mainfile()
check("saved", not pt._tab_unsaved(tabA))
go(tabB)
bpy.ops.wm.save_as_mainfile(filepath=A)
check("B saved over A's file: A's undo steps are gone with it",
      not any(os.path.exists(p) for p in steps) and len([t for t in pt._tabs if t.path == A]) == 1 and pt._active.path == A, labels())
tabA = pt._active
tabB = pt._tabs[[t.path for t in pt._tabs].index(B)] if B in [t.path for t in pt._tabs] else None
bpy.ops.wm.save_as_mainfile(filepath=B)                # back to two separate files
tabB = pt._active
bpy.ops.project_tabs.open(filepath=A); tabA = pt._active

# --- Blender trimmed its own undo history: undo never jumps past the gap
edit_prefs = bpy.context.preferences.edit
steps_before = edit_prefs.undo_steps
edit_prefs.undo_steps = 5                                 # Blender keeps at most 5 steps
go(tabA); edit(1.0); edit(2.0); go(tabB); go(tabA)
check("first visit keeps both steps", len(tabA.undo_states) == 2)
for v in (3.0, 4.0, 5.0, 6.0, 7.0, 8.0): edit(v)
go(tabB); go(tabA)
seen = [x()]
while bpy.ops.ed.undo.poll() or bpy.ops.project_tabs.undo.poll():
    bpy.ops.ed.undo() if bpy.ops.ed.undo.poll() else bpy.ops.project_tabs.undo()
    seen.append(x())
check("only the steps Blender still had are offered, in order, with nothing from beyond the gap",
      seen == [8.0, 7.0, 6.0, 5.0, 4.0, 3.0], seen)
edit_prefs.undo_steps = steps_before
while bpy.ops.project_tabs.redo.poll(): bpy.ops.project_tabs.redo()
check("redo returns to the newest state", x() == 8.0)
bpy.ops.wm.save_mainfile()

# --- private copies of Untitled projects render no preview image
files = bpy.context.preferences.filepaths
if hasattr(files, "file_preview_type"):
    previews = []
    @bpy.app.handlers.persistent
    def _watch(*_): previews.append(files.file_preview_type)
    bpy.app.handlers.save_pre.append(_watch)
    files.file_preview_type = "CAMERA"; bpy.context.preferences.is_dirty = False
    bpy.ops.project_tabs.new(); tabU = pt._active; edit(20.0); go(tabB)
    bpy.app.handlers.save_pre.remove(_watch)
    check("no preview is rendered for the copy, and the preference is put back untouched",
          previews and set(previews) == {"NONE"} and files.file_preview_type == "CAMERA"
          and not bpy.context.preferences.is_dirty, previews)
    files.file_preview_type = "AUTO"
    bpy.ops.project_tabs.close(tab_id=tabU.tab_id, action="DISCARD")

# --- orphan bookkeeping leaves interface data alone
kinds = pt._datablock_collections()
check("orphan scan skips interface data and libraries",
      "meshes" in kinds and "images" in kinds and not {"screens", "workspaces", "window_managers", "libraries"} & set(kinds))

# --- updating the add-on: a clean Untitled tab without a copy is not brought back as a dead tab
bpy.ops.project_tabs.new(); go(tabB)
check("a clean Untitled tab in the background", any(not t.path for t in pt._tabs))
pt.unregister(); pt.register(); patch()
check("after a reload no tab is left with nothing to open", all(t.path or t.draft_path for t in pt._tabs), labels())
check("the other tabs are back", {t.path for t in pt._tabs} >= {A, B} and pt._active.path == B, labels())

# --- quitting from the operating system with no window in context still keeps a recovery copy
go(tabA) if pt._find(A) is not pt._active else None
tabA = pt._find(A); edit(30.0)
pt._ask_at_exit = lambda text, question=True: None
pt._reviewed_exit = False
for t_ in pt._tabs:
    if t_ is not pt._active: t_.draft_dirty = False      # only the front tab is in question here
with bpy.context.temp_override(window=None):
    check("the context has no window", bpy.context.window is None)
    pt._on_exit(True)
check("the unsaved front tab was kept as a recovery copy", tabA.draft_dirty and os.path.isfile(tabA.draft_path), (tabA.draft_path,))
pt._cleanup_drafts()
pt.unregister(); sys.modules.pop(pt._SESSION_KEY, None)
print(f"\n{len(passed)} checks passed")
