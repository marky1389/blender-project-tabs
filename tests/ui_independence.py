# SPDX-License-Identifier: GPL-3.0-or-later
"""Check data, mode, object/vertex selection and save destinations in actual GUI Blender.

Use a disposable profile and virtual display. Run in factory-startup GUI Blender:
  --python-exit-code 1 --python tests/ui_independence.py -- project_tabs
The source argument may also be the extension ZIP. This script creates synthetic
files only, closes its own Blender and prints INDEPENDENCE PASSED on success.
After the source argument, --long increases switching stress, --coalesced
switches away from a clean file in the same event as its load, and
--immediate-edit pushes an edit inside the callback that loaded a clean file.
"""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import traceback
import zipfile

import bmesh
import bpy

assert "--factory-startup" in sys.argv and os.environ.get("BLENDER_USER_CONFIG")
assert not bpy.app.background and not bpy.data.filepath and not bpy.data.is_dirty
assert bpy.app.version >= (5, 2, 0)

scratch = tempfile.TemporaryDirectory(prefix="project-tabs-independence-")
root = Path(scratch.name)
argument, *flags = sys.argv[sys.argv.index("--") + 1:]
assert set(flags) <= {"--long", "--coalesced", "--immediate-edit"}
print("Flags", flags, flush=True)
source = Path(argument).resolve()
if source.is_file():
    print("ZIP", source.name, hashlib.sha256(source.read_bytes()).hexdigest(), flush=True)
    with zipfile.ZipFile(source) as archive:
        archive.extractall(root / "project_tabs")
    source = root / "project_tabs"
assert source.name == "project_tabs" and (source / "blender_manifest.toml").is_file()
sys.dont_write_bytecode = True
sys.path.insert(0, str(source.parent))
import project_tabs as pt

assert Path(pt.__file__).resolve().parent == source
bpy.context.preferences.view.show_splash = False
ops = bpy.ops.project_tabs
projects = ("East", "West", "Café")
original = [root / team / "Scene" / "Shot.blend" for team in projects]
destination = [root / "Exports" / team / "Scene" / "Shot.blend" for team in projects]
for file in original + destination:
    file.parent.mkdir(parents=True)
tabs = {}
checks = 0
switches = 0
registered = False


def check(ok, title, detail=None):
    global checks
    if not ok:
        raise AssertionError(f"{title} | {detail}")
    checks += 1


def hashes(files):
    return [hashlib.sha256(path.read_bytes()).hexdigest() for path in files]


def select(active, selected):
    for ob in bpy.context.view_layer.objects:
        ob.select_set(ob.name in selected)
    bpy.context.view_layer.objects.active = bpy.data.objects[active]


def edit(index, revision):
    # Native loads clear the previous window context even inside the same tick.
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
        _edit(index, revision)


def _edit(index, revision):
    # Identical data-block names make project contents the only way to tell
    # whether an object, material, scene, or mesh came from another tab.
    token = (index + 1) * 10 + revision
    if bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    scene = bpy.context.scene
    cube = bpy.data.objects["Cube"]
    camera = bpy.data.objects["Alternate" if index == 1 else "Camera"]
    scene.camera = camera
    camera.location.x = token * 1.5
    camera.data.lens = 31 + token
    scene["identity"] = {"group": projects[index], "step": revision}
    cube["number"] = token
    cube.data["marker"] = f"mesh.{token}"
    cube.location.x = token + .5
    cube.data.vertices[0].co.y = token * .125
    cube.data.update()
    scene.frame_set(token + 100)
    notes = bpy.data.texts["Notes"]
    notes.clear()
    notes.write(f"Project {projects[index]}\nRevision {revision}\nValue {token}")
    mat = cube.data.materials[0]
    mat.diffuse_color = (token / 64, .125, .5, 1)
    mat.roughness = token / 64
    if index == 0 and revision > 0:
        select("Cube", {"Cube"})
        check(bpy.ops.object.mode_set(mode="EDIT") == {"FINISHED"}, "enter Edit Mode")
        mesh = bmesh.from_edit_mesh(cube.data)
        mesh.verts.ensure_lookup_table()
        mesh.select_mode = {"VERT"}
        for vert in mesh.verts:
            vert.select_set(False)
        mesh.verts[revision].select_set(True)
        mesh.verts[revision].co.z = token / 4
        mesh.select_flush_mode()
        bmesh.update_edit_mesh(cube.data, loop_triangles=False, destructive=False)
    elif index == 1 and revision > 0:
        select("Alternate", {"Cube", "Alternate"})
    elif index == 2 and revision > 0:
        select("Light", {"Light"})
    else:
        select("Cube", {"Cube"})
    bpy.context.view_layer.update()
    if revision:
        check(bpy.ops.ed.undo_push(message=f"Edit {projects[index]} #{revision}") == {"FINISHED"},
              "native undo push")


def state():
    scene = bpy.context.scene
    cube = bpy.data.objects["Cube"]
    camera = scene.camera
    mat = cube.data.materials[0]
    verts = cube.data.vertices
    chosen = None
    if cube.mode == "EDIT":
        mesh = bmesh.from_edit_mesh(cube.data)
        verts = mesh.verts
        chosen = tuple(i for i, v in enumerate(verts) if v.select)
    return {
        "identity": scene["identity"].to_dict(), "number": cube["number"], "marker": cube.data["marker"],
        "frame": scene.frame_current, "text": bpy.data.texts["Notes"].as_string(),
        "camera": (camera.name, tuple(camera.location), camera.data.lens),
        "material": (mat.name, tuple(mat.diffuse_color), mat.roughness),
        "transform": tuple(cube.location), "vertices": tuple(tuple(v.co) for v in verts),
        "mode": cube.mode, "active": bpy.context.view_layer.objects.active.name,
        "selection": sorted(o.name for o in bpy.context.view_layer.objects if o.select_get()),
        "vertex_selection": chosen,
    }


def verify(index, wanted, stage):
    actual = state()
    different = {k: (v, actual[k]) for k, v in wanted.items() if actual[k] != v}
    check(not different, f"{projects[index]} {stage} data mismatch, expected then observed", different)


def exercise():
    global registered
    scene = bpy.context.scene
    cam = scene.camera.copy()
    cam.name = "Alternate"
    cam.data = scene.camera.data.copy()
    scene.collection.objects.link(cam)
    bpy.data.texts.new("Notes")
    cube = bpy.data.objects["Cube"]
    cube.data.materials.clear()
    cube.data.materials.append(bpy.data.materials.new("Shared finish"))
    baseline = []
    for i, path in enumerate(original):
        edit(i, 0)
        baseline.append(state())
        check(bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True) == {"FINISHED"}, "make fixture")
    initial = hashes(original)
    check(len(set(initial)) == 3, "distinct fixture contents")

    # The initial file load before registration also resets the factory state.
    check(bpy.ops.wm.open_mainfile(filepath=str(original[0]), load_ui=False, use_scripts=False) == {"FINISHED"},
          "initial native load")
    pt.register()
    registered = True
    yield .3
    for i, path in enumerate(original):
        if i:
            check(ops.open(filepath=str(path)) == {"FINISHED"}, "open collision fixture")
            yield .2
        verify(i, baseline[i], "initial")
        tabs[i] = pt._active
    check(len(set(tabs.values())) == len(pt._tabs) == 3, "distinct projects despite matching basenames")
    labels = [label for _, label in pt._tab_labels(pt._tabs, limit=24)]
    check(len(set(labels)) == 3, "distinct visible labels", labels)
    print("Same-name labels", labels, flush=True)
    expected = list(baseline)
    current_paths = list(original)
    dirty = set()

    def check_dirty(transition=None):
        # The foreground native dirty bit may still refer to the previous
        # file until the main loop runs. Always check all background flags.
        check(all(pt._tab_unsaved(tab) == (j in dirty) for j, tab in tabs.items()
                  if j != transition or j in dirty), "independent dirty flags",
              (dirty, transition, [pt._tab_unsaved(t) for t in tabs.values()]))

    def visit(i, via_open=False):
        global switches
        if tabs[i] is not pt._active:
            start = pt._load_generation
            with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
                status = ops.open(filepath=str(current_paths[i])) if via_open else ops.switch(tab_id=tabs[i].tab_id)
            check(status == {"FINISHED"} and pt._load_generation == start + 1, "one switch", status)
            switches += 1
        check(pt._active is tabs[i] and len(pt._tabs) == 3, "target has correct tab identity")
        check(pt._active.path == bpy.data.filepath == str(current_paths[i]), "native and tab paths agree")
        check_dirty(i)
        drafts = [tab.draft_path for tab in pt._tabs if tab.draft_path]
        check(len(drafts) == len(set(drafts)) and all(Path(p).is_file() for p in drafts),
              "no reused or missing drafts", drafts)
        verify(i, expected[i], "after switch")
        check(hashes(original) == initial and not pt._dialogs, "original hashes and dialog state unchanged")

    # A selection change alone should be remembered but should not dirty the file.
    visit(1)
    select("Light", {"Light", "Camera"})
    expected[1] = state()
    yield .2
    visit(0)
    visit(1)
    print("Selection-only round trip passed", flush=True)
    for revision, order in enumerate(((0, 1, 2), (1, 0, 2), (0, 2, 1)), start=1):
        for i in order:
            visit(i, via_open=revision == 2)
            if revision != 2:
                yield .12  # Let Blender finish resetting the native post-load dirty flag.
            check_dirty()
            edit(i, revision)
            dirty.add(i)
            expected[i] = state()
            check(pt._active_unsaved(), "real edit marked unsaved")
            if revision != 2:
                yield .17
        print("Unsaved revision", revision, "passed", flush=True)
    # Consecutive switches exercise both the quick path and delayed callbacks.
    for n in range(60 if "--long" in flags else 6):
        for i in (0, 1, 2) if n % 2 == 0 else (1, 0, 2):
            visit(i, via_open=n % 3 == 1)
        yield .21
    print("Rapid repeated switches passed", switches, flush=True)

    # Reorder the identical names. Save As to three independent output folders.
    check(ops.move(tab_id=tabs[2].tab_id, direction="FIRST") == {"FINISHED"}, "reorder")
    exported = {}
    for i in (1, 2, 0):
        visit(i)
        yield .2
        path = destination[i]
        check(bpy.ops.wm.save_as_mainfile(filepath=str(path), check_existing=False) == {"FINISHED"}, "save as")
        current_paths[i] = path
        dirty.remove(i)
        yield .17
        visit(i)
        check_dirty()
        exported[i] = hashes([path])[0]
        check(all(hashes([destination[k]])[0] == digest for k, digest in exported.items()),
              "saving this project leaves all other destinations intact")
    visit(1)
    if "--immediate-edit" not in flags:
        yield .2
    edit(1, 4)
    dirty.add(1)
    expected[1] = state()
    if "--immediate-edit" in flags:
        yield .25
        check_dirty()
    visit(2)
    if "--coalesced" not in flags:
        yield .2
        check_dirty()
    visit(1)
    yield .25
    check(bpy.ops.wm.save_mainfile() == {"FINISHED"}, "ordinary save after revisiting draft")
    dirty.clear()
    yield .2
    visit(1)
    check_dirty()
    check([i for i, sig in enumerate(hashes(destination)) if sig != exported[i]] == [1],
          "normal save changed only the intended destination")
    print("Save As and revisited-tab Save passed", flush=True)

    # Confirm persistence without the extension or its remembered state.
    pt.unregister()
    registered = False
    for files, wanted in ((original, baseline), (destination, expected)):
        for i, path in enumerate(files):
            check(bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False) == {"FINISHED"},
                  "independent native reload")
            yield .12
            verify(i, wanted[i], "native reopen")
    check(hashes(original) == initial, "all original SHA-256 hashes unchanged")
    print("INDEPENDENCE PASSED", bpy.app.version_string, checks, "checks", switches, "switches", flush=True)


def tick():
    try:
        with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
            return next(steps)
    except StopIteration:
        pass
    except Exception:
        traceback.print_exc()
    if registered:
        pt.unregister()
    scratch.cleanup()
    bpy.ops.wm.quit_blender("EXEC_DEFAULT")
    return None


steps = exercise()
bpy.app.timers.register(tick, persistent=True, first_interval=.7)
