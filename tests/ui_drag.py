# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulate pointer drags in a disposable 1440 × 960 Blender window.

Run with --factory-startup --enable-event-simulate --python ui_drag.py
-- /path/to/project_tabs on an isolated display with a temporary profile.
The test creates its own files and exits Blender. Check for DRAG GUI PASSED.
"""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback

import bpy


def send(x, kind="MOUSEMOVE", value="NOTHING"):
    window = bpy.context.window_manager.windows[0]
    window.event_simulate(type=kind, value=value, x=x, y=window.height - 14)


def press(x):
    send(x)
    send(x, "LEFTMOUSE", "PRESS")
    yield 0.15
    assert pt._grabbing, f"press not captured at {x}"


def check(condition, message):
    assert condition, message + " | order " + str([t.label for t in pt._tabs])
    print("ok  ", message, flush=True)


def signature():
    return [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]


def exercise():
    for path in paths[1:]:
        assert bpy.ops.project_tabs.open(filepath=str(path)) == {"FINISHED"}
        yield 0.25
    deadline = time.monotonic() + 30
    while pt._view_jobs:
        assert time.monotonic() < deadline, "view reader timeout"
        yield 0.1
    a, b, c = pt._tabs
    check([tab.label for tab in pt._tabs] == [p.stem for p in paths] and pt._active is c,
          "Three different projects, last tab active")
    sources = signature()
    generation = pt._load_generation
    bpy.context.scene.camera.location.x = 76
    bpy.context.view_layer.update()
    bpy.ops.ed.undo_push(message="Edit before dragging")
    yield 0.5
    check(pt._active_unsaved(), "Active tab has a real unsaved camera edit")

    def state():
        return {
            "project": pt._active.tab_id, "generation": pt._load_generation, "path": bpy.data.filepath,
            "camera": bpy.context.scene.camera.location.x, "dirty": pt._active_unsaved(),
            "drafts": [(t.draft_path, t.draft_stamp, t.draft_dirty) for t in (a, b, c)],
            "dialogs": len(pt._dialogs), "sources": signature(),
        }

    before = state()

    def drag(title, start, held, samples, expected, cancel=None):
        yield from press(start)
        for x in samples:
            send(x)
            yield 0.1
            assert pt._grabbing and pt._drag is not None and pt._drag.tab is held, title
        if cancel == "WINDOW_DEACTIVATE":
            send(x, cancel)
            yield 0.25
            assert not pt._grabbing, "window deactivation must release the drag"
        elif cancel:
            send(x, cancel, "PRESS")
            send(x, cancel, "RELEASE")
        send(x, "LEFTMOUSE", "RELEASE")
        yield 0.5
        check(not pt._grabbing and pt._drag is None and pt._tabs == expected, title)
        after = state()
        changed = {key: (value, after[key]) for key, value in before.items() if value != after[key]}
        assert not changed, changed

    # Factory top bar at default UI scale, away from the active tab's close button.
    left, middle, right = 90, 225, 360
    yield from drag("Active tab crosses two neighbors left", right, c,
                    [320, 260, middle, 157, 131], [c, a, b])
    yield from drag("Inactive tab reverses, then drops right", middle, a,
                    [181, 121, left, 181, 267, 305, 332], [c, b, a])
    yield from drag("Escape restores original order", left, c,
                    [143, middle, right], [c, b, a], "ESC")
    yield from drag("Right click cancels inactive drag", right, a,
                    [299, middle, left], [c, b, a], "RIGHTMOUSE")
    yield from drag("Out and back stays a drag", middle, b,
                    [right, left, middle], [c, b, a])

    yield from drag("Window deactivation releases the drag", middle, b,
                    [right, middle], [c, b, a], "WINDOW_DEACTIVATE")
    check(state() == before and not pt._dialogs and pt._active is c,
          "No change to active project, load count, unsaved edit, drafts or originals")
    yield from press(middle)
    send(middle, "LEFTMOUSE", "RELEASE")
    deadline = time.monotonic() + 15
    while pt._active is not b:
        assert time.monotonic() < deadline, "post-drag click timed out"
        yield 0.1
    yield 0.5
    check(pt._tabs == [c, b, a] and pt._load_generation == generation + 1 and bpy.data.filepath == b.path
          and c.draft_dirty and not pt._grabbing and pt._drag is None and signature() == sources,
          "Click after drags loads the reordered target exactly once and preserves previous edits")
    # A native load can remove a modal operator without a button-release event.
    yield from press(middle)
    send(right)
    yield 0.2
    assert pt._drag is not None and pt._drag.tab is b
    assert not bpy.data.is_dirty
    assert bpy.ops.wm.open_mainfile(filepath=b.path, load_ui=False, use_scripts=False) == {"FINISHED"}
    yield 0.5
    send(right, "LEFTMOUSE", "RELEASE")
    yield 0.5
    check(not pt._grabbing and pt._drag is None and pt._tabs == [c, b, a],
          "Native reload releases pressed tab and restores order")
    print("DRAG GUI PASSED", bpy.app.version_string, flush=True)


def tick():
    try:
        with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
            return next(steps)
    except StopIteration:
        pass
    except Exception:
        traceback.print_exc()
    pt.unregister()
    folder.cleanup()
    bpy.ops.wm.quit_blender("EXEC_DEFAULT")
    return None


assert "--enable-event-simulate" in sys.argv and "--factory-startup" in sys.argv
assert not bpy.app.background and not bpy.data.filepath and os.environ.get("BLENDER_USER_CONFIG")
source = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
assert source.name == "project_tabs"
sys.path.insert(0, str(source.parent))
import project_tabs as pt

assert Path(pt.__file__).resolve().parent == source
folder = tempfile.TemporaryDirectory(prefix="tab-drag-")
paths = [Path(folder.name) / (name + ".blend") for name in ("Atlas", "Beacon", "Cliffs")]
for index, path in enumerate(paths):
    bpy.context.scene.camera.location.x = 10 + index
    assert bpy.ops.wm.save_as_mainfile(filepath=str(path), copy=True) == {"FINISHED"}
assert bpy.ops.wm.open_mainfile(filepath=str(paths[0]), load_ui=False, use_scripts=False) == {"FINISHED"}
bpy.context.preferences.view.show_splash = False
pt.register()
steps = exercise()
bpy.app.timers.register(tick, persistent=True, first_interval=0.7)
