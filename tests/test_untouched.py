"""Headless run for skipping the save on untouched tabs, and for the gap after a load."""
import os, sys, tempfile, time, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy, numpy as np
bpy.ops.wm.read_factory_settings(use_empty=False)
import _load; pt = _load.load()
_load.skip_before((5, 2, 0), "tabs keep unsaved changes from Blender 5.2 on; see test_legacy.py")

d = tempfile.mkdtemp(prefix="pt-untouched-")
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
pt._blender_modified = lambda: native_dirty[0]
_load.unregister_at_exit(pt)

def main_loop_pass():
    # What Blender's main loop does between your actions: evaluate the scene.
    bpy.context.evaluated_depsgraph_get()

def make(name, build):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    build()
    p = os.path.join(d, name + ".blend"); bpy.ops.wm.save_as_mainfile(filepath=p); return p
def plain(): bpy.data.objects["Cube"].location.x = 1.0
def rig():
    arm = bpy.data.armatures.new("Rig"); ob = bpy.data.objects.new("Rig", arm)
    bpy.context.scene.collection.objects.link(ob); bpy.context.view_layer.objects.active = ob
    bpy.ops.object.mode_set(mode="EDIT"); arm.edit_bones.new("Bone").tail = (0, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    bpy.data.texts.new("Notes").write("first line")
def in_edit_mode():
    bpy.context.view_layer.objects.active = bpy.data.objects["Cube"]
    bpy.ops.object.mode_set(mode="EDIT")
A, B, E, M = make("alpha", plain), make("beta", plain), make("rigged", rig), make("editmode", in_edit_mode)
bpy.ops.wm.read_factory_settings(use_empty=False)
pt.register()
for p in (A, B, E, M): bpy.ops.project_tabs.open(filepath=p)
tabA, tabB, tabE, tabM = pt._tabs
go = lambda tab: bpy.ops.project_tabs.switch(tab_id=tab.tab_id)
writes = []
real_write = pt._write_working_copy
pt._write_working_copy = lambda *a, **k: (writes.append(a[0].label), real_write(*a, **k))[1]

# --- 1. nothing changed: nothing is written ----------------------------------------------
go(tabA)
check("arriving settles at once: no waiting period", not pt._touched and pt._settled_signature is not None)
main_loop_pass(); main_loop_pass()
check("the main loop's evaluation after arriving is not taken for a change", pt._untouched_since_load())
pt._remember_tab_view(); pt._content_signature(); [o.location.x for o in bpy.data.objects]
check("looking around (reading data, remembering the view) is not a change", pt._untouched_since_load())
writes.clear(); go(tabB)
check("leaving the untouched tab writes nothing", writes == [] and not tabA.draft_path, writes)
go(tabM)
check("a project saved in Edit Mode arrives in Edit Mode", bpy.context.mode == "EDIT_MESH")
main_loop_pass()
check("entering Edit Mode on arrival is not taken for a change", pt._untouched_since_load())
writes.clear(); go(tabB)
check("so leaving it writes nothing either", writes == [], writes)

# --- 2. every kind of change is caught, however soon after arriving ----------------------
def round_trip(label, tab, change, verify):
    go(tab); writes.clear()
    change()            # made at once: before the old version's 0.35 s timer would have fired
    main_loop_pass()
    caught = not pt._untouched_since_load()
    go(tabB)
    written = writes.count(tab.label) >= 1 and bool(tab.draft_path)
    go(tab)
    kept = verify()
    check(f"{label}: noticed, written, and still there after switching back", caught and written and kept,
          (caught, written, kept, writes))
    bpy.ops.wm.save_mainfile()   # start the next case from a saved state

ob = lambda: bpy.data.objects["Cube"]
round_trip("a property set by a script (location)", tabA,
           lambda: setattr(ob().location, "x", 5.0), lambda: ob().location.x == 5.0)
round_trip("a custom property on an object, ob['key'] = value", tabA,
           lambda: ob().__setitem__("key", 7), lambda: ob().get("key") == 7)
round_trip("a custom property on the scene", tabA,
           lambda: bpy.context.scene.__setitem__("note", "kept"), lambda: bpy.context.scene.get("note") == "kept")
round_trip("a custom property on mesh data", tabA,
           lambda: ob().data.__setitem__("w", 2.5), lambda: ob().data.get("w") == 2.5)
round_trip("a changed custom property value", tabA,
           lambda: ob().__setitem__("key", 8), lambda: ob().get("key") == 8)
round_trip("a custom property on a pose bone", tabE,
           lambda: bpy.data.objects["Rig"].pose.bones["Bone"].__setitem__("ctrl", 0.75),
           lambda: bpy.data.objects["Rig"].pose.bones["Bone"].get("ctrl") == 0.75)
round_trip("text written by a script (text.write)", tabE,
           lambda: bpy.data.texts["Notes"].write(" and more"),
           lambda: bpy.data.texts["Notes"].as_string() == "first line and more")
round_trip("a new datablock with no users yet", tabE,
           lambda: bpy.data.materials.new("Fresh"), lambda: "Fresh" in bpy.data.materials)
round_trip("a removed datablock", tabE,
           lambda: bpy.data.materials.remove(bpy.data.materials["Fresh"]), lambda: "Fresh" not in bpy.data.materials)
round_trip("a frame change", tabA,
           lambda: bpy.context.scene.frame_set(9), lambda: bpy.context.scene.frame_current == 9)
round_trip("vertex positions set in bulk (foreach_set)", tabA,
           lambda: ob().data.vertices.foreach_set("co", np.full(len(ob().data.vertices) * 3, 0.5, dtype=np.float32)),
           lambda: tuple(ob().data.vertices[0].co) == (0.5, 0.5, 0.5))
img_state = {}
def paint():
    img = bpy.data.images.new("Paint", 4, 4); img.pixels[0] = 0.25; img_state["name"] = img.name
round_trip("pixels painted by a script", tabA, paint,
           lambda: abs(bpy.data.images[img_state["name"]].pixels[0] - 0.25) <= 1 / 255)   # an 8-bit image

# --- 3. the one deliberate exception: changes made while a tab is loading -----------------
@bpy.app.handlers.persistent
def migrate(*_):
    # Another add-on that fixes up every file it sees, as files load.
    if bpy.context.scene is not None:
        bpy.context.scene["migrated"] = True
bpy.app.handlers.load_post.append(migrate)
go(tabB); go(tabA)
check("a change made by another add-on as the file loads is part of loading, not a change",
      pt._untouched_since_load() and bpy.context.scene.get("migrated") is True)
writes.clear(); go(tabB); go(tabA)
check("it is made again on every load, so nothing is lost by not writing it",
      writes == [] and bpy.context.scene.get("migrated") is True, writes)
bpy.app.handlers.load_post.remove(migrate)

# --- 4. a saved view applied after arriving is not a change --------------------------------
was = pt._touched
pt._touched = False
class Job:
    path = ""; stamp = None
    def __init__(self): self.baseline = pt._view_state.signature(bpy.context)
    def poll(self, wait=0.0): return [{"scene": None, "layer": bpy.context.view_layer.name, "views": []}]
    def close(self): pass
tabA.views = None
pt._view_jobs[tabA.tab_id] = Job()
pt._poll_view_readers()
check("applying the saved view later does not count as a change", not pt._touched and tabA.views is not None)
ob().location.x = 6.0                                     # a real change made before the view arrives...
tabA.views = None; pt._view_jobs[tabA.tab_id] = Job()
pt._poll_view_readers()
check("...but a real change made before it still counts", pt._touched)
bpy.ops.wm.save_mainfile()

# --- 4b. Project Tabs' own file browser: its window makes Blender evaluate the scene again ---
def browse(*, then):
    """Open the add-on's file browser on the tab in front, let `then` happen, and pick a file."""
    pt._browse_baseline = (pt._load_generation, pt._untouched_since_load())
    then()
    pt._forgive_browser_updates()
go(tabB); go(tabA)
browse(then=lambda: pt._mark_touched())
check("scene updates while the file browser was open are no change", pt._untouched_since_load())
check("and the baseline is used once", pt._browse_baseline is None)
def real_edit():
    pt._mark_touched(); bpy.data.objects["Cube"].location.x += 1; bpy.ops.ed.undo_push(message="edit")
browse(then=real_edit)
check("an edit made meanwhile still counts", not pt._untouched_since_load())
go(tabB); go(tabA)
pt._mark_touched()
browse(then=lambda: None)
check("a tab touched before the browser opened stays touched", not pt._untouched_since_load())
go(tabB); go(tabA)
pt._browse_baseline = (pt._load_generation - 1, True); pt._mark_touched(); pt._forgive_browser_updates()
check("nothing is forgiven across a load", not pt._untouched_since_load())
go(tabB); go(tabA)
def window_closes():
    pt._mark_touched()                                    # the browser's window opens...
    bpy.data.objects["Cube"].update_tag()                 # ...and closing it leaves the scene to evaluate
go(tabB); go(tabA)
browse(then=window_closes)
del writes[:]
go(tabB)                                                  # any bpy.ops call evaluates the scene first
check("what the browser's window leaves to evaluate later is no change either",
      tabA.label not in writes, writes)
go(tabA)
browse(then=lambda: (pt._mark_touched(), bpy.data.objects["Cube"].__setitem__("note", 1)))
check("a script's change the fingerprint sees still counts", not pt._untouched_since_load())
del bpy.data.objects["Cube"]["note"]

# --- 4c. redrawing the tab strip from a timer changes nothing --------------------------
go(tabB); go(tabA)
steps = len(bpy.context.window_manager.undo_stack.steps) if hasattr(bpy.context.window_manager, "undo_stack") else None
dirty = bpy.data.is_dirty
pt._redraw_every_topbar()
bpy.context.view_layer.update()
check("redrawing every tab strip leaves the tab untouched and unmodified",
      pt._untouched_since_load() and bpy.data.is_dirty == dirty)
if steps is not None:
    check("and adds no undo step", len(bpy.context.window_manager.undo_stack.steps) == steps)

# --- 5. what the fingerprint costs on a large scene -------------------------------------
scene = bpy.context.scene
for i in range(3000):
    mesh = bpy.data.meshes.new(f"M{i}"); obj = bpy.data.objects.new(f"O{i}", mesh)
    scene.collection.objects.link(obj)
    if i % 10 == 0:
        obj["tag"] = i
timings = []
for _ in range(5):
    started = time.perf_counter(); pt._content_signature(); timings.append(time.perf_counter() - started)
cost = sorted(timings)[2]
print(f"info: fingerprint of a scene with {len(bpy.data.objects)} objects and {len(bpy.data.meshes)} meshes: {cost * 1000:.1f} ms")
check("the fingerprint costs little next to a save", cost < 0.25, cost)

pt._write_working_copy = real_write
pt.unregister(); sys.modules.pop(pt._SESSION_KEY, None)
print(f"\n{len(passed)} checks passed")
