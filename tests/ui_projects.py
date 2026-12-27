# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender 5.3+ window test for unsaved files across project boundaries.

Use factory startup, a disposable profile and a virtual display. The test
creates its own temporary project and quits Blender when done.
"""
import bpy
import os
from pathlib import Path
import sys
import tempfile
import traceback

sys.path.insert(0, str(Path(__file__).parent))
import _load

assert not bpy.app.background and "--factory-startup" in sys.argv and os.environ.get("BLENDER_USER_CONFIG")
assert not bpy.data.filepath and not bpy.data.is_dirty and hasattr(bpy.data, "project")
bpy.context.preferences.view.show_splash = False
temporary = tempfile.TemporaryDirectory(prefix="tab-project-ui-")
root = Path(temporary.name)
studio = root / "Studio"
saved = studio / "A.blend"
pt = _load.load()


def check(tab, value, project):
    assert tab is pt._active and bpy.data.filepath == ""
    assert bpy.data.objects["Cube"].location.x == value and len(pt._tabs) == 3
    if project is None:
        assert bpy.data.project is None
    else:
        assert bpy.data.project and Path(bpy.data.project.root_path).samefile(project)
    assert pt._tab_unsaved(tab)


def exercise():
    assert bpy.ops.project.new(name="Studio", directory=str(studio)) == {"FINISHED"}
    assert bpy.ops.wm.save_as_mainfile(filepath=str(saved)) == {"FINISHED"}
    original = saved.read_bytes()
    assert bpy.ops.project.close(skip_save_check=True) == {"FINISHED"}
    yield .3
    pt.register()
    yield .3
    loose = pt._active
    bpy.data.objects["Cube"].location.x = 17
    bpy.ops.ed.undo_push(message="Outside project")
    assert bpy.ops.project_tabs.open(filepath=str(saved)) == {"FINISHED"}
    yield .3
    source = pt._active
    assert bpy.ops.project_tabs.new() == {"FINISHED"}
    yield .3
    inside = pt._active
    bpy.data.objects["Cube"].location.x = -23
    bpy.ops.ed.undo_push(message="Inside project")
    check(inside, -23, studio)
    for _ in range(3):
        for target, value, project in ((loose, 17, None), (inside, -23, studio)):
            assert bpy.ops.project_tabs.switch(tab_id=target.tab_id) == {"FINISHED"}
            yield .3
            check(target, value, project)
            assert source in pt._tabs and original == saved.read_bytes()
    print("UI PROJECTS PASSED", bpy.app.version, flush=True)


def tick():
    try:
        with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
            return next(sequence)
    except StopIteration:
        pass
    except Exception:
        traceback.print_exc()
    if pt._active:
        pt.unregister()
    temporary.cleanup()
    bpy.ops.wm.quit_blender("EXEC_DEFAULT")
    return None


sequence = exercise()
bpy.app.timers.register(tick, first_interval=.4, persistent=True)
