"""Chế độ ban đêm: cử chỉ đơn giản chỉ từ độ sâu D455 (cảnh độ sâu giả lập)."""

import numpy as np

from app.perception.gesture.night_depth import (
    DarknessMonitor,
    DepthGestureRecognizer,
    NightConfig,
    count_reversals,
)

W, H, FX = 848, 480, 425.0
WALL, BODY = 3.0, 1.6


def px(m: float, z: float) -> int:
    return int(round(m * FX / z))


def scene(person: bool = True) -> np.ndarray:
    d = np.full((H, W), WALL, np.float32)
    if person:  # thân người 0.45 x 0.7 m, giữa ảnh
        bw, bh = px(0.45, BODY), px(0.7, BODY)
        d[H - bh:, W // 2 - bw // 2: W // 2 + bw // 2] = BODY
    return d


def draw_palm(d: np.ndarray, cx: int, cy: int, z: float) -> None:
    """Bàn tay xòe: lòng bàn tay + 4 ngón dựng đứng cách nhau + ngón cái chĩa ngang."""
    pw, ph = px(0.09, z), px(0.10, z)
    fw, fl, gap = px(0.016, z), px(0.075, z), px(0.012, z)
    x0, y0 = cx - pw // 2, cy - ph // 2
    d[y0:y0 + ph, x0:x0 + pw] = z
    fx = x0
    for _ in range(4):
        d[y0 - fl:y0, fx:fx + fw] = z
        fx += fw + gap
    d[y0 + ph // 3: y0 + ph // 3 + fw, x0 - px(0.05, z):x0] = z  # ngón cái


def draw_fist(d: np.ndarray, cx: int, cy: int, z: float) -> None:
    r = px(0.045, z)
    yy, xx = np.ogrid[:H, :W]
    d[(yy - cy) ** 2 + (xx - cx) ** 2 <= r * r] = z


def run(frames, rec=None, dt_ms=33):
    rec = rec or DepthGestureRecognizer(NightConfig())
    results = []
    for i, d in enumerate(frames):
        res, meta = rec.process(d, FX, i * dt_ms)
        results.append((res.gesture if res else None, meta))
    return rec, results


def held(draw, n=10, z=1.2):
    frames = [scene()]  # khung đầu: học nền (người đã ngồi sẵn trong phòng)
    for _ in range(n):
        d = scene()
        draw(d, W // 2, H // 2 - 40, z)
        frames.append(d)
    return frames


def test_open_palm_from_depth_only():
    _, results = run(held(draw_palm))
    names = [g for g, _ in results[3:]]
    assert names.count("OPEN_PALM") >= len(names) - 1, names


def test_fist_from_depth_only():
    _, results = run(held(draw_fist))
    names = [g for g, _ in results[3:]]
    assert names.count("FIST") >= len(names) - 1, names


def _with_forearm(draw):
    def _draw(d, cx, cy, z):
        draw(d, cx, cy, z)
        d[cy:cy + px(0.30, z), cx - px(0.03, z):cx + px(0.03, z)] = z + 0.02  # cẳng tay dựng đứng
    return _draw


def _noisy(frames, seed=0):
    """Nhiễu độ sâu ~1 cm + 3% điểm mất (0) như D455 thật."""
    rng = np.random.default_rng(seed)
    out = []
    for d in frames:
        n = d + rng.normal(0, 0.01, d.shape).astype(np.float32)
        n[rng.random(d.shape) < 0.03] = 0
        out.append(n)
    return out


def test_fist_and_palm_with_forearm_and_noise():
    _, results = run(_noisy(held(_with_forearm(draw_fist), n=12)))
    names = [g for g, _ in results[3:]]
    assert names.count("FIST") >= len(names) - 2, names
    _, results = run(_noisy(held(_with_forearm(draw_palm), n=12), seed=1))
    names = [g for g, _ in results[3:]]
    assert names.count("OPEN_PALM") >= len(names) - 2, names
    assert "FIST" not in names


def test_no_gesture_without_hand():
    _, results = run([scene() for _ in range(10)])
    assert all(g is None and meta["night_hand"] is None for g, meta in results)


def test_hand_not_in_front_of_body_is_ignored():
    """Người mới bước vào (chưa thành nền), tay sát người: không phải cử chỉ (tránh đầu / vai bị đọc là FIST)."""
    frames = [scene(person=False)]
    for _ in range(8):
        d = scene()
        draw_fist(d, W // 2, H // 2 + 60, BODY - 0.05)
        frames.append(d)
    _, results = run(frames)
    assert all(g is None for g, _ in results)


def test_hand_too_far_for_shape_still_tracked():
    _, results = run(held(draw_palm, z=2.2))
    assert results[-1][1]["night_hand"] is not None
    assert all(g is None for g, _ in results)  # quá xa để đọc ngón, nhưng vẫn theo dõi để vuốt


def _moving(xs_m, z=1.2, settle=10):
    frames = [scene()]
    xs = [0.0] * settle + list(xs_m)
    for x in xs:
        d = scene()
        draw_fist(d, W // 2 + px(x, z), H // 2 - 40, z)
        frames.append(d)
    return frames


def test_swipe_right_and_left():
    _, results = run(_moving(np.linspace(0, 0.35, 10)))
    assert "SWIPE_RIGHT" in [g for g, _ in results]
    _, results = run(_moving(np.linspace(0, -0.35, 10)))
    assert "SWIPE_LEFT" in [g for g, _ in results]


def test_wave_toggles_not_swipe():
    wave = list(0.08 * np.sin(np.linspace(0, 4 * np.pi, 36)))
    _, results = run(_moving(wave))
    names = [g for g, _ in results if g]
    assert "WAVE" in names
    assert not any(n.startswith("SWIPE") for n in names), names


def test_push_forward():
    frames = [scene()]
    for z in [1.4] * 10 + list(np.linspace(1.4, 1.1, 8)):
        d = scene()
        draw_fist(d, W // 2, H // 2 - 40, float(z))
        frames.append(d)
    _, results = run(frames)
    assert "PUSH_FORWARD" in [g for g, _ in results]


def test_count_reversals():
    assert count_reversals([0, 0.1, 0, 0.1, 0], 0.05) == 3
    assert count_reversals([0, 0.02, 0, 0.02, 0], 0.05) == 0
    assert count_reversals([0, 0.1, 0.2, 0.3], 0.05) == 0


def test_darkness_monitor_hysteresis():
    mon = DarknessMonitor(NightConfig(dark_below=30, light_above=55, switch_seconds=2.0))
    bright = np.full((48, 64, 3), 120, np.uint8)
    dark = np.full((48, 64, 3), 5, np.uint8)
    dim = np.full((48, 64, 3), 40, np.uint8)
    assert mon.update(bright, 0.0) is False
    assert mon.update(dark, 1.0) is False  # chưa đủ 2 giây
    assert mon.update(dark, 3.5) is True
    assert mon.update(dim, 10.0) is True  # 40 chưa vượt light_above -> vẫn ban đêm
    assert mon.update(dim, 13.0) is True
    assert mon.update(bright, 14.0) is True
    assert mon.update(bright, 16.5) is False


def test_night_config_from_dict():
    cfg = NightConfig.from_dict({"mode": "ON", "swipe_m": "0.3", "wave_reversals": 2, "laser_power": None,
                                 "activation_gesture": "wave", "unknown": 1})
    assert cfg.mode == "on" and cfg.swipe_m == 0.3 and cfg.wave_reversals == 2
    assert cfg.laser_power is None and cfg.activation_gesture == "WAVE"
    assert DarknessMonitor(cfg).update(np.zeros((10, 10, 3), np.uint8), 0.0) is True
