"""Second headless run: quit review, legacy mode, trust, view reader, UI draw code."""
import os, sys, tempfile, hashlib, time, json, stat, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()
from project_tabs import _view_state as vs

d = tempfile.mkdtemp(prefix="pt-test2-")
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
pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
def touch(x):
    bpy.data.objects["Cube"].location.x = x; native_dirty[0] = True
import atexit; atexit.register(lambda: pt._tabs and pt.unregister())
def make(name, x):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    bpy.data.objects["Cube"].location.x = x
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
A, B, C = make("alpha", 1.0), make("beta", 2.0), make("gamma", 3.0)
bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register()

# --- quitting goes through the unsaved tabs one at a time, each brought forward first
for p in (A, B, C): bpy.ops.project_tabs.open(filepath=p)
tabA, tabB, tabC = pt._tabs
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id); touch(11.0)
bpy.ops.project_tabs.switch(tab_id=tabB.tab_id); touch(12.0)
bpy.ops.project_tabs.switch(tab_id=tabC.tab_id)
check("two background tabs unsaved", labels() == ["alpha*", "beta*", "gamma"], labels())
hB, hC = sha(B), sha(C)
quits = []
pt._quit_now = lambda context, declined=(): quits.append((labels(), [t.label for t in declined])) or {"FINISHED"}
native_quits = []
pt._quit_with_blender_prompt = lambda: (native_quits.append(labels()), {"FINISHED"})[1]
asked = []
real_show = pt._show_dialog
def fake_show(context, dialog):
    # Blender's dialogs need a window; record what would be shown and on which tab.
    dialog.generation = pt._load_generation
    pt._dialogs[dialog.token] = dialog
    asked.append((dialog, pt._active, bpy.data.filepath, bpy.data.objects["Cube"].location.x)); return True
pt._show_dialog = fake_show
def answer(choice):
    assert pt._answer(asked[-1][0], choice)
    pt._deliver_answers(); run_timers(pt._continue_review)
def read_x(p):
    if bpy.data.filepath == p:
        assert not native_dirty[0]; return bpy.data.objects["Cube"].location.x
    # Reading just the object also appends its mesh and materials. Leaving
    # them behind is now correctly identified as an unsaved script edit.
    before = set(bpy.data.user_map())
    try:
        with bpy.data.libraries.load(p) as (src, dst):
            dst.objects = ["Cube"]
        return dst.objects[0].location.x
    finally:
        bpy.data.batch_remove(set(bpy.data.user_map()) - before)
bpy.ops.project_tabs.quit(); run_timers(pt._continue_review)
q, front, shown, x = asked[-1]
check("quit: the first unsaved tab comes forward, unsaved changes and all, and is asked about",
      front is tabA and shown == A and x == 11.0 and q.title == "Save changes before quitting?"
      and q.lines == ("alpha.blend", "Unsaved tab 1 of 2") and q.save_text == "Save" and not quits, q.lines)
check("nothing else happens while the question is open", pt._review_busy() and len(asked) == 1)
answer("SAVE")
q, front, shown, x = asked[-1]
check("Save writes that tab, then the next unsaved tab comes forward and is asked about",
      read_x(A) == 11.0 and front is tabB and shown == B and x == 12.0 and q.lines == ("beta.blend", "Unsaved tab 2 of 2")
      and not quits, q.lines)
answer("DISCARD")
check("Don't Save on the last one quits, writing nothing more", quits == [(["alpha", "beta*", "gamma"], ["beta"])]
      and sha(B) == hB and sha(C) == hC and pt._review is None, quits)
quits.clear(); asked.clear()
bpy.ops.project_tabs.quit(); run_timers(pt._continue_review)
check("the tab in front is asked about first, without loading anything", asked[-1][1] is tabB and len(asked) == 1
      and asked[-1][0].lines == ("beta.blend",))
answer("CANCEL")
check("Cancel stops right there and changes nothing", pt._review is None and not quits and pt._active is tabB
      and labels() == ["alpha", "beta*", "gamma"] and not pt._review_busy())
bpy.ops.project_tabs.quit(); run_timers(pt._continue_review)
pt.PROJECT_TABS_OT_dialog.cancel(types.SimpleNamespace(token=asked[-1][0].token), None); pt._deliver_answers()
check("closing the question any other way (Esc, a click outside it) is Cancel too", pt._review is None and not quits)
bpy.ops.project_tabs.quit(); run_timers(pt._continue_review)
stale = asked[-1][0]; pt._load_generation += 1
pt._answer(stale, "SAVE"); pt._deliver_answers(); pt._load_generation -= 1
check("an answer to a question about a project that is no longer loaded is taken as Cancel",
      pt._review is None and sha(B) == hB and not quits)
check("cancel does nothing", bpy.ops.project_tabs.quit(action="CANCEL") == {"CANCELLED"} and not quits)
bpy.ops.project_tabs.switch(tab_id=tabC.tab_id)
bpy.ops.project_tabs.quit(action="SAVE")
run_timers(pt._continue_review)
check("Save All (for scripts) saves every unsaved tab without asking, then quits",
      len(quits) == 1 and quits[0][0] == ["alpha", "beta", "gamma"] and sha(C) == hC, quits)
check("saved values landed in the right files", (read_x(A), read_x(B), read_x(C)) == (11.0, 12.0, 3.0))
check("no working copies of saved tabs remain dirty", not any(t.draft_dirty for t in pt._tabs))
quits.clear(); asked.clear()
bpy.ops.project_tabs.quit()
check("nothing unsaved: no Project Tabs question, Blender's own quit check runs", not quits and len(native_quits) == 1 and not asked)
quits.clear(); touch(5.0)
bpy.ops.project_tabs.quit(action="DISCARD")
check("quit without saving goes straight out", len(quits) == 1 and quits[0][1] == ["beta"], quits)

# --- real _keep_recovery_copy keeps the active tab's unsaved state for later
active = pt._active
pt._keep_recovery_copy(bpy.context)
check("recovery copy kept on quit without saving", active.draft_dirty and os.path.isfile(active.draft_path))
pt._cleanup_drafts()
check("cleanup leaves that recovery copy", os.path.isfile(active.draft_path))

# --- failure during review pauses, closes nothing
asked = []
pt._popup_message = lambda context, title, message: asked.append((title, message))
bpy.ops.project_tabs.switch(tab_id=tabA.tab_id); touch(21.0)
bpy.ops.project_tabs.switch(tab_id=tabB.tab_id)
open(A + "@", "w").close()                       # Blender's temp save path is occupied
bpy.ops.project_tabs.close(tab_id=tabA.tab_id, action="SAVE")
run_timers(pt._continue_review)
check("failed save pauses and keeps the tab", tabA in pt._tabs and pt._review is None and asked[-1][0] == "Saving Paused", asked[-1])
os.remove(A + "@")
bpy.ops.project_tabs.close(tab_id=tabA.tab_id, action="SAVE"); run_timers(pt._continue_review)
check("retry saves and closes", tabA not in pt._tabs and read_x(A) == 21.0)

# --- script trust follows the preference and its excluded folders
prefs = bpy.context.preferences
prefs.filepaths.use_scripts_auto_execute = False
check("auto run off: untrusted", pt._trusted(B) is False)
prefs.filepaths.use_scripts_auto_execute = True
check("auto run on: trusted", pt._trusted(B) is True)
entry = prefs.autoexec_paths.new(); entry.path = d
check("excluded folder: untrusted", pt._trusted(B) is False)
prefs.autoexec_paths.remove(entry); prefs.filepaths.use_scripts_auto_execute = False

# --- saved-view reader runs beside the load and never blocks for long
stub = os.path.join(d, "fake-blender")
open(stub, "w").write('#!/bin/sh\nsleep 0.4\nfor a; do last="$a"; done\necho \'[{"window": 1, "scene": null, "layer": "x", "views": []}]\' > "$last"\n')
os.chmod(stub, 0o755)
# Full Blender makes bpy.app.binary_path read-only. Substitute only the
# view reader's reference so the real application remains untouched.
vs.bpy = types.SimpleNamespace(app=types.SimpleNamespace(binary_path=stub))
t0 = time.monotonic(); job = vs.SavedViewReader(B)
check("reader returns immediately", time.monotonic() - t0 < 0.2 and job.poll() is None)
check("reader result arrives without the window pointer", job.poll(wait=3.0) == [{"scene": None, "layer": "x", "views": []}])
job = vs.SavedViewReader(B); job.close()
check("closing a running reader is safe", job.poll() == [])
open(stub, "w").write("#!/bin/sh\nexit 37\n")
job = vs.SavedViewReader(B)
check("failed reader yields no view", job.poll(wait=3.0) == [])
vs.bpy.app.binary_path = ""
check("no Blender binary: no reader, no wait", vs.SavedViewReader(B).poll() == [])
vs.bpy = bpy
check("view signature and fallback restore run", isinstance(vs.signature(bpy.context), tuple) and vs.restore(bpy.context, []) is None)

# --- interface code paths, drawn into a recording layout
calls = []
class Rec:
    def __init__(self, kind="layout"): object.__setattr__(self, "kind", kind); object.__setattr__(self, "props", {})
    def __setattr__(self, k, v): self.props[k] = v
    def _sub(self, kind, *a, **k):
        r = Rec(kind); calls.append((kind, a, k, r)); return r
    def row(self, **k): return self._sub("row", **k)
    def column(self, **k): return self._sub("column", **k)
    def operator(self, *a, **k): return self._sub("operator", *a, **k)
    def menu(self, *a, **k): return self._sub("menu", *a, **k)
    def label(self, **k): return self._sub("label", **k)
    def separator(self, **k): return self._sub("separator", **k)
    def prop_enum(self, *a, **k): return self._sub("prop_enum", *a, **k)
    def prop(self, *a, **k): return self._sub("prop", *a, **k)
    def split(self, **k): return self._sub("split", **k)
    def template_popup_confirm(self, *a, **k):
        r = Rec("props") if a and a[0] else None
        calls.append(("template_popup_confirm", a, k, r)); return r
    def context_string_set(self, name, value): calls.append(("context", (name, value), {}, None))
rna = bpy.types.UILayout.bl_rna.functions
def validate():
    for kind, a, k, r in calls:
        if kind == "prop_enum":
            assert a[0] is bpy.context.window_manager and a[1] in ("project_tabs_strip_a", "project_tabs_strip_b"), a
            assert a[2] in [i[0] for i in pt._strip_enum_items(None, None)], a
        if kind in ("operator", "menu", "label", "row", "column", "separator", "prop_enum", "split", "template_popup_confirm"):
            params = {p.identifier for p in rna[kind].parameters}
            assert set(k) <= params, (kind, set(k) - params)
        if kind == "template_popup_confirm" and a and a[0]:
            op = getattr(getattr(bpy.ops, a[0].split(".")[0]), a[0].split(".")[1])
            props = {p.identifier for p in op.get_rna_type().properties}
            assert set(r.props) <= props, (a[0], set(r.props) - props)
        if kind == "operator":
            op = getattr(getattr(bpy.ops, a[0].split(".")[0]), a[0].split(".")[1])
            props = {p.identifier for p in op.get_rna_type().properties}
            assert set(r.props) <= props, (a[0], set(r.props) - props)
            if "icon" in k: assert k["icon"] in icons, k["icon"]
        if kind == "menu": assert hasattr(bpy.types, a[0]), a[0]
icons = {i.identifier for i in rna["operator"].parameters["icon"].enum_items}
for p in (A, C): bpy.ops.project_tabs.open(filepath=p)
ctx = types.SimpleNamespace(window_manager=bpy.context.window_manager, region=types.SimpleNamespace(alignment="NONE", width=900),
                            preferences=types.SimpleNamespace(system=types.SimpleNamespace(ui_scale=1.0)))
pt._draw_topbar(types.SimpleNamespace(layout=Rec()), ctx); validate()
shown = [c for c in calls if c[0] == "prop_enum"]
closes = [c for c in calls if c[0] == "operator" and c[1][0] == "project_tabs.close"]
menus = [c for c in calls if c[0] == "menu"]
check("top bar: 2 tabs fit of %d, one close button on the active tab, menu shows total" % len(pt._tabs),
      len(shown) == 2 and len(closes) == 1 and closes[0][3].props["tab_id"] == pt._active.tab_id and menus[0][2]["text"] == str(len(pt._tabs)), (len(shown), len(closes), menus))
contexts = [c[1][1] for c in calls if c[0] == "context"]
check("each tab carries its id for the right-click menu, and the strip clears it after itself",
      contexts[:-1] == [c[1][2] for c in shown] and contexts[-1] == "", contexts)
calls.clear(); pt.PROJECT_TABS_MT_tabs.draw(types.SimpleNamespace(layout=Rec()), ctx); validate()
check("menu lists every tab", sum(c[0] == "operator" and c[1][0] == "project_tabs.switch" for c in calls) == len(pt._tabs))
calls.clear()
button = types.SimpleNamespace(bl_rna=types.SimpleNamespace(identifier="PROJECT_TABS_OT_switch"), filepath=pt._active.path, tab_id=pt._active.tab_id)
pt._draw_tab_context_menu(types.SimpleNamespace(layout=Rec()), types.SimpleNamespace(button_operator=button)); validate()
texts = [c[2].get("text") or c[1][0] for c in calls if c[0] == "operator"]
check("right-click menu (menu entry)", texts == ["Close Tab", "project_tabs.close_others", "Rename Tab…", "Move Left", "Move Right"], texts)
calls.clear(); other = next(t_ for t_ in pt._tabs if t_ is not pt._active)
pt._draw_tab_context_menu(types.SimpleNamespace(layout=Rec()), types.SimpleNamespace(button_operator=None, project_tabs_tab=other.tab_id)); validate()
check("right-click menu (tab in the strip) targets that tab", [c[3].props.get("tab_id") for c in calls if c[0] == "operator"] == [other.tab_id] * 5)
calls.clear(); pt._draw_tab_context_menu(types.SimpleNamespace(layout=Rec()), types.SimpleNamespace(button_operator=None))
check("right-click elsewhere adds nothing", not calls)
calls.clear()
question = pt._Dialog("Save changes before quitting?", ("alpha.blend", "Unsaved tab 1 of 2"), question=True)
for platform in ("win32", "linux", "darwin"):
    calls.clear(); real_platform = sys.platform; sys.platform = platform
    try:
        pt._draw_dialog(Rec(), question); validate()
    finally:
        sys.platform = real_platform
    buttons = [(c[2].get("text"), c[2].get("cancel_text"), c[3].props.get("choice") if c[3] else None)
               for c in calls if c[0] == "template_popup_confirm"]
    expected = ([("Save", "", "SAVE"), ("Don't Save", "", "DISCARD"), ("Cancel", "", "CANCEL")] if platform == "win32"
                else [("Don't Save", "", "DISCARD"), ("Cancel", "", "CANCEL"), ("Save", "", "SAVE")])
    check(f"the question is laid out like Blender's own close prompt ({platform}): Save, Don't Save, Cancel",
          buttons == expected and [c[2]["text"] for c in calls if c[0] == "label"] == ["alpha.blend", "Unsaved tab 1 of 2"]
          and all(c[3].props.get("token") == question.token for c in calls if c[0] == "template_popup_confirm" and c[3]), buttons)
defaults = [not c[2].get("cancel_default", False) for c in calls if c[0] == "template_popup_confirm"]
check("Save is the default button, so Enter saves", defaults == [False, False, True], defaults)
calls.clear(); pt._draw_dialog(Rec(), pt._Dialog("Saving Paused", ("Something went wrong.",))); validate()
check("a message has a single OK button", [(c[2].get("text"), c[2].get("cancel_text")) for c in calls if c[0] == "template_popup_confirm"] == [("", "OK")])
calls.clear(); pt.PROJECT_TABS_preferences.draw(types.SimpleNamespace(layout=Rec()), None); validate()
check("preferences panel draws, with timing and two undo settings", any(c[0] == "operator" for c in calls) and [c[1][1] for c in calls if c[0] == "prop"] == ["slide_ms", "undo_steps", "undo_seconds"])

# --- pressing and dragging tabs
wm = bpy.context.window_manager
for p in (A, B, C): bpy.ops.project_tabs.open(filepath=p)
order = lambda: [t_.label for t_ in pt._tabs]
base = order(); n = len(base)
check("strip shows the active tab as selected", wm.project_tabs_strip_a == pt._active.tab_id == wm.project_tabs_strip_b)
first = pt._tabs[0]
pt._strip_window = (0, n)
pt._drag_begin(first)
check("drag: tab follows the pointer one place at a time", pt._drag_move(0.4) is False and pt._drag_move(0.6) is True and order()[1] == base[0] and pt._drag_move(1.2) is False)
check("drag: dragged tab is shown selected, active project unchanged", wm.project_tabs_strip_a == first.tab_id and pt._active.path == C)
check("drag: stops at the ends", pt._drag_move(99) and order()[-1] == base[0] and pt._drag_move(-99) and order() == base)
pt._drag_move(2.0); pt._drag_end(cancel=True)
check("drag: Esc puts the tab back", order() == base and pt._drag is None)
pt._strip_window = (1, 2); pt._drag_begin(pt._tabs[1]); pt._drag_move(-5)
check("drag: stays among the tabs on screen", order().index(base[1]) == 1); pt._drag_end()
check("order restored for next checks", order() == base)

deferred = []
pt._defer_switch = lambda window, tab: deferred.append(tab)
class Win:
    def cursor_modal_set(self, c): deferred.append(c)
    def cursor_modal_restore(self): deferred.append("restore")
ev = lambda type, value="NOTHING", x=0: types.SimpleNamespace(type=type, value=value, mouse_x=x)
def press(tab, events):
    me = types.SimpleNamespace(tab_id=tab.tab_id, _window=None, _area=None, _moved=False, _start_x=100, _step=130.0, _threshold=10.0)
    me._end = lambda context, tab, **k: pt.PROJECT_TABS_OT_grab._end(me, context, tab, **k)
    me._follow = lambda context, event: pt.PROJECT_TABS_OT_grab._follow(me, context, event)
    pt._grabbing = True; pt._strip_window = (0, n)
    out = None
    for e in events:
        out = pt.PROJECT_TABS_OT_grab.modal(me, types.SimpleNamespace(window=Win()), e)
    return out
target = pt._tabs[0]
r = press(target, [ev("MOUSEMOVE", x=103), ev("LEFTMOUSE", "RELEASE", 103)])
check("click: release without travel switches to that tab", r == {"FINISHED"} and deferred == [target] and order() == base and not pt._grabbing)
deferred.clear()
r = press(target, [ev("LEFTMOUSE", "RELEASE", 230)])
check("a flick with no intermediate motion events reorders without loading",
      r == {"FINISHED"} and deferred == ["HAND_CLOSED", "restore"] and order()[1] == base[0])
deferred.clear()
r = press(target, [ev("LEFTMOUSE", "RELEASE", -30)])
check("a release-only flick back to the left restores the order",
      r == {"FINISHED"} and deferred == ["HAND_CLOSED", "restore"] and order() == base)
deferred.clear()
r = press(target, [ev("MOUSEMOVE", x=140), ev("MOUSEMOVE", x=95), ev("LEFTMOUSE", "RELEASE", 95)])
check("click with a wobbly pen still switches", r == {"FINISHED"} and deferred == ["HAND_CLOSED", "restore", target] and order() == base, deferred)
deferred.clear()
r = press(target, [ev("MOUSEMOVE", x=120), ev("MOUSEMOVE", x=240), ev("MOUSEMOVE", x=370), ev("LEFTMOUSE", "RELEASE", 370)])
check("hold and drag: tab moves two places and nothing is loaded", r == {"FINISHED"} and deferred == ["HAND_CLOSED", "restore"] and order() == [base[1], base[2], base[0]] + base[3:], order())
deferred.clear()
r = press(target, [ev("MOUSEMOVE", x=-200), ev("ESC", "PRESS")])
check("hold and drag, then Esc: back where it was", r == {"CANCELLED"} and order() == [base[1], base[2], base[0]] + base[3:] and deferred == ["HAND_CLOSED", "restore"])
deferred.clear()
r = press(target, [ev("MOUSEMOVE", x=-200), ev("MOUSEMOVE", x=100), ev("LEFTMOUSE", "RELEASE", 100)])
check("dragged away and back: no switch", r == {"FINISHED"} and deferred == ["HAND_CLOSED", "restore"])
deferred.clear()
r = press(target, [ev("WINDOW_DEACTIVATE")])
check("lost window ends the press quietly", r == {"FINISHED"} and not deferred)
flip = pt._strip_flip; press(target, [ev("LEFTMOUSE", "RELEASE", 100)])
check("strip redraws from the other property after every press", pt._strip_flip != flip)
try: press(target, [types.SimpleNamespace(type="MOUSEMOVE", value="NOTHING")])   # event without a position
except AttributeError: pass
check("an error while following the pointer never leaves a tab held", not pt._grabbing and pt._drag is None)
deferred.clear()

# the property path: a press sets the value, the update follows the pointer or falls back to a click
wm.project_tabs_strip_a = target.tab_id
check("press falls back to a click when the pointer cannot be followed", deferred == [target] and not pt._grabbing and pt._pressed_tab == "", deferred)
job = pt._switch_job(bpy.context.window, target.tab_id); r = job()
check("deferred switch loads the tab from the main loop", r is None and pt._active is target and bpy.data.filepath == target.path)
gone = os.path.join(d, "gone.blend"); shutil = __import__("shutil"); shutil.copy(A, gone)
bpy.ops.project_tabs.open(filepath=gone); ghost = pt._active
bpy.ops.project_tabs.switch(tab_id=target.tab_id); pt._clear_draft(ghost); os.remove(gone)
asked.clear(); pt._switch_job(bpy.context.window, ghost.tab_id)()
check("deferred switch reports failures instead of hiding them", asked and asked[-1][0] == "Project Tabs" and "not found" in asked[-1][1] and pt._active is target, asked[-1:])
bpy.ops.project_tabs.close(tab_id=ghost.tab_id)

# --- closing Blender's window: nothing is asked from outside Blender, nothing is saved,
# every unsaved tab is kept for manual use without an automatic restart
tA, tB = [pt._find(p) for p in (A, B)]
bpy.ops.project_tabs.switch(tab_id=tA.tab_id); touch(31.0)
bpy.ops.project_tabs.switch(tab_id=tB.tab_id); touch(32.0)
bpy.ops.project_tabs.new(); touch(33.0); tU = pt._active
bpy.ops.project_tabs.open(filepath=C)
check("three tabs unsaved behind the active one", sorted(labels()) == sorted(["alpha*", "beta*", "Untitled*", "gamma"]), labels())
check("there is no message box from the operating system any more",
      not hasattr(pt, "_ask_at_exit") and not hasattr(pt, "_offer_save_at_exit") and "MessageBox" not in open(pt.__file__).read())
hashes = (sha(A), sha(B), sha(C))
pt._reviewed_exit = False
pt._on_exit(True)
listed = json.load(open(os.path.join(pt._draft_directory, pt._MANIFEST_FILE)))
check("closing the window writes no project file and keeps every unsaved tab's copy",
      (sha(A), sha(B), sha(C)) == hashes and all(os.path.isfile(t_.draft_path) for t_ in (tA, tB, tU)))
check("...and marks them as manual copies from an orderly close",
      sorted(e["path"] for e in listed["tabs"]) == sorted(["", A, B]) and listed["closed"] is True, listed)
pt._exiting = False
for t_ in list(pt._tabs):
    if t_.draft_dirty: bpy.ops.project_tabs.close(tab_id=t_.tab_id, action="DISCARD")
check("tabs closed without saving leave the list", not os.path.exists(os.path.join(pt._draft_directory, pt._MANIFEST_FILE)))

# --- drop hook and shortcuts register and unregister cleanly
from bpy.types import Operator
drop = Operator.bl_rna_get_subclass_py("WM_OT_drop_blend_file")
before = (drop.invoke, drop.draw)
pt._register_file_drop()
check("drop hook installed", drop.invoke is not before[0] and drop.draw is not before[1])
fake = types.SimpleNamespace(filepath=B, report=lambda *a: None)
bpy.ops.project_tabs.open(filepath=B); bpy.ops.project_tabs.open(filepath=C)   # B open in a tab behind C
n = len(pt._tabs)
r = drop.invoke(fake, types.SimpleNamespace(area=types.SimpleNamespace(type="TOPBAR"), window=bpy.context.window, window_manager=bpy.context.window_manager), None)
check("dropping a project on the top bar opens it in a tab at once", r == {"FINISHED"} and bpy.data.filepath == B and pt._active.path == B and len(pt._tabs) == n, (r, bpy.data.filepath))
pt._unregister_file_drop()
check("drop hook removed", (drop.invoke, drop.draw) == before)
if bpy.context.window_manager.keyconfigs.addon is not None:
    pt._register_keys()
    ids = sorted({item.idname for _, item in pt._file_keymap_items})
    check("shortcuts registered", "project_tabs.cycle" in ids and "project_tabs.move" in ids and "project_tabs.quit" in ids, ids)
    pt._unregister_keys()
    check("shortcuts removed", not pt._file_keymap_items and not pt._file_menu_hooks)
else:
    print("skip: no add-on keyconfig in this build")

# --- Blender before 5.2: clean projects still switch and close through the same commands
pt.unregister(); bpy.ops.wm.read_factory_settings(use_empty=False)
sys.modules.pop(pt._SESSION_KEY, None)
pt._can_suspend = lambda: False
pt.register()
bpy.ops.project_tabs.open(filepath=A)
check("legacy open (homefile replaced)", bpy.data.filepath == A, labels())
bpy.ops.project_tabs.open(filepath=B)
check("legacy second tab", labels() == ["alpha", "beta"] and bpy.data.filepath == B, labels())
bpy.ops.project_tabs.cycle(direction="NEXT")
check("legacy cycle", bpy.data.filepath == A)
bpy.ops.project_tabs.close()
check("legacy close", labels() == ["beta"] and bpy.data.filepath == B)
pt.unregister()
print(f"\n{len(passed)} checks passed")
