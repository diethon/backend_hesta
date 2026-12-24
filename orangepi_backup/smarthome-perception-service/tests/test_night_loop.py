"""Vòng cử chỉ: phòng tối -> tự bật laser + nhận cử chỉ bằng độ sâu; vẫy tay bật điều khiển, xòe tay gửi lệnh."""

import dataclasses
from types import SimpleNamespace

import numpy as np

from app.perception.face.camera_source import Frame
from app.perception.gesture import recognizer as rec
from tests.test_night_depth import FX, H, W, draw_fist, draw_palm, px, scene


class FakeSource:
    def __init__(self, frames):
        self._frames = iter(frames)
        self.emitter_calls: list[bool] = []
        self.keep_fps_calls: list[bool] = []
        self.name = "Fake D455"

    def read(self):
        clock.t += 0.033
        return next(self._frames, None)

    def set_emitter(self, on, laser_power=None):
        self.emitter_calls.append(on)
        return True

    def set_keep_fps(self, keep):
        self.keep_fps_calls.append(keep)

    def close(self):
        pass


clock = SimpleNamespace(t=1000.0)


def _frame(bright: bool, depth: np.ndarray | None = None) -> Frame:
    color = np.full((H, W, 3), 130 if bright else 3, np.uint8)
    d = scene() if depth is None else depth
    return Frame(color, np.ascontiguousarray(d[:, ::-1]), None, FX)  # vòng lặp lật lại như gương


def _hand(draw, x_m=0.0, z=1.2):
    d = scene()
    draw(d, W // 2 + px(x_m, z), H // 2 - 40, z)
    return d


def test_dark_room_switches_to_depth_and_gestures_work(monkeypatch):
    from app.config import load_settings

    settings = load_settings()
    gesture = dict(settings.gesture)
    gesture["night"] = {"mode": "auto", "switch_seconds": 0.1}
    gesture["require_activation"] = True
    settings = dataclasses.replace(settings, gesture=gesture)

    frames = [_frame(True) for _ in range(5)]  # phòng sáng
    frames += [_frame(False) for _ in range(8)]  # tắt đèn -> chuyển ban đêm + học nền
    frames += [_frame(False, _hand(draw_fist)) for _ in range(10)]  # giơ tay, đứng yên
    wave = 0.08 * np.sin(np.linspace(0, 4 * np.pi, 36))
    frames += [_frame(False, _hand(draw_fist, x)) for x in wave]  # vẫy tay -> bật điều khiển
    frames += [_frame(False, _hand(draw_palm)) for _ in range(20)]  # xòe tay -> OPEN_PALM
    source = FakeSource(frames)

    monkeypatch.setattr(rec, "open_gesture_camera", lambda *a, **k: rec._CaptureAdapter(source))
    monkeypatch.setattr(rec, "UnifiedGesturePipeline", lambda **_: SimpleNamespace(
        process_frame=lambda *_: (None, {"two_hand_frame": None}),
        _dynamic_detector=SimpleNamespace(reset=lambda: None),
        close=lambda: None,
    ))
    monkeypatch.setattr(rec, "time", SimpleNamespace(monotonic=lambda: clock.t, time=lambda: clock.t))
    monkeypatch.setattr(rec.cv2, "imshow", lambda *a: None)
    monkeypatch.setattr(rec.cv2, "waitKey", lambda *a: -1)
    monkeypatch.setattr(rec.cv2, "destroyAllWindows", lambda: None)

    fired = []
    rec.run_gesture_loop(
        camera_index=0, camera="realsense", model_path=settings.gesture_model_path,
        stable_frames=8, cooldown_seconds=2.0, settings=settings,
        on_gesture=lambda g: fired.append(g.gesture),
    )

    assert source.emitter_calls == [True]  # tối -> bật laser (chỉ 1 lần)
    assert source.keep_fps_calls == [True]
    assert "OPEN_PALM" in fired
    assert "WAVE" not in fired  # vẫy tay chỉ để bật điều khiển, không gửi lệnh
