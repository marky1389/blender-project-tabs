# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise view geometry with real Blender RNA and control delayed readers deterministically.

Run in a separate process with blender --background --factory-startup --python-exit-code 1
--python tests/test_views.py. The end-to-end UI test is in ui_views.py.
"""
import json
import math
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _load

pt = _load.load()
vs = pt._view_state
bpy.ops.wm.read_factory_settings(use_empty=False)
context = bpy.context
passed = []


def check(label, condition):
    assert condition, label
    passed.append(label)
    print("ok  :", label)


def spaces(name):
    return [area.spaces.active for area in vs._areas(bpy.data.screens[name])]


def close(a, b):
    return all(math.isclose(x, y, abs_tol=1e-5) for x, y in zip(a, b, strict=True))


camera = context.scene.camera
local = camera.copy()
local.name = "Local"
context.scene.collection.objects.link(local)
local.location.x = 24
context.view_layer.update()
transforms = camera.matrix_world.copy(), local.matrix_world.copy()
space = spaces("Layout")[0]
model = spaces("Modeling")[0]
animation = spaces("Animation")
region = space.region_3d
space.use_local_camera = True
space.camera = local
space.lock_camera = True
space.lens = 71
space.clip_start = 0.5
space.clip_end = 2121
region.view_perspective = "CAMERA"
region.view_camera_zoom = 41
region.view_camera_offset = (0.35, -0.12)
region.view_location = (17.0, 2.0, 1.0)
region.view_distance = 42
rotation = tuple(region.view_rotation)
model.region_3d.view_perspective = "ORTHO"
model.region_3d.view_location.x = 55
animation[0].region_3d.view_distance = 123
animation[1].region_3d.view_distance = 456
state = vs.capture(context)
saved = json.loads(json.dumps(state, allow_nan=False))
for window in saved:
    window.pop("window")
space.use_local_camera = False
space.lock_camera = False
space.lens = 23
space.clip_start = 0.01
space.clip_end = 808
region.view_perspective = "PERSP"
region.view_location = (22, 12, 3)
region.view_rotation = (1, 0, 0, 0)
region.view_distance = 9
region.view_camera_offset = (0, 0)
region.view_camera_zoom = 0
model.region_3d.view_location.x = 99
model.region_3d.view_perspective = "PERSP"
animation[0].region_3d.view_distance = 101
animation[1].region_3d.view_distance = 202
second = vs.capture(context)
vs.restore(context, saved)
check("saved project restores camera, lock and projection",
      space.use_local_camera and space.camera == local and space.lock_camera and region.view_perspective == "CAMERA")
check("offset and zoom restored", close(region.view_camera_offset, (0.35, -0.12)) and region.view_camera_zoom == 41)
check("view geometry restored", close(region.view_location, (17, 2, 1)) and close(region.view_rotation, rotation)
      and region.view_distance == 42 and space.lens == 71 and space.clip_start == 0.5 and space.clip_end == 2121)
check("inactive workspace restored", model.region_3d.view_location.x == 55 and model.region_3d.view_perspective == "ORTHO")
check("two distinct views preserved", [s.region_3d.view_distance for s in animation] == [123, 456])
vs.restore(context, second)
check("project without a local camera follows its own scene",
      not space.use_local_camera and space.camera == camera and not space.lock_camera
      and region.view_perspective == "PERSP" and region.view_camera_zoom == 0)
check("other workspace and split views remain distinct",
      model.region_3d.view_location.x == 99 and [s.region_3d.view_distance for s in animation] == [101, 202])
vs.restore(context, state)
context.view_layer.update()
check("no change to scene camera or camera-object transforms",
      context.scene.camera == camera and (camera.matrix_world, local.matrix_world) == transforms)
for obj, name, value in ((region, "view_camera_zoom", 9), (region, "view_camera_offset", (0.11, -0.24)),
                         (space, "camera", camera), (space, "lens", 80), (space, "lock_camera", False)):
    baseline = vs.signature(context)
    setattr(obj, name, value)
    check(name + " alone prevents a stale delayed view", vs.signature(context) != baseline)
    vs.restore(context, state)


class Reader:
    def __init__(self, path):
        self.path = path
        self.baseline = None
        self.closed = False
        self.result = None

    def poll(self, wait=0.0):
        assert not wait, "the main thread waited for a view reader"
        return self.result

    def close(self):
        self.closed = True


a = pt.Project(os.path.abspath(__file__))
b = pt.Project(os.path.abspath(_load.__file__))
pt._tabs[:] = [a, b]
pt._active = a
# Only override Blender's background flag for the add-on's UI code paths.
fake_api = SimpleNamespace(app=SimpleNamespace(background=False, timers=bpy.app.timers), context=context, data=bpy.data)
with patch.object(pt, "bpy", fake_api), patch.object(vs, "SavedViewReader", Reader):
    pt._restore_tab_view(a)
    first = pt._view_jobs[a.tab_id]
    pt._remember_tab_view()
    check("switching before the reader finishes does not remember the placeholder",
          a.views is None and not first.closed)
    with patch.object(pt, "_load", return_value={"CANCELLED"}):
        pt._load_tab(b)
    check("failed switch preserves the first project's in-flight view",
          not first.closed and len(pt._view_jobs) == 1)
    pt._active = b
    pt._restore_tab_view(b)
    check("one view reader at a time on rapid opens",
          first.closed and list(pt._view_jobs) == [b.tab_id])
    late = pt._view_jobs[b.tab_id]
    region.view_camera_zoom = 16
    late.result = saved
    pt._poll_view_readers()
    check("a late reader cannot overwrite navigation", region.view_camera_zoom == 16 and not pt._view_jobs)
    pt._active = a
    pt._restore_tab_view(a)
    pt._view_jobs[a.tab_id].result = saved
    pt._poll_view_readers()
    check("first saved camera is still restored on return",
          space.camera == local and region.view_perspective == "CAMERA" and region.view_camera_zoom == 41)
    b.views = None
    with patch.object(pt, "_load", side_effect=RuntimeError("simulated read failure")):
        try:
            pt._load_tab(b)
        except RuntimeError as error:
            assert str(error) == "simulated read failure"
    check("failed new file load removes the reader", not pt._view_jobs)
    if bpy.app.timers.is_registered(pt._poll_view_readers):
        bpy.app.timers.unregister(pt._poll_view_readers)

a.path = ""
b.views = second
pt._stash_session()
pt._tabs.clear()
pt._active = None
check("disabling and enabling the add-on keeps both sets of views",
      pt._adopt_session() and pt._tabs[0].views == a.views and pt._tabs[1].views == second)
bpy.data.objects.remove(local, do_unlink=True)
vs.restore(context, state)
check("missing local camera falls back to the scene camera",
      space.camera == camera and not space.use_local_camera and context.scene.camera == camera)
context.scene.camera = None
vs.restore(context, state)
check("without any camera the viewport exits camera mode", region.view_perspective == "PERSP")
print(f"\n{len(passed)} checks passed")
