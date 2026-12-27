# SPDX-License-Identifier: GPL-3.0-or-later
"""Frame-independent easing, clipping and overflow tests in background Blender."""
from pathlib import Path
import random
import sys
from types import SimpleNamespace as NS

import bpy
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _load

pt = _load.load()
Motion = pt._tab_motion.Motion
passed = []


def check(name, value):
    assert value, name
    passed.append(name)
    print('ok  ', name)


A, B, C = 17, 22, 43
initial = (A, B, C)
across = (B, C, A)
motion = Motion(initial, A, .14)
motion.follow(initial, .3, 1.0)
check("Held tab moves within a single slot", 0 < motion.slides[A].sample(1.01) < .3)
check("Filter tracks the pointer within 34 ms", motion.slides[A].sample(1.035) == .3)
check("Stationary hold needs no redraw loop", not motion.moving(1.04))
motion.follow(across, 1.8, 1.1)
check("Neighbors slide continuously", 0 < motion.slides[B].sample(1.16) < 1)
check("The neighbor slows toward its destination",
      1 - motion.slides[B].sample(1.17) > .8 and motion.slides[B].sample(1.245) == 0)
mid = [s.sample(1.16) for s in motion.slides.values()]
motion.follow(initial, .25, 1.16)
check("Reversal starts from the visible positions",
      all(abs(s.sample(1.16) - x) < 1e-9 for s, x in zip(motion.slides.values(), mid)))
check("The direction reverses with no overshoot", mid[1] < motion.slides[B].sample(1.19) < 1)
motion.release(initial, 1.2)
check("Releasing between slots animates back to the nearest slot", 0 < motion.slides[A].sample(1.235) < .25)
check("Dropped positions land on exact pixel boundaries",
      motion.released and not motion.moving(1.36) and
      motion.spans(136, 1.36) == [(0,136,A), (136,272,B), (272,408,C)])


def flick(distance):
    m = Motion(initial, A, .14)
    m.follow(across, distance, 0.0)
    m.release(across, .0001)
    return m.slides[A].sample(.016) * 136


check("Flick to the edge settles like a flick one pixel short", abs(flick(2) - flick(271 / 136)) < 1)
for dpi, pixels, expected in [(60,1,110), (75,1,136), (93,1,162), (112,1,195), (150,2,273)]:
    unit = pt._tab_motion.widget_unit(NS(dpi=dpi, pixel_size=pixels))
    check(f"UI width matches desktop measurements at {dpi} dpi", int(unit*pt._TAB_UNITS)==expected)

# Thousands of quick direction changes, including multi-slot jumps, drops,
# narrow remnants and irregular redraws. No frame may reflow the Add button.
rng = random.Random(412)
for size in range(2,7):
    for width in (110, 136, 162, 195, 273):
        order = list(range(size))
        held = rng.choice(order)
        m = Motion(tuple(order), held, .14)
        now = 0.0
        for _ in range(400):
            goal = rng.uniform(0, size - 1)
            order.remove(held)
            order.insert(round(goal), held)
            m.follow(tuple(order), goal, now)
            now += rng.uniform(.0001, .060)
            spans = m.spans(width, now)
            assert len(spans) <= size
            assert all(0 <= x < y <= size*width for x,y,key in spans)
            assert all(left[1] <= right[0] for left,right in zip(spans, spans[1:])), spans
            assert [y-x for x,y,key in spans if key==held] == [width]
        m.release(tuple(order), now)
        assert [k for a,b,k in m.spans(width,now+1)] == order
    check(f"{size} tabs keep their total width and never overlap labels across 2000 samples", True)

bpy.ops.wm.read_factory_settings(use_empty=True)
pt.register()
try:
    props = pt.PROJECT_TABS_preferences.bl_rna.properties["slide_ms"]
    check("Slide time is 140 ms and accepts zero", props.default == 140 and props.hard_min == 0)
    tabs = [pt.Project(f"/example/{n}.blend") for n in range(6)]
    pt._tabs[:] = tabs
    pt._active = tabs[2]
    ctx = NS(region=NS(width=1330), preferences=NS(system=NS(ui_scale=1)))
    check("Three visible tabs around the active project", pt._strip_bounds(ctx) == (1,3))
    pt._drag_begin(tabs[2],bounds=(1,3))
    check("Small wobble at the midpoint is ignored", not pt._drag_move(.51))
    check("Passing the midpoint initiates a swap", pt._drag_move(.55))
    check("Returning to the same boundary does not oscillate", not pt._drag_move(.49))
    pt._drag_end(settle=True)
    check("With hidden tabs the drop slot stays under the pointer",
          pt._strip_bounds(ctx) == (1,3) and pt._tabs[3] is tabs[2])
    pt._active = tabs[-1]
    check("Switching elsewhere can reveal a hidden tab", pt._strip_bounds(ctx) == (3,3))
    pt._drag_begin(tabs[-1], bounds=(3,3))
    pt._motion = pt._HeaderMotion(pt._drag, .14, NS(tag_redraw=lambda: None))
    pt._drag_move(-1.8)
    check("Only one animation timer runs", bpy.app.timers.is_registered(pt._motion_tick))
    pt._drag_end(cancel=True)
    check("Interrupted drag tears down the timer",
          pt._motion is None and not bpy.app.timers.is_registered(pt._motion_tick))
finally:
    pt._tabs.clear()
    pt._active = None
    pt.unregister()

print(f"{len(passed)} checks passed")
