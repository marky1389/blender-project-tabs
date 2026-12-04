"""Headless run: tabs left with unsaved changes come back at the next start, and nothing is lost on the way."""
import os, sys, tempfile, hashlib, json, time, types, shutil
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()
_load.skip_before((5, 2, 0), "tabs keep unsaved changes from Blender 5.2 on; see test_legacy.py")

d = tempfile.mkdtemp(prefix="pt-restore-")
os.environ["BLENDER_USER_CONFIG"] = os.path.join(d, "config")
passed = []
def check(name, cond, extra=""):
    if not cond:
        print("FAIL:", name, extra); sys.exit(1)
    passed.append(name); print("ok  :", name)
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def labels(): return [t.label + ("*" if pt._tab_unsaved(t) else "") for t in pt._tabs]
def run_timers(fn, limit=50):
    for _ in range(limit):
        if fn() is None: return
    raise AssertionError("timer did not finish")
native_dirty = [False]
@bpy.app.handlers.persistent
def _clear_native(*_): native_dirty[0] = False
bpy.app.handlers.load_post.append(_clear_native); bpy.app.handlers.save_post.append(_clear_native)
def patch():
    pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
    pt._blender_sees_edits = lambda: native_dirty[0] or pt._images_have_edits()
patch()
def x(): return bpy.data.objects["Cube"].location.x
def touch(v):
    bpy.data.objects["Cube"].location.x = v; native_dirty[0] = True
def make(name, v):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = v
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
A, B, C = make("alpha", 1.0), make("beta", 2.0), make("gamma", 3.0)
notices = []
def notice_show(context, dialog):
    notices.append(dialog); return True
pt._show_dialog = notice_show
def restore_now():
    # What the startup timer does once Blender's window is up (it skips Blender in background mode).
    return pt._reopen_left_tabs(bpy.context)

def end_process():
    """What the operating system does when Blender ends: the session lock goes with it."""
    pt._release_lock(pt._session_lock); pt._session_lock = None

def new_process(crash=False):
    """Start over as a fresh Blender would: no tabs in memory, a session folder of its own."""
    folder = pt._draft_directory
    path = os.path.join(folder, pt._MANIFEST_FILE) if folder else ""
    snapshot = open(path, "rb").read() if crash and os.path.exists(path) else None
    pt.unregister()
    if snapshot is not None:
        # A crash runs nothing at all: the list stays exactly as the last change left it.
        open(path, "wb").write(snapshot)
    sys.modules.pop(pt._SESSION_KEY, None)
    end_process()
    pt._draft_directory = ""; pt._manifest_written = None; pt._reviewed_exit = False; pt._exiting = False
    pt._tabs.clear(); pt._active = None
    bpy.ops.wm.read_factory_settings(use_empty=False)
    pt.register(); patch()

def listed(folder=None):
    path = os.path.join(folder or pt._draft_directory, pt._MANIFEST_FILE)
    return json.load(open(path)) if os.path.exists(path) else None

bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register(); patch()

# --- 1. the window is closed with unsaved tabs behind the one in front --------------------
for p in (A, B, C): bpy.ops.project_tabs.open(filepath=p)
tabA, tabB, tabC = pt._tabs
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id); touch(11.0)
bpy.ops.project_tabs.switch(tab_id=tabB.tab_id); touch(12.0)
bpy.ops.project_tabs.new(); touch(13.0)
bpy.ops.project_tabs.switch(tab_id=tabC.tab_id)
check("three unsaved tabs behind a clean one", labels() == ["alpha*", "beta*", "gamma", "Untitled*"], labels())
hashes = sha(A), sha(B), sha(C)
session = pt._draft_directory
check("a session holds a lock of its own while Blender runs",
      pt._session_lock is not None and os.path.isfile(os.path.join(session, pt._LOCKING_FILE)))
ended, lock = pt._session_owner_gone(session)
check("...so another Blender sees it is still running", not ended and lock is None)
pt._on_exit(True)
data = listed(session)
check("closing the window lists every unsaved tab, saves nothing", data["closed"] is True
      and sorted(e["path"] for e in data["tabs"]) == ["", A, B] and (sha(A), sha(B), sha(C)) == hashes, data)
new_process()
check("a new Blender starts with one tab", labels() == ["Untitled"], labels())
ended, lock = pt._session_owner_gone(session); pt._release_lock(lock)
check("the session that closed is no longer locked", ended and lock is not None)
notices.clear(); restore_now()
check("the unsaved tabs are open again", labels() == ["Untitled", "alpha*", "beta*", "Untitled*"], labels())
check("one message says so, inside Blender", len(notices) == 1 and notices[0].title == "Unsaved Tabs Reopened"
      and not notices[0].question and any("when Blender last closed" in line for line in notices[0].lines), [n.lines for n in notices])
check("their copies moved into the new session, and the emptied old session folder is gone",
      all(os.path.dirname(t.draft_path) == pt._draft_directory for t in pt._tabs[1:]) and not os.path.exists(session))
check("the new session lists them, in case this Blender ends too", sorted(e["path"] for e in listed()["tabs"]) == ["", A, B])
tabA, tabB, tabU = pt._tabs[1:]
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id)
check("a reopened tab opens at its own path with its unsaved changes", bpy.data.filepath == A and x() == 11.0 and pt._tab_unsaved(tabA))
bpy.ops.project_tabs.switch(tab_id=tabU.tab_id)
check("an Untitled one stays Untitled, with its changes", bpy.data.filepath == "" and x() == 13.0)
bpy.ops.project_tabs.switch(tab_id=tabB.tab_id)
check("still nothing was written to any project file", (sha(A), sha(B), sha(C)) == hashes and x() == 12.0)
notices.clear(); restore_now()
check("starting again reopens nothing twice", len(pt._tabs) == 4 and not notices)
bpy.ops.wm.save_mainfile()
check("saving a reopened tab writes it and takes it off the list",
      sha(B) != hashes[1] and sorted(e["path"] for e in listed()["tabs"]) == ["", A], listed())

# --- 2. a crash: nothing runs at exit, the list on disk is all there is -------------------
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id); touch(21.0)
bpy.ops.project_tabs.switch(tab_id=tabB.tab_id)
check("the list follows each switch", {e["path"]: e["front"] for e in listed()["tabs"]} == {"": False, A: False}, listed())
crashed = pt._draft_directory
new_process(crash=True)
notices.clear(); restore_now()
check("after a crash the unsaved tabs come back too", sorted(t.label for t in pt._tabs[1:]) == ["Untitled", "alpha"], labels())
check("and the message says Blender did not close normally",
      notices and any("did not close normally" in line for line in notices[0].lines), [n.lines for n in notices])
tabA = pt._find(A)
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id)
check("with the changes they had at the last switch", x() == 21.0 and (sha(A), sha(C)) == (hashes[0], hashes[2]))

# --- 3. Don't Save means don't bring it back ---------------------------------------------
asked = []
def fake_show(context, dialog):
    dialog.generation = pt._load_generation; pt._dialogs[dialog.token] = dialog; asked.append(dialog); return True
pt._show_dialog = fake_show
quits = []
def answer(choice):
    assert pt._answer(asked[-1], choice); pt._deliver_answers(); run_timers(pt._continue_review)
tabU = next(t for t in pt._tabs if not t.path and t.draft_dirty)
bpy.ops.project_tabs.quit(); run_timers(pt._continue_review)
check("quit asks about the tab in front first", asked[-1].lines[0] == "alpha.blend" and asked[-1].lines[-1] == "Unsaved tab 1 of 2", asked[-1].lines)
real_quit_now = pt._quit_now
def quit_now(context, declined=()):
    # Everything _quit_now does, except asking Blender to exit.
    pt._save_catalogs(context); pt._keep_recovery_copy(context)
    for t in declined: t.declined = True
    pt._sync_manifest(); pt._reviewed_exit = True; quits.append([t.label for t in declined])
pt._quit_now = quit_now
answer("DISCARD"); answer("DISCARD")
check("Don't Save for both, then Blender quits", quits == [["alpha", "Untitled"]] and pt._review is None, quits)
check("their copies stay in the recovery folder", all(os.path.isfile(t.draft_path) for t in (tabA, tabU)))
check("but the list names neither", listed() is None or not listed()["tabs"], listed())
pt._on_exit(True)
pt._quit_now = real_quit_now
pt._show_dialog = notice_show
new_process()
notices.clear(); restore_now()
check("so nothing comes back after Don't Save", labels() == ["Untitled"] and not notices, labels())

# --- 4. Blender's own prompt asked about the tab in front: its answer stands -------------
bpy.ops.project_tabs.open(filepath=A); touch(31.0)
bpy.ops.project_tabs.open(filepath=B); touch(32.0)
check("front tab unsaved, as Blender sees it", native_dirty[0] and pt._blender_sees_edits())
bpy.context.preferences.view.use_save_prompt = True
pt._on_exit(True)        # Blender asked "Save changes before closing?"; closing anyway means Don't Save
data = listed()
check("the tab Blender asked about is not listed; the one behind it, never asked about, is",
      [e["path"] for e in data["tabs"]] == [A], data)
new_process(); notices.clear(); restore_now()
check("only the tab nobody asked about comes back", [t.label for t in pt._tabs] == ["Untitled", "alpha"], labels())
bpy.ops.project_tabs.close(tab_id=pt._find(A).tab_id, action="DISCARD")

# --- 5. the same project already open at the next start ----------------------------------
bpy.ops.project_tabs.open(filepath=C); touch(41.0)
bpy.ops.project_tabs.open(filepath=A)
pt._on_exit(True)
new_process()
bpy.ops.wm.open_mainfile(filepath=C)    # e.g. Blender started by double-clicking gamma.blend
check("Blender opened gamma from its file", labels() == ["gamma"] and x() == 3.0, labels())
notices.clear(); restore_now()
check("the unsaved version opens in its place, as one tab", labels() == ["gamma*"] and x() == 41.0 and bpy.data.filepath == C, labels())
touch(42.0); bpy.ops.project_tabs.open(filepath=A)      # gamma unsaved again, behind alpha
pt._on_exit(True)
new_process()
bpy.ops.wm.open_mainfile(filepath=C); touch(44.0)   # this time the open project is changed before the tabs return
notices.clear(); restore_now()
check("if the open project has changes of its own, the copy is kept beside it as a Recovery tab",
      labels() == ["gamma*", "Recovery · gamma"] and x() == 44.0 and notices, (labels(), x(), [n.lines for n in notices]))
check("...and the message explains Recovery tabs", any("Recovery tab" in line for line in notices[0].lines))
for t in list(pt._tabs):
    if t.recovery_only: bpy.ops.project_tabs.close(tab_id=t.tab_id)
bpy.ops.wm.save_mainfile(); native_dirty[0] = False
hashes = sha(A), sha(B), sha(C)

# --- 6. the project file changed while Blender was closed --------------------------------
bpy.ops.project_tabs.open(filepath=A); touch(51.0)
bpy.ops.project_tabs.open(filepath=B)
pt._on_exit(True)
new_process()
time.sleep(0.01); shutil.copy(C, A); newer = sha(A)      # a sync tool brings a newer alpha.blend
notices.clear(); restore_now()
tabA = pt._find(A)
check("the tab still comes back", tabA is not None and tabA.draft_dirty, labels())
r = bpy.ops.project_tabs.switch(tab_id=tabA.tab_id)
check("opening it opens the newer file and keeps the unsaved copy beside it, writing nothing",
      r == {"FINISHED"} and sha(A) == newer and any(t.recovery_only for t in pt._tabs)
      and bpy.data.filepath == A and x() == 44.0, (labels(), x()))     # gamma's content, saved at 44 above
for t in list(pt._tabs):
    if t.recovery_only: bpy.ops.project_tabs.close(tab_id=t.tab_id)

# --- 7. another Blender still running, or claiming the same session ----------------------
bpy.ops.project_tabs.open(filepath=B); touch(61.0)
bpy.ops.project_tabs.open(filepath=C)
pt._on_exit(True)
held = pt._draft_directory
other = pt._session_lock      # this "Blender" keeps running: its lock stays held
pt._session_lock = None
pt.unregister(); sys.modules.pop(pt._SESSION_KEY, None)
pt._draft_directory = ""; pt._manifest_written = None; pt._reviewed_exit = False; pt._exiting = False
pt._tabs.clear(); pt._active = None
bpy.ops.wm.read_factory_settings(use_empty=False); pt.register(); patch()
notices.clear(); restore_now()
check("tabs of a Blender that is still running are left alone", labels() == ["Untitled"] and listed(held) is not None, labels())
pt._prune_old_drafts()
check("and its session is never pruned", os.path.isdir(held))
pt._release_lock(other)          # now it ends
restore_now()
check("once it has ended, its tabs come back", [t.label for t in pt._tabs] == ["Untitled", "beta"], labels())
bpy.ops.project_tabs.close(tab_id=pt._find(B).tab_id, action="DISCARD")

# --- 8. pruning: never a session whose tabs wait to be reopened ----------------------------
root = pt._draft_root()
past = time.time() - 40 * 86400
waiting = os.path.join(root, "session-waiting"); os.makedirs(waiting)
draft = os.path.join(waiting, "beta-x_autosave.blend"); shutil.copy(B, draft); os.utime(draft, (past, past))
st = os.stat(draft)
json.dump({"format": 1, "pid": 0, "closed": True, "tabs": [{"path": B, "nickname": "", "draft": os.path.basename(draft),
           "draft_size": st.st_size, "draft_mtime_ns": st.st_mtime_ns, "file_size": None, "file_mtime_ns": None,
           "recovery": False, "front": False}]}, open(os.path.join(waiting, pt._MANIFEST_FILE), "w"))
old = os.path.join(root, "session-old"); os.makedirs(old); shutil.copy(B, os.path.join(old, "x_autosave.blend"))
for folder in (waiting, old):
    for name in os.listdir(folder): os.utime(os.path.join(folder, name), (past, past))
    os.utime(folder, (past, past))
pt._prune_old_drafts()
check("an old session with nothing to reopen is pruned after 30 days", not os.path.exists(old))
check("an old session with tabs to reopen is kept, however old", os.path.isfile(draft))
notices.clear(); restore_now()
tabB = pt._find(B)
check("and they still come back; the file changed meanwhile, so it is handled as such",
      tabB is not None and tabB.file_stamp is None and notices, labels())
bpy.ops.project_tabs.close(tab_id=tabB.tab_id, action="DISCARD")

# --- 9. broken or tampered lists are ignored safely ---------------------------------------
bad = os.path.join(root, "session-bad"); os.makedirs(bad)
open(os.path.join(bad, pt._MANIFEST_FILE), "w").write("{not json")
evil = os.path.join(root, "session-evil"); os.makedirs(evil)
json.dump({"format": 1, "closed": True, "tabs": [
    {"path": B, "draft": "../../" + os.path.basename(A), "draft_size": 1, "draft_mtime_ns": 1},
    {"path": "relative.blend", "draft": "x_autosave.blend", "draft_size": 1, "draft_mtime_ns": 1},
    "not an entry", {"path": B, "draft": "missing_autosave.blend", "draft_size": 5, "draft_mtime_ns": 5}]},
    open(os.path.join(evil, pt._MANIFEST_FILE), "w"))
before = sha(A); n = len(pt._tabs)
notices.clear(); restore_now()
check("a broken or tampered list opens nothing and touches no other file", len(pt._tabs) == n and sha(A) == before and not notices)
changed = os.path.join(root, "session-changed"); os.makedirs(changed)
draft = os.path.join(changed, "beta-y_autosave.blend"); shutil.copy(B, draft)
json.dump({"format": 1, "closed": True, "tabs": [{"path": B, "draft": os.path.basename(draft), "draft_size": 1, "draft_mtime_ns": 1}]},
          open(os.path.join(changed, pt._MANIFEST_FILE), "w"))
notices.clear(); restore_now()
kept = [t for t in pt._tabs if t.recovery_only]
check("a copy changed by something else comes back only as a Recovery tab, never as the project",
      len(kept) == 1 and kept[0].path == B and os.path.isfile(kept[0].draft_path) and notices
      and any("changed outside Project Tabs" in line for line in notices[0].lines), [n.lines for n in notices])
bpy.ops.project_tabs.close(tab_id=kept[0].tab_id)
check("closing that Recovery tab keeps the copy in the recovery folder", os.path.isfile(kept[0].draft_path))

# --- 10. Blender's own unsaved flag, set without an undo step -----------------------------
bpy.ops.wm.read_homefile(use_empty=False)
check("a freshly read file is clean for Blender", not bpy.data.is_dirty)
could = bpy.ops.ed.undo.poll(), bpy.ops.ed.redo.poll()
steps = bpy.context.preferences.edit.undo_steps
check("the flag is set", pt._tag_modified() and bpy.data.is_dirty)
check("without adding an undo step, and the preference is put back", (bpy.ops.ed.undo.poll(), bpy.ops.ed.redo.poll()) == could
      and bpy.context.preferences.edit.undo_steps == steps)
check("Project Tabs knows the flag is its own, so it still notices real changes by other means",
      pt._tagged == pt._load_generation and not pt._blender_modified())

# --- 11. one project, one tab, however its path is spelled --------------------------------
link = os.path.join(d, "link-to-alpha.blend")
hard = os.path.join(d, "hard-alpha.blend")
check("a second name for the same file is the same project",
      _load.try_link(os.link, A, hard) and pt._same_path(A, hard) and not pt._same_path(A, B) and pt._same_path("", ""))
if _load.try_link(os.symlink, A, link):
    check("so is a link to it", pt._same_path(A, link))
else:
    print("note: this system does not allow symbolic links here; skipped the link check")
check("a path that differs only in letter case is the same project where the file system ignores case",
      pt._same_path(A, A.upper()) == os.path.exists(A.upper()))

pt.unregister(); sys.modules.pop(pt._SESSION_KEY, None)
print(f"\n{len(passed)} checks passed")
