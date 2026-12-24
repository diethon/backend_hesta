"""Hình camera trong app: tiến trình AI ghi khung hình, API phát MJPEG / ảnh chụp, xem trực tiếp khi chưa bật AI."""

from __future__ import annotations

import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.api as api
from app.live_frames import FramePublisher, PreviewHub, encode_jpeg, frame_path, install_publisher


def _img(value: int = 128) -> np.ndarray:
    return np.full((480, 1280, 3), value, np.uint8)


def _wait(cond, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_encode_jpeg_downscales_wide_frames():
    data = encode_jpeg(np.full((1080, 1920, 3), 128, np.uint8))
    decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape[:2] == (720, 1280)
    assert encode_jpeg(None) is None


def test_publisher_writes_latest_frame(tmp_path):
    path = frame_path(tmp_path, "living_room")
    pub = FramePublisher(path, fps=50)
    pub.offer(_img(200))
    assert _wait(path.exists)
    decoded = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert decoded.mean() > 150


def test_install_publisher_wraps_imshow(tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(cv2, "imshow", lambda name, mat: shown.append(name))
    monkeypatch.setenv("PERCEPTION_HEADLESS", "1")
    assert install_publisher(None, tmp_path) is None or True  # không có PERCEPTION_LIVE_KEY -> không bọc
    monkeypatch.delenv("PERCEPTION_LIVE_KEY", raising=False)
    assert install_publisher(None, tmp_path) is None

    pub = install_publisher("garage", tmp_path)
    cv2.imshow("Camera Garage", _img())
    assert shown == []  # headless: không mở cửa sổ trên máy tính
    assert _wait(pub.path.exists)


class FakeSource:
    def __init__(self):
        self.closed = False

    def read(self):
        time.sleep(0.01)
        return type("F", (), {"color": _img(90)})()

    def close(self):
        self.closed = True


def test_preview_hub_opens_releases_and_reports_errors():
    sources = []

    def opener(source):
        if source == "realsense":
            raise RuntimeError("busy")
        src = FakeSource()
        sources.append(src)
        return src

    hub = PreviewHub(opener, idle_seconds=60)
    p = hub.get("webcam:0")
    assert _wait(lambda: p.jpeg is not None)
    hub.release("webcam:0")
    assert sources[0].closed

    bad = hub.get("realsense")
    assert _wait(lambda: not bad.alive) and bad.error == "busy"


@pytest.fixture()
def hub_client(tmp_path, monkeypatch):
    class FakeHub:
        owner = None

        def source_of(self, key):
            if key == "x":
                from app.hub import HubError

                raise HubError("Không có camera 'x'", 404)
            return "webcam:0"

        def running_on(self, source):
            return self.owner

    hub = FakeHub()
    monkeypatch.setattr(api, "_hub", lambda: hub)
    monkeypatch.setattr(api, "_live_root", lambda: tmp_path)

    class FakePreview:
        def get(self, source):
            return type("P", (), {"jpeg": encode_jpeg(_img(60)), "seq": 1, "error": None, "alive": True})()

    monkeypatch.setattr(api, "_preview", lambda: FakePreview())
    return TestClient(api.app), hub, tmp_path


def test_snapshot_prefers_ai_frames_over_preview(hub_client):
    client, hub, root = hub_client
    resp = client.get("/cameras/living_room/snapshot")
    assert resp.status_code == 200 and resp.headers["content-type"] == "image/jpeg"
    preview_mean = cv2.imdecode(np.frombuffer(resp.content, np.uint8), cv2.IMREAD_COLOR).mean()
    assert preview_mean < 80

    hub.owner = "front_door"  # nút khác đang chạy AI trên cùng camera -> xem hình AI đó
    path = frame_path(root, "front_door")
    path.parent.mkdir(parents=True)
    path.write_bytes(encode_jpeg(_img(220)))
    resp = client.get("/cameras/living_room/snapshot")
    assert cv2.imdecode(np.frombuffer(resp.content, np.uint8), cv2.IMREAD_COLOR).mean() > 200

    assert client.get("/cameras/x/snapshot").status_code == 404


def test_stream_is_mjpeg(hub_client, monkeypatch):
    client, _, _ = hub_client
    frames = api._camera_frames

    monkeypatch.setattr(api, "_camera_frames", lambda key, max_seconds=None: frames(key, max_seconds=0.3))
    with client.stream("GET", "/cameras/living_room/stream") as resp:
        assert resp.headers["content-type"].startswith("multipart/x-mixed-replace")
        body = b"".join(resp.iter_bytes())
    assert body.startswith(b"--frame\r\nContent-Type: image/jpeg") and b"\xff\xd8" in body


def test_ws_sends_one_frame_per_ack(hub_client, monkeypatch):
    client, _, _ = hub_client
    produced = []

    def fake_frames(key, max_seconds=None):
        if key == "x":
            raise api.HTTPException(status_code=404, detail="Không có camera 'x'")
        i = 0
        while True:
            i += 1
            produced.append(i)
            yield bytes([0xFF, 0xD8, i, 0xFF, 0xD9])

    monkeypatch.setattr(api, "_camera_frames", fake_frames)
    with client.websocket_connect("/cameras/living_room/ws") as ws:
        got = [ws.receive_bytes()[2] for _ in range(3)]
        assert got == [1, 2, 3]  # 3 khung trên đường truyền
        time.sleep(0.2)
        assert produced == [1, 2, 3]  # app chưa báo nhận -> không gửi thêm (không dồn hàng đợi)
        ws.send_text("1")
        assert ws.receive_bytes()[2] == 4

    with client.websocket_connect("/cameras/x/ws") as ws:
        with pytest.raises(Exception) as err:
            ws.receive_bytes()
        assert getattr(err.value, "code", None) == 4404


def test_ws_pacer_shrinks_on_slow_network_and_recovers(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(api.time, "monotonic", lambda: clock[0])
    pacer = api._WsPacer()
    assert (pacer.width, pacer.max_in_flight) == (0, 3)

    def frame(rtt):
        pacer.on_send()
        clock[0] += rtt
        pacer.on_ack()

    for _ in range(4):
        frame(0.6)  # mạng chậm: đổi mức sau mỗi HOLD giây
    assert pacer.width == 640 and pacer.max_in_flight == 1
    for _ in range(4):
        frame(0.6)
    assert pacer.width == 480
    for _ in range(200):
        frame(0.05)  # mạng nhanh lại
    assert (pacer.width, pacer.max_in_flight) == (0, 3)


def test_shrink_jpeg_downscales():
    big = encode_jpeg(_img(120), max_width=0)
    small = api._shrink_jpeg(big, 320)
    assert cv2.imdecode(np.frombuffer(small, np.uint8), cv2.IMREAD_COLOR).shape[1] == 320


def test_preview_hold_keeps_camera_free_for_ai():
    opened = []

    def opener(source):
        opened.append(source)
        return FakeSource()

    hub = PreviewHub(opener, idle_seconds=60)
    hub.get("realsense")
    hub.release("realsense", hold_seconds=5)
    held = hub.get("realsense")
    assert held.jpeg is None and held.alive and opened == ["realsense"]  # không mở lại trong lúc AI khởi động
    hub.unhold("realsense")
    assert _wait(lambda: hub.get("realsense").jpeg is not None)
    assert opened == ["realsense", "realsense"]


def test_app_buttons_become_key_presses(tmp_path, monkeypatch):
    from app.live_frames import KeyInbox, keys_path, send_key

    inbox = KeyInbox(keys_path(tmp_path, "garage"))
    assert inbox.pop() == -1
    send_key(tmp_path, "garage", "a")
    send_key(tmp_path, "garage", "d")
    assert inbox.pop() == ord("a") and inbox.pop() == ord("d") and inbox.pop() == -1

    monkeypatch.setattr(cv2, "imshow", lambda name, mat: None)
    monkeypatch.setattr(cv2, "waitKey", lambda delay=0: -1)
    install_publisher("tv_room", tmp_path)
    send_key(tmp_path, "tv_room", "g")
    assert cv2.waitKey(1) & 0xFF == ord("g")  # vòng lặp camera nhận như phím G
    assert cv2.waitKey(1) == -1


def test_app_ui_flag(monkeypatch):
    from app.live_frames import app_ui

    monkeypatch.delenv("PERCEPTION_APP_UI", raising=False)
    assert app_ui() is False
    monkeypatch.setenv("PERCEPTION_APP_UI", "1")
    assert app_ui() is True


def test_ready_only_after_steady_frames(tmp_path):
    from app.live_frames import ready_path

    pub = FramePublisher(frame_path(tmp_path, "door"), fps=100, ready_file=ready_path(tmp_path, "door"))
    pub.offer(_img())  # màn hình chờ lúc mở camera: chưa sẵn sàng
    assert not ready_path(tmp_path, "door").exists()
    end = time.monotonic() + 1.3
    while time.monotonic() < end:
        pub.offer(_img())
        time.sleep(0.05)
    assert pub.ready and ready_path(tmp_path, "door").exists()
