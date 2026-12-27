# SPDX-License-Identifier: GPL-3.0-or-later
"""Tab motion in slot units. Only the final layout is rounded to screen pixels."""

from dataclasses import dataclass


def widget_unit(system):
    # Blender rounds 18 scaled pixels and then adds two UI line widths.
    # Using 20 * ui_scale drifts by several pixels per tab on HiDPI screens.
    return max(1, (system.dpi + 2) // 4 + 2 * int(system.pixel_size))


@dataclass
class _Slide:
    start: float
    goal: float
    since: float = 0.0
    duration: float = 0.0

    def sample(self, now):
        if self.duration <= 0 or now >= self.since + self.duration:
            return self.goal
        left = 1.0 - max(0.0, now - self.since) / self.duration
        return self.goal + (self.start - self.goal) * left ** 3

    def aim(self, goal, now, duration, *, settle=False):
        if goal == self.goal and not settle:
            return
        # A quick reversal should start exactly where the button is now.
        self.start = self.sample(now)
        self.goal = goal
        self.since = now
        self.duration = duration if self.start != goal else 0.0


class Motion:
    def __init__(self, order, held, seconds):
        self.held = held
        self.seconds = seconds
        self.slides = {key: _Slide(i, i) for i, key in enumerate(order)}
        self.order = order
        self.released = False

    def follow(self, order, pointer, now):
        # The order changes at the midpoint, independently of animation speed.
        # Filter the pointer very lightly so dragging doesn't feel rubbery.
        self._reorder(order, now)
        self.slides[self.held].aim(pointer, now, min(0.034, self.seconds * .24))

    def _reorder(self, order, now):
        if self.order != order:
            self.order = order
            for i, key in enumerate(order):
                if key != self.held:
                    self.slides[key].aim(i, now, self.seconds)

    def release(self, order, now):
        self.released = True
        self._reorder(order, now)
        # Even if a fast flick landed exactly on a slot, use the drop curve
        # for any remaining distance, not the faster pointer filter.
        self.slides[self.held].aim(order.index(self.held), now, self.seconds, settle=True)

    def moving(self, now):
        return any(s.duration and now < s.since + s.duration for s in self.slides.values())

    def spans(self, width, now):
        """Visible button intervals. Clip neighbors under the full-width held tab.

        Blender draws button text in a separate pass. Overlapping whole buttons
        would let a neighbor's label show through the one being dragged.
        """
        front = round(self.slides[self.held].sample(now) * width)
        spans = [(front, front + width, self.held)]
        for key, slide in self.slides.items():
            if key == self.held:
                continue
            left = round(slide.sample(now) * width)
            right = left + width
            if left < front:
                right = min(right, front)
            else:
                left = max(left, front + width)
            if right > left:
                spans.append((left, right, key))
        return sorted(spans)
