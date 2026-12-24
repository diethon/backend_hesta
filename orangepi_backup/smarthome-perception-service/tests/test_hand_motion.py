"""Raising / lowering the hand must not fire a static gesture (e.g. FIST / PINCH = power off)."""

from types import SimpleNamespace

from app.perception.gesture.debounce import GestureDebouncer
from app.perception.gesture.hand_features import HandMotion


def hand(cx: float, cy: float, size: float = 0.1, curl: float = 0.0) -> list[SimpleNamespace]:
    """21 landmarks of a hand whose palm is around (cx, cy); ``curl`` moves only the fingertips."""
    lms = [SimpleNamespace(x=cx, y=cy, z=0.0) for _ in range(21)]
    lms[0] = SimpleNamespace(x=cx, y=cy + size / 2, z=0.0)          # wrist
    lms[5] = SimpleNamespace(x=cx - size / 3, y=cy - size / 4, z=0.0)  # index knuckle
    lms[9] = SimpleNamespace(x=cx, y=cy - size / 2, z=0.0)          # middle knuckle
    lms[17] = SimpleNamespace(x=cx + size / 3, y=cy - size / 4, z=0.0)  # pinky knuckle
    for tip in (4, 8, 12, 16, 20):
        lms[tip] = SimpleNamespace(x=cx, y=cy - size + curl, z=0.0)
    return lms


def test_still_hand_is_slow_even_when_closing_into_a_fist():
    motion = HandMotion()
    speeds = [motion.update(hand(0.5, 0.5, curl=i * 0.01), t) for i, t in enumerate(range(0, 400, 33))]
    assert max(speeds) < 0.5


def test_raising_hand_from_hip_is_fast():
    motion = HandMotion()
    # palm goes from the bottom of the image to the middle in 0.6 s (hand length 0.1)
    speeds = [motion.update(hand(0.5, 0.9 - 0.4 * t / 600), t) for t in range(0, 600, 33)]
    assert min(speeds[5:]) > 2.0


def test_same_speed_near_or_far():
    near, far = HandMotion(), HandMotion()
    for t in range(0, 300, 33):
        v_near = near.update(hand(0.5, 0.5 + 0.002 * t / 33 * 2, size=0.2), t)
        v_far = far.update(hand(0.5, 0.5 + 0.002 * t / 33, size=0.1), t)
    assert abs(v_near - v_far) < 0.05


def test_hand_gone_resets():
    motion = HandMotion()
    motion.update(hand(0.5, 0.9), 0)
    assert motion.update(None, 33) == 0.0
    assert motion.update(hand(0.5, 0.2), 66) == 0.0  # no jump from where the hand was before


def test_pinch_needs_a_steady_hold_like_other_static_gestures():
    deb = GestureDebouncer(stable_frames=3, cooldown_seconds=0.0)
    assert deb.update("PINCH") is None  # one frame read as PINCH while the hand passes by: nothing
    assert deb.update(None) is None
    assert [deb.update("PINCH") for _ in range(3)] == [None, None, "PINCH"]
