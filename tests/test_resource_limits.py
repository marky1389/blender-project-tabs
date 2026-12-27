# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the cost model, failed undo capture, header scanning and cleanup."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import bpy
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _load
pt = _load.load()
passed = []

def check(label, success):
    assert success, label
    passed.append(label)
    print("ok  ", label)


# Deterministic timing. A 35 ms undo followed by a 25 ms write costs 60 ms,
# even if the last write was fast. No sleeps and no disk data in this part.
def capture(snapshot, budget, write_error=False):
    project = pt.Project("test.blend")
    older = ("unused-test-state", (0,), frozenset())
    project.undo_states = [older]
    clock = [0.0]
    steps = [1 if write_error else 8]
    def step(direction):
        assert direction == -1
        if not steps[0]:
            return False
        steps[0] -= 1
        clock[0] += .035
        return True
    def write(*args, **kwargs):
        clock[0] += .025
        if write_error:
            raise OSError("simulated full disk")
        return ("skipped-file-" + str(steps[0]), (0,), frozenset())
    with patch.multiple(pt, _last_copy_seconds=snapshot, _UNDO_SECONDS=budget,
                        _native_step=step, _native_can=lambda direction: bool(steps[0]),
                        _write_working_copy=write, _history_may_be_trimmed=lambda depth: False,
                        time=SimpleNamespace(monotonic=lambda: clock[0])):
        n = pt._capture_undo_states(project)
    return n, [s[0] for s in project.undo_states]

check("Both the safety copy and the cost of native Undo count towards the target",
      capture(.055, .2) == (2, ["skipped-file-6", "skipped-file-7"]))
check("One recent undo is retained even if the safety copy alone exceeds the target",
      capture(.5, .2) == (1, ["skipped-file-7"]))
check("An explicit longer target still retains all eight available steps",
      capture(.055, 4)[0] == 8)
check("An unavailable last step cannot bridge a gap to an older visit",
      capture(.01, .2, True) == (1, []))
check("Failed capture unsets the walking flag", not pt._walking)

bpy.ops.wm.read_factory_settings(use_empty=False)
images = [bpy.data.images.new(f"Icon{i:03}", 1, 1) for i in range(130)]
check("Bulk header scan sees no image edits initially", not pt._images_have_edits())
for index in (0, 64, 129):
    img = images[index]
    img.pixels[0] = .25
    check("Bulk header scan finds a dirty image at position " + str(index), pt._images_have_edits())
    bpy.data.images.remove(img)
    check("Removed image does not leave stale dirty state", not pt._images_have_edits())
pt.register()
pt._strip_rebuild()
for _ in range(100):
    pt._strip_rebuild()
check("Redrawing does not grow the enum pool", len(pt._strings) <= 3)
pt.unregister()
check("Removing dynamic properties releases all label strings", not pt._strings and not pt._strip_items)
print(f"{len(passed)} checks passed")
