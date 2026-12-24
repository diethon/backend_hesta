"""A hand hanging down (fingers to the floor) is resting: it must not be read as a gesture."""

from types import SimpleNamespace

from app.perception.gesture.hand_features import hand_down_angle_deg, is_relaxed_hand


def hand(dx: float, dy: float) -> list[SimpleNamespace]:
    """21 landmarks: wrist at (0.5, 0.5), middle finger MCP (index 9) offset by (dx, dy)."""
    lms = [SimpleNamespace(x=0.5, y=0.5, z=0.0) for _ in range(21)]
    lms[9] = SimpleNamespace(x=0.5 + dx, y=0.5 + dy, z=0.0)
    return lms


def test_angle_directions():
    assert hand_down_angle_deg(hand(0.0, 0.1)) == 90       # fingers straight down
    assert hand_down_angle_deg(hand(0.0, -0.1)) == -90     # fingers straight up
    assert abs(hand_down_angle_deg(hand(0.1, 0.0))) < 1e-9  # sideways


def test_hanging_hand_is_relaxed():
    assert is_relaxed_hand(hand(0.0, 0.1))
    assert is_relaxed_hand(hand(0.03, 0.1))  # slightly tilted, still hanging


def test_raised_or_sideways_hand_is_not_relaxed():
    assert not is_relaxed_hand(hand(0.0, -0.1))   # raised: command pose
    assert not is_relaxed_hand(hand(0.1, 0.0))    # sideways (e.g. FINGER_GUN, THUMB_LEFT)
    assert not is_relaxed_hand(hand(-0.1, 0.05))  # a little below horizontal


def test_aspect_ratio_is_applied():
    # 0.05 wide vs 0.05 high in normalized units is 45 degrees only on a square image;
    # on 16:9 the x step is longer, so the hand points less steeply down.
    assert is_relaxed_hand(hand(0.05, 0.05), max_down_deg=40, aspect=1.0)
    assert not is_relaxed_hand(hand(0.05, 0.05), max_down_deg=40, aspect=16 / 9)


def test_90_degrees_disables():
    assert not is_relaxed_hand(hand(0.0, 0.1), max_down_deg=90)
