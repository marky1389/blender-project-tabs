"""Only abandoned sessions with outstanding drafts reopen. Orderly exits leave manual copies."""
import os, sys, tempfile, hashlib, json, time, types, shutil
from unittest.mock import patch as mock_patch
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()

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
check("a clean window close never reopens background tabs or shows a dialog", labels() == ["Untitled"] and not notices)
pt._prune_old_drafts()
check("normal window close preserves unreviewed copies for manual use",
      all(os.path.isfile(os.path.join(session, e["draft"])) for e in data["tabs"]) and listed(session) == data)

# Disable, update and re-enable in the same process. A subsequent crash must
# restore this session, even when a normal session contains the same projects.
for p in (A, B, C): bpy.ops.project_tabs.open(filepath=p)
tabA, tabB, tabC = pt._tabs
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id); touch(11.0)
bpy.ops.project_tabs.switch(tab_id=tabB.tab_id); touch(12.0)
bpy.ops.project_tabs.new(); touch(13.0)
bpy.ops.project_tabs.switch(tab_id=tabC.tab_id)
session = pt._draft_directory
pt.unregister()
check("disabling the add-on seals the list", listed(session)["closed"] is True)
pt.register(); patch()
check("re-enabling keeps live tabs and rearms recovery immediately",
      labels() == ["alpha*", "beta*", "gamma", "Untitled*"] and listed(session)["closed"] is False)
new_process(crash=True)
notices.clear(); restore_now()
check("the interrupted session's unsaved tabs are open again", labels() == ["Untitled", "alpha*", "beta*", "Untitled*"], labels())
check("one message says so, inside Blender", len(notices) == 1 and notices[0].title == "Unsaved Tabs Reopened"
      and not notices[0].question and any("did not close normally" in line for line in notices[0].lines), [n.lines for n in notices])
check("their copies moved into the new session, and the emptied old session folder is gone",
      all(os.path.dirname(t.draft_path) == pt._draft_directory for t in pt._tabs[1:]) and not os.path.exists(session))
check("the new session lists them, in case this Blender ends too", sorted(e["path"] for e in listed()["tabs"]) == ["", A, B])
tabA, tabB, tabU = pt._tabs[1:]
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id)
check("a reopened tab opens at its own path with its unsaved changes", bpy.data.filepath == A and x() == 11.0 and pt._tab_unsaved(tabA))
with mock_patch.object(pt, "_fsync", wraps=pt._fsync) as flushed:
    bpy.ops.project_tabs.switch(tab_id=tabU.tab_id)
    check("switching between unchanged drafts does not flush a new list", flushed.call_count == 0, flushed.call_count)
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
check("the list follows unsaved drafts independently of focus",
      sorted(e["path"] for e in listed()["tabs"]) == ["", A] and not any("front" in e for e in listed()["tabs"]), listed())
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
check("neither tab reopens after a normal exit", labels() == ["Untitled"] and not notices, labels())

# --- 5. the same project already open at the next start ----------------------------------
bpy.ops.project_tabs.open(filepath=C); touch(41.0)
bpy.ops.project_tabs.open(filepath=A)
new_process(crash=True)
bpy.ops.wm.open_mainfile(filepath=C)    # e.g. Blender started by double-clicking gamma.blend
check("Blender opened gamma from its file", labels() == ["gamma"] and x() == 3.0, labels())
notices.clear(); restore_now()
check("the unsaved version opens in its place, as one tab", labels() == ["gamma*"] and x() == 41.0 and bpy.data.filepath == C, labels())
touch(42.0); bpy.ops.project_tabs.open(filepath=A)      # gamma unsaved again, behind alpha
new_process(crash=True)
bpy.ops.wm.open_mainfile(filepath=C); touch(44.0)   # this time the open project is changed before the tabs return
notices.clear(); restore_now()
check("if the open project has changes of its own, the copy is kept beside it as a Conflict tab",
      labels() == ["gamma*", "Conflict · gamma"] and x() == 44.0 and notices, (labels(), x(), [n.lines for n in notices]))
check("...and the message explains Conflict tabs", any("Conflict tab" in line for line in notices[0].lines))
for t in list(pt._tabs):
    if t.recovery_only: bpy.ops.project_tabs.close(tab_id=t.tab_id)
bpy.ops.wm.save_mainfile(); native_dirty[0] = False
hashes = sha(A), sha(B), sha(C)

# --- 6. the project file changed while Blender was closed --------------------------------
bpy.ops.project_tabs.open(filepath=A); touch(51.0)
bpy.ops.project_tabs.open(filepath=B)
new_process(crash=True)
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
held = pt._draft_directory
live_list = listed(held)
other = pt._session_lock      # this "Blender" keeps running: its lock stays held
pt._session_lock = None
pt.unregister(); sys.modules.pop(pt._SESSION_KEY, None)
with open(os.path.join(held, pt._MANIFEST_FILE), "w") as stream: json.dump(live_list, stream)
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
json.dump({"format": 1, "pid": 0, "closed": False, "tabs": [{"path": B, "nickname": "", "draft": os.path.basename(draft),
           "draft_size": st.st_size, "draft_mtime_ns": st.st_mtime_ns, "file_size": None, "file_mtime_ns": None,
           "recovery": False, "front": False}]}, open(os.path.join(waiting, pt._MANIFEST_FILE), "w"))
old = os.path.join(root, "session-old"); os.makedirs(old); shutil.copy(B, os.path.join(old, "x_autosave.blend"))
closed = os.path.join(root, "session-closed"); shutil.copytree(waiting, closed)
with open(os.path.join(closed, pt._MANIFEST_FILE), "w") as stream: json.dump(dict(listed(waiting), closed=True), stream)
for folder in (waiting, old, closed):
    for name in os.listdir(folder): os.utime(os.path.join(folder, name), (past, past))
    os.utime(folder, (past, past))
pt._prune_old_drafts()
check("an old session with nothing to reopen is pruned after 30 days", not os.path.exists(old))
check("normal-exit manual backups expire after the same retention interval", not os.path.exists(closed))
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
json.dump({"format": 1, "closed": False, "tabs": [
    {"path": B, "draft": "../../" + os.path.basename(A), "draft_size": 1, "draft_mtime_ns": 1},
    {"path": "relative.blend", "draft": "x_autosave.blend", "draft_size": 1, "draft_mtime_ns": 1},
    "not an entry", {"path": B, "draft": "missing_autosave.blend", "draft_size": 5, "draft_mtime_ns": 5}]},
    open(os.path.join(evil, pt._MANIFEST_FILE), "w"))
before = sha(A); n = len(pt._tabs)
notices.clear(); restore_now()
check("a broken or tampered list opens nothing and touches no other file", len(pt._tabs) == n and sha(A) == before and not notices)
changed = os.path.join(root, "session-changed"); os.makedirs(changed)
draft = os.path.join(changed, "beta-y_autosave.blend"); shutil.copy(B, draft)
json.dump({"format": 1, "closed": False, "tabs": [{"path": B, "draft": os.path.basename(draft), "draft_size": 1, "draft_mtime_ns": 1}]},
          open(os.path.join(changed, pt._MANIFEST_FILE), "w"))
# An older list could name the same draft twice. Ambiguous shutdown fields
# are not evidence of a crash, even if a valid working copy exists.
data = listed(changed)
for number, flag in enumerate((None, 0, "false")):
    uncertain = os.path.join(root, f"session-uncertain-{number}")
    shutil.copytree(changed, uncertain)
    unknown = dict(data, closed=flag)
    if flag is None: del unknown["closed"]
    with open(os.path.join(uncertain, pt._MANIFEST_FILE), "w") as stream: json.dump(unknown, stream)
data["tabs"] *= 2
with open(os.path.join(changed, pt._MANIFEST_FILE), "w") as stream: json.dump(data, stream)
notices.clear()
real_unlink = os.unlink
def keep_source(path, *args, **kwargs):
    if path == draft:
        raise PermissionError("another process has that draft open")
    return real_unlink(path, *args, **kwargs)
with mock_patch.object(pt.os, "unlink", side_effect=keep_source):
    restore_now()
kept = [t for t in pt._tabs if t.recovery_only]
check("a copy changed by something else comes back only as a Conflict tab, never as the project",
      len(kept) == 1 and kept[0].path == B and os.path.isfile(kept[0].draft_path) and notices
      and any("changed outside Project Tabs" in line for line in notices[0].lines), [n.lines for n in notices])
check("a duplicate record restores once and an undeletable old copy becomes manual only",
      os.path.exists(draft) and listed(changed) is None)
check("missing or ambiguous shutdown flags never trigger automatic restoration",
      all(listed(os.path.join(root, f"session-uncertain-{number}")) is not None for number in range(3)))
def deny_list_removal(path, *args, **kwargs):
    if os.path.basename(path) == pt._MANIFEST_FILE:
        raise PermissionError("cannot retire the list")
    return real_unlink(path, *args, **kwargs)
with mock_patch.object(pt.os, "unlink", side_effect=deny_list_removal):
    try:
        pt._close_tab(kept[0])
    except RuntimeError as error:
        check("a failed close leaves the tab, its draft and its entry available for retry",
              "Could not close" in str(error) and kept[0] in pt._tabs and not kept[0].declined
              and os.path.isfile(kept[0].draft_path) and len(listed()["tabs"]) == 1)
    else:
        raise AssertionError("closed a tab while its recovery list could not be updated")
bpy.ops.project_tabs.close(tab_id=kept[0].tab_id)
check("closing that Conflict tab keeps the copy in the recovery folder", os.path.isfile(kept[0].draft_path))
new_process(crash=True); notices.clear(); restore_now()
check("a crash after a confirmed close cannot resurrect old or new copies", labels() == ["Untitled"] and not notices)

# A background job finishes normally with exit_pre(False). Even an injected
# disk-full error writing closed=true must not turn it into a crash.
bpy.ops.project_tabs.open(filepath=A); touch(79.0)
bpy.ops.project_tabs.open(filepath=B)
session = pt._draft_directory
manual = pt._find(A).draft_path
def cancelled(mode):
    assert mode == "EXEC_DEFAULT" and listed(session) is None
    return {"CANCELLED"}
fake_bpy = types.SimpleNamespace(app=bpy.app, data=bpy.data, ops=types.SimpleNamespace(wm=types.SimpleNamespace(quit_blender=cancelled)))
with mock_patch.object(pt, "bpy", fake_bpy), mock_patch.object(pt, "_save_catalogs"), mock_patch.object(pt, "_keep_recovery_copy"):
    result = pt._quit_now(bpy.context, [pt._find(A)])
check("if native quit is cancelled, recovery is rearmed for the still-open tabs",
      result == {"CANCELLED"} and not pt._find(A).declined and listed(session)["tabs"][0]["path"] == A)
with mock_patch.object(pt.os, "replace", side_effect=OSError("no space left to publish the list")):
    pt._on_exit(False)
    check("failed clean-exit publication retires the old list without dropping working copies",
          listed(session) is None and os.path.isfile(manual)
          and any(name.startswith("closed-") for name in os.listdir(session)))
    new_process()
notices.clear(); restore_now()
check("a completed background job never produces a crash notice", labels() == ["Untitled"] and not notices)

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
link = os.path.join(d, "link-to-alpha.blend"); os.symlink(A, link)
hard = os.path.join(d, "hard-alpha.blend"); os.link(A, hard)
check("a link or a second name for the same file is the same project",
      pt._same_path(A, link) and pt._same_path(A, hard) and not pt._same_path(A, B) and pt._same_path("", ""))

pt.unregister(); sys.modules.pop(pt._SESSION_KEY, None)
print(f"\n{len(passed)} checks passed")
