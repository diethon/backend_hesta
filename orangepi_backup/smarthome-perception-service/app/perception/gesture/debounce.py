"""Debounce & Temporal Smoothing: one gesture = one event."""

from __future__ import annotations

import collections
import time

DYNAMIC_GESTURES = {
    "SWIPE_LEFT",
    "SWIPE_RIGHT",
    "WAVE",
    "DOUBLE_WAVE",
    "MOVE_UP",
    "MOVE_DOWN",
    "PUSH_FORWARD",
    "PULL_BACK",
    "CIRCLE_CW",
    "CIRCLE_CCW",
    "DRAW_LINE_UP_DOWN",
    "DRAW_LINE_LEFT_RIGHT",
    "HANDS_APART",
    "HANDS_TOGETHER",
}


class GestureDebouncer:
    """Static gestures fire after `stable_frames` frames; dynamic gestures fire at once.

    - A static gesture survives up to `tolerance_frames` frames of another reading (one bad frame used to
      restart the count, so a flickering open palm rarely reached the threshold); no hand resets it.
    - Static and dynamic gestures have separate cooldowns: swipes can follow each other every
      `dynamic_cooldown_seconds` (cycling through lights), while after a swipe the static gestures stay
      blocked for `cooldown_seconds` so the open palm that ends a swipe does not also fire.
    """

    def __init__(
        self,
        stable_frames: int = 8,
        cooldown_seconds: float = 2.0,
        dynamic_cooldown_seconds: float | None = None,
        tolerance_frames: int = 2,
    ):
        self._stable_frames = stable_frames
        self._cooldown = cooldown_seconds
        self._dynamic_cooldown = cooldown_seconds if dynamic_cooldown_seconds is None else dynamic_cooldown_seconds
        self._tolerance = tolerance_frames
        self._candidate: str | None = None
        self._count = 0
        self._misses = 0
        self._cooldown_until = 0.0
        self._dynamic_until = 0.0

    @property
    def cooling_down(self) -> bool:
        return time.monotonic() < self._cooldown_until

    @property
    def cooldown_remaining(self) -> float:
        return max(0.0, self._cooldown_until - time.monotonic())

    @property
    def progress(self) -> float:
        """0..1 stability progress of current candidate."""
        if self._candidate is None or self.cooling_down:
            return 0.0
        return min(1.0, self._count / self._stable_frames)

    def reset(self) -> None:
        self._candidate = None
        self._count = 0
        self._misses = 0

    def trigger_dynamic(self, gesture_name: str) -> str | None:
        now = time.monotonic()
        if now < self._dynamic_until:
            return None
        self._dynamic_until = now + self._dynamic_cooldown
        self._cooldown_until = max(self._cooldown_until, now + self._cooldown)
        self.reset()
        return gesture_name

    def update(self, gesture_name: str | None) -> str | None:
        now = time.monotonic()
        if gesture_name is None or gesture_name in ("None", "UNKNOWN"):
            self.reset()
            return None

        if gesture_name in DYNAMIC_GESTURES:
            return self.trigger_dynamic(gesture_name)

        if now < self._cooldown_until:
            self.reset()
            return None

        if gesture_name == self._candidate:
            self._count += 1
            self._misses = 0
        elif self._candidate is not None and self._misses < self._tolerance:
            self._misses += 1  # brief misread: keep the candidate, do not count this frame
            return None
        else:
            self._candidate, self._count, self._misses = gesture_name, 1, 0

        if self._count >= self._stable_frames:
            self._cooldown_until = now + self._cooldown
            self._dynamic_until = max(self._dynamic_until, now + min(self._dynamic_cooldown, 0.5))
            fired = self._candidate
            self.reset()
            return fired

        return None


class HoldToggle:
    """Fires once when a condition (e.g. SHAKA on both hands) has held for `stable_frames` frames.

    Up to `tolerance_frames` frames without the condition do not restart the count. After firing it
    stays latched until the condition has been gone for `release_frames` frames, so holding the gesture
    toggles once, not on and off again.
    """

    def __init__(self, stable_frames: int = 8, release_frames: int = 6, tolerance_frames: int = 2):
        self._stable = max(1, stable_frames)
        self._release = max(1, release_frames)
        self._tolerance = tolerance_frames
        self._count = 0
        self._absent = 0
        self._latched = False

    @property
    def progress(self) -> float:
        return 0.0 if self._latched else min(1.0, self._count / self._stable)

    def reset(self) -> None:
        self._count = self._absent = 0
        self._latched = False

    def update(self, held: bool) -> bool:
        if held:
            self._absent = 0
            if self._latched:
                return False
            self._count += 1
            if self._count >= self._stable:
                self._count, self._latched = 0, True
                return True
            return False
        self._absent += 1
        if self._absent > self._tolerance:
            self._count = 0
        if self._absent >= self._release:
            self._latched = False
        return False


class MajorityFilter:
    """Most frequent value of the last `window` readings, once it has `min_votes` votes (else None)."""

    def __init__(self, window: int = 7, min_votes: int = 5):
        self._window = max(1, window)
        self._min_votes = max(1, min(min_votes, self._window))
        self._values: collections.deque[str | None] = collections.deque(maxlen=self._window)

    def reset(self) -> None:
        self._values.clear()

    def update(self, value: str | None) -> str | None:
        self._values.append(value)
        counts = collections.Counter(v for v in self._values if v)
        if not counts:
            return None
        best, votes = counts.most_common(1)[0]
        return best if votes >= self._min_votes else None


class IdleTimer:
    """Gesture control turns itself off after ``timeout`` seconds without any recognized gesture.

    ``update(seen, now)`` is called every frame while control is on (``seen`` = a hand gesture was recognized
    this frame) and returns True once when the time is up. ``timeout <= 0`` = never. The timeout can change
    at any time (setting synced from the SYNA app); it applies to the running countdown.
    """

    def __init__(self, timeout_seconds: float = 0.0):
        self.timeout = float(timeout_seconds or 0.0)
        self._last: float | None = None

    @property
    def enabled(self) -> bool:
        return self.timeout > 0

    def reset(self, now: float) -> None:
        self._last = now

    def remaining(self, now: float) -> float | None:
        """Seconds left before control turns off (None = never / not started)."""
        if not self.enabled or self._last is None:
            return None
        return max(0.0, self.timeout - (now - self._last))

    def update(self, seen: bool, now: float) -> bool:
        if self._last is None or seen:
            self._last = now
            return False
        if self.enabled and now - self._last >= self.timeout:
            self._last = now
            return True
        return False
