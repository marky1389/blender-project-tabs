# SPDX-License-Identifier: GPL-3.0-or-later
"""Real-window test on a disposable Blender 5.2+ profile.

Use a temporary HOME and BLENDER_USER_CONFIG. Run
blender --factory-startup --python-exit-code 1 --python tests/ui_views.py
and check stdout for "UI VIEWS PASSED". Blender exits after the test.
"""
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _load


def viewport(name):
    return next(a.spaces.active for a in bpy.data.screens[name].areas if a.type == "VIEW_3D")


def pose(tag, zoom, modeling):
    space = viewport("Layout")
    space.use_local_camera = True
    space.camera = bpy.data.objects["Local" + tag]
    space.lock_camera = tag == "A"
    region = space.region_3d
    region.view_perspective = "CAMERA"
    region.view_camera_zoom = zoom
    region.view_camera_offset = (zoom / 100, -zoom / 100)
    region.view_location.x = zoom
    viewport("Modeling").region_3d.view_location.x = modeling


def make_files(folder):
    for tag, x in (("A", 11), ("B", 22)):
        bpy.ops.wm.read_factory_settings(use_empty=False)
        scene = bpy.context.scene
        camera = scene.camera
        camera.name = "Scene" + tag
        camera.location.x = x
        local = camera.copy()
        local.name = "Local" + tag
        scene.collection.objects.link(local)
        pose(tag, x, 4 * x)
        assert bpy.ops.wm.save_as_mainfile(filepath=str(folder / (tag + ".blend"))) == {"FINISHED"}


def verify(tag, zoom, modeling, scene_x):
    space = viewport("Layout")
    region = space.region_3d
    assert space.camera.name == "Local" + tag and space.use_local_camera
    assert space.lock_camera == (tag == "A")
    assert region.view_perspective == "CAMERA" and region.view_camera_zoom == zoom
    assert abs(region.view_camera_offset[0] - zoom / 100) < 1e-5
    assert abs(region.view_camera_offset[1] + zoom / 100) < 1e-5
    assert region.view_location.x == zoom
    assert viewport("Modeling").region_3d.view_location.x == modeling
    assert bpy.context.scene.camera.name == "Scene" + tag
    assert bpy.context.scene.camera.location.x == scene_x
    print(f"ok  : {tag} camera zoom {zoom}, Modeling x {modeling}, camera object x {scene_x}", flush=True)


def switch(tag):
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
        filepath = str(folder / (tag + ".blend"))
        result = bpy.ops.project_tabs.open(filepath=filepath)
        assert result == {"FINISHED"} and bpy.data.filepath == filepath
        assert len(pt._view_jobs) <= 1


def wait_for_reader():
    end = time.monotonic() + 35
    while pt._view_jobs:
        assert time.monotonic() < end, "camera reader timed out"
        yield 0.1
    yield 0.15


def exercise():
    switch("A")
    # A project edit, but no navigation. The draft must not make the
    # temporary framing authoritative while the camera is being read.
    bpy.data.objects["Cube"].location.z = 16
    bpy.context.view_layer.update()
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
        bpy.ops.ed.undo_push(message="Edit before the camera is ready")
    switch("B")
    yield from wait_for_reader()
    verify("B", 22, 88, 22)
    switch("A")
    yield from wait_for_reader()
    assert bpy.data.objects["Cube"].location.z == 16
    verify("A", 11, 44, 11)
    pose("A", 34, 170)
    bpy.context.scene.camera.location.x = 77
    bpy.context.view_layer.update()
    bpy.ops.ed.undo_push(message="Move scene camera")
    yield 0.15
    switch("B")
    yield 0.15
    verify("B", 22, 88, 22)
    pose("B", 55, 275)
    switch("A")
    yield 0.15
    verify("A", 34, 170, 77)
    switch("B")
    yield 0.15
    verify("B", 55, 275, 22)
    assert bpy.ops.project_tabs.close(tab_id=pt._find(str(folder / "A.blend")).tab_id,
                                      action="DISCARD") == {"FINISHED"}
    assert len(pt._tabs) == 1 and not pt._view_jobs
    print("UI VIEWS PASSED", bpy.app.version, flush=True)


def run():
    try:
        with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
            return next(sequence)
    except StopIteration:
        pass
    except Exception:
        traceback.print_exc()
    pt.unregister()
    temporary.cleanup()
    bpy.ops.wm.quit_blender("EXEC_DEFAULT")
    return None


if bpy.app.background:
    make_files(Path(sys.argv[sys.argv.index("--") + 1]))
else:
    assert "--factory-startup" in sys.argv and os.environ.get("BLENDER_USER_CONFIG"), "Use an isolated profile."
    assert not bpy.data.filepath and not bpy.data.is_dirty
    temporary = tempfile.TemporaryDirectory(prefix="project-tabs-ui-")
    folder = Path(temporary.name)
    subprocess.run([bpy.app.binary_path, "--background", "--factory-startup", "--disable-autoexec",
                    "-t", "2", "--python-exit-code", "1", "--python", __file__, "--", str(folder)],
                   check=True, timeout=60)
    pt = _load.load()
    pt.register()
    sequence = exercise()
    bpy.app.timers.register(run, persistent=True, first_interval=0.5)
