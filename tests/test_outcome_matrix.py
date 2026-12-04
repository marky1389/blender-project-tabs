"""Headless run: long random sequences of tab operations, each checked against a model.

Tabs: a file in a Blender project, one in another project, one in a project with
its own color configuration (Blender 5.3+), one outside every project, and
Untitled tabs. Operations: edit, switch, save, Auto Pack on/off, new tab, close
a saved tab, open it again. After every step, for the tab in front: the right
file and content, the right Blender project, the right Auto Pack setting; for
every saved file: unchanged on disk unless saved; and nothing left behind in
the session folder. Seeds make every run repeatable: PT_SEEDS="1 2 3" PT_STEPS=80.
"""
import hashlib, os, random, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()
_load.skip_before((5, 2, 0), "tabs keep unsaved changes from Blender 5.2 on; see test_legacy.py")

PROJECTS = hasattr(bpy.data, "project")
SEEDS = [int(s) for s in os.environ.get("PT_SEEDS", "1 2 3 4 5 6").split()]
STEPS = int(os.environ.get("PT_STEPS", "80"))
d = tempfile.mkdtemp(prefix="pt-matrix-")
os.environ["BLENDER_USER_CONFIG"] = os.path.join(d, "config")
checks = [0]
def check(name, cond, extra=""):
    if not cond:
        print("FAIL:", name, extra); sys.exit(1)
    checks[0] += 1
def sha(p): return hashlib.sha256(open(p, "rb").read()).hexdigest()
def norm(p): return os.path.normcase(os.path.realpath(p)) if p else None
native_dirty = [False]
@bpy.app.handlers.persistent
def _like_the_application(*_):
    native_dirty[0] = False
    bpy.ops.ed.undo_push(message="Original")
@bpy.app.handlers.persistent
def _saved(*_): native_dirty[0] = False
bpy.app.handlers.load_post.append(_like_the_application); bpy.app.handlers.save_post.append(_saved)
pt._project_has_edits = lambda: pt._recovered or pt._history_changed or native_dirty[0]
import atexit; atexit.register(lambda: pt._tabs and pt.unregister())

# --- files ---------------------------------------------------------------------------
def close_project():
    if PROJECTS and bpy.data.project is not None:
        bpy.ops.project.close(skip_save_check=True)
def make(path, x, project=None, ocio=None):
    close_project(); bpy.ops.wm.read_factory_settings(use_empty=False)
    if project and PROJECTS:
        bpy.ops.project.new(name=os.path.basename(project), directory=project)
        if ocio:
            bpy.data.project.ocio_config = ocio; bpy.ops.project.config_save()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    bpy.data.objects["Cube"].location.x = x
    bpy.ops.wm.save_as_mainfile(filepath=path, compress=False)
    return path
FILM, SPOT, GRADED = (os.path.join(d, n) for n in ("Film", "Spot", "Graded"))
FILES = {
    "film": make(os.path.join(FILM, "shots", "sh010", "shot.blend"), 1.0, FILM),
    "spot": make(os.path.join(SPOT, "spot.blend"), 2.0, SPOT),
    "graded": make(os.path.join(GRADED, "grade.blend"), 3.0, GRADED, "ACES_2_0_STUDIO"),
    "loose": make(os.path.join(d, "loose", "loose.blend"), 4.0),
}
ROOT = {"film": FILM, "spot": SPOT, "graded": GRADED, "loose": None} if PROJECTS else dict.fromkeys(FILES)
close_project(); bpy.ops.wm.read_factory_settings(use_empty=False)

def project_root():
    return norm(bpy.data.project.root_path) if PROJECTS and bpy.data.project is not None else None
def leftovers():
    folder = pt._draft_directory
    if not folder or not os.path.isdir(folder):
        return []
    return [n for n in os.listdir(folder) if n.startswith(("project-", "write-"))]

# --- model -----------------------------------------------------------------------------
class Model:
    def __init__(self, rng):
        self.rng = rng
        self.x, self.unsaved, self.autopack, self.project = {}, {}, {}, {}
        self.disk = {k: sha(p) for k, p in FILES.items()}
        # What each file holds now: earlier seeds save into them too.
        self.disk_x, self.disk_autopack = {}, {}
        for k, p in FILES.items():
            bpy.ops.wm.open_mainfile(filepath=p, load_ui=False)
            self.disk_x[k], self.disk_autopack[k] = bpy.data.objects["Cube"].location.x, bpy.data.use_autopack
        close_project(); bpy.ops.wm.read_factory_settings(use_empty=False)
        self.ids, self.closed, self.untitled = {}, [], 0
        self.color_noticed = set()
        self.has_draft = {}

    def key_of(self, tab):
        return next(k for k, t in self.ids.items() if t is tab)

def left(m, key, *, for_new_tab=False):
    """Leaving the tab in front. Returns False when it gives way instead.

    Opening a file or making a new tab replaces an Untitled tab that was never
    touched or left, as most editors do. A saved file left without unsaved
    changes reopens from that file, so the file's own Auto Pack setting returns,
    as when Blender opens it. Everything else comes back from its working copy,
    as it was left: tabs with unsaved changes, and Untitled tabs, which keep a
    working copy from the first time they are left."""
    if key not in FILES:
        if for_new_tab and not m.unsaved[key] and not m.has_draft.get(key):
            del m.ids[key]
            return False
        m.has_draft[key] = True
    elif not m.unsaved[key]:
        m.autopack[key] = m.disk_autopack[key]
    return True


def describe(step, m, op):
    return f"step {step} {op} active={m.key_of(pt._active)}"

def verify(m, step, op, notices):
    check("the same tabs as the model", sorted(id(t) for t in pt._tabs) == sorted(id(t) for t in m.ids.values()),
          (step, op, [t.label for t in pt._tabs], list(m.ids)))
    key = m.key_of(pt._active)
    where = describe(step, m, op)
    path = FILES.get(key, "")
    check("front file", bpy.data.filepath == path, (where, bpy.data.filepath))
    check("front content", abs(bpy.data.objects["Cube"].location.x - m.x[key]) < 1e-4,
          (where, bpy.data.objects["Cube"].location.x, m.x[key]))
    check("Auto Pack", bpy.data.use_autopack == m.autopack[key], (where, bpy.data.use_autopack, m.autopack[key]))
    if key in FILES:
        check("Blender project", project_root() == norm(ROOT[key]), (where, project_root(), ROOT[key]))
    else:
        check("Untitled keeps the project Blender had", project_root() == m.project[key], (where, project_root(), m.project[key]))
    check("unsaved marker", pt._tab_unsaved(pt._active) == m.unsaved[key], (where, pt._tab_unsaved(pt._active), m.unsaved[key]))
    for k, p in FILES.items():
        check("files on disk change only when saved", sha(p) == m.disk[k], (where, k))
    check("nothing left behind", leftovers() == [], (where, leftovers()))
    colour = [n for n in notices if "color configuration" in n]
    other = [n for n in notices if "color configuration" not in n]
    check("no unexpected warning", other == [], (where, other))
    if colour:
        check("color note only for the ACES project's tab", key == "graded", (where, colour))
        check("and only once", "graded" not in m.color_noticed, where)
        m.color_noticed.add("graded")

def run(seed):
    rng = random.Random(seed)
    if pt._tabs:
        pt.unregister()
    # Turning the add-on off and on keeps its tabs on purpose; each seed starts a
    # session of its own instead.
    sys.modules.pop(pt._SESSION_KEY, None)
    os.environ["BLENDER_USER_CONFIG"] = os.path.join(d, f"config-{seed}")
    pt._color_notices.clear()
    m = Model(rng)
    pt.register()
    m.ids["untitled0"] = pt._active
    m.x["untitled0"], m.unsaved["untitled0"], m.autopack["untitled0"] = 0.0, False, False
    m.project["untitled0"] = project_root()
    for key, path in FILES.items():
        left(m, m.key_of(pt._active), for_new_tab=True)
        check("open", bpy.ops.project_tabs.open(filepath=path) == {"FINISHED"})
        m.ids[key] = pt._active
        m.x[key], m.unsaved[key], m.autopack[key] = m.disk_x[key], False, m.disk_autopack[key]
    verify(m, 0, "setup", [])
    ops = ["edit", "edit", "switch", "switch", "switch", "save", "autopack", "new", "close", "reopen"]
    for step in range(1, STEPS + 1):
        op = rng.choice(ops)
        key = m.key_of(pt._active)
        where = f"seed {seed} step {step} {op} from {key}"
        pt._report_sink = []
        if op == "edit":
            value = round(rng.uniform(-50, 50), 3)
            bpy.data.objects["Cube"].location.x = value
            bpy.ops.ed.undo_push(message=f"x={value}"); native_dirty[0] = True
            m.x[key], m.unsaved[key] = value, True
        elif op == "switch":
            target = rng.choice([k for k in m.ids if k != key] or [key])
            if target == key:
                continue
            before = project_root()
            expect_colour = PROJECTS and target == "graded" and m.unsaved[target] and target not in m.color_noticed
            check("switch", bpy.ops.project_tabs.switch(tab_id=m.ids[target].tab_id) == {"FINISHED"}, where)
            left(m, key)
            if target not in FILES:
                m.project[target] = before
            if expect_colour:
                check("the ACES project's tab, restored, says how to get its colors",
                      any("color configuration" in n for n in (pt._report_sink or [])), (where, pt._report_sink))
        elif op == "save":
            if key not in FILES:
                continue
            check("save", bpy.ops.wm.save_mainfile() == {"FINISHED"}, where)
            m.disk[key], m.disk_x[key], m.unsaved[key] = sha(FILES[key]), m.x[key], False
            m.disk_autopack[key] = m.autopack[key]
        elif op == "autopack":
            # File > External Data > Automatically Pack Resources: Blender's own
            # operator, which records an undo step, so the tab has unsaved changes.
            value = not bpy.data.use_autopack
            check("Auto Pack toggled", bpy.ops.file.autopack_toggle() == {"FINISHED"} and bpy.data.use_autopack == value, where)
            native_dirty[0] = True
            m.autopack[key], m.unsaved[key] = value, True
        elif op == "new":
            if m.untitled >= 2:
                continue
            m.untitled += 1
            new = f"untitled{m.untitled}"
            before = project_root()
            left(m, key, for_new_tab=True)
            check("new tab", bpy.ops.project_tabs.new() == {"FINISHED"}, where)
            m.ids[new] = pt._active
            m.x[new], m.unsaved[new], m.autopack[new], m.project[new] = 0.0, False, False, before
        elif op == "close":
            # Close a saved background tab without unsaved changes.
            closable = [k for k in m.ids if k in FILES and k != key and not m.unsaved[k]]
            if not closable:
                continue
            gone = rng.choice(closable)
            check("close", bpy.ops.project_tabs.close(tab_id=m.ids[gone].tab_id) == {"FINISHED"}, where)
            del m.ids[gone]; m.closed.append(gone)
        elif op == "reopen":
            if not m.closed:
                continue
            back = m.closed.pop(rng.randrange(len(m.closed)))
            left(m, key, for_new_tab=True)
            check("reopen", bpy.ops.project_tabs.open(filepath=FILES[back]) == {"FINISHED"}, where)
            m.ids[back] = pt._active
            m.color_noticed.discard(back)          # a new tab
            m.x[back], m.unsaved[back], m.autopack[back] = m.disk_x[back], False, m.disk_autopack[back]
        notices = list(pt._report_sink or [])
        pt._report_sink = None
        verify(m, step, op, notices)
    print(f"ok  : seed {seed}: {STEPS} random steps, every outcome as modelled")
    pt.unregister(); sys.modules.pop(pt._SESSION_KEY, None)

for seed in SEEDS:
    run(seed)
print(f"\nALL {checks[0]} MATRIX CHECKS PASSED ({len(SEEDS)} seeds x {STEPS} steps, Blender {bpy.app.version_string})")
