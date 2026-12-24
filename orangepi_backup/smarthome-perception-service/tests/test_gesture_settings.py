"""Gesture settings from the SYNA app (idle timeout, devices excluded from gesture control) + face spoof alerts."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from app.command.binding_sync import BackendBindingSync
from app.intent.bindings import BindingStore
from app.intent.devices import DeviceRegistry
from app.intent.models import GestureResult, TwoHandFrame
from app.perception.face.spoof_alerts import ALERTS_FILE, SpoofNotifier
from app.perception.gesture.debounce import IdleTimer
from app.perception.gesture.recognizer import gesture_seen


def test_idle_timer_fires_once_after_timeout_without_gesture():
    idle = IdleTimer(5)
    idle.reset(100.0)
    assert idle.update(False, 104.0) is False
    assert idle.remaining(104.0) == 1.0
    assert idle.update(True, 104.5) is False  # a gesture restarts the countdown
    assert idle.update(False, 109.0) is False
    assert idle.update(False, 109.6) is True
    assert idle.update(False, 110.0) is False  # fired once, countdown restarted


def test_idle_timer_zero_means_never_and_timeout_can_change_live():
    idle = IdleTimer(0)
    idle.reset(0.0)
    assert idle.update(False, 10_000.0) is False
    assert idle.remaining(10_000.0) is None
    idle.timeout = 30  # setting synced from the app while running
    idle.reset(0.0)
    assert idle.update(False, 31.0) is True


def test_gesture_seen():
    assert gesture_seen(None, None) is False
    assert gesture_seen(None, TwoHandFrame()) is False
    assert gesture_seen(None, TwoHandFrame(left_hand_gesture="POINTING")) is True
    assert gesture_seen(None, TwoHandFrame(right_hand_gesture="NONE")) is False
    assert gesture_seen(GestureResult(gesture="FIST", confidence=0.9, source="GESTURE_AI"), None) is True


def _targets(*devices: dict) -> dict:
    return {"devices": list(devices), "scenes": [], "groups": []}


def _dev(i: str, gtype: str, default: bool, enabled: bool | None = None) -> dict:
    d = {"id": i, "name": i, "deviceType": gtype, "gestureType": gtype, "defaultDevice": default}
    if enabled is not None:
        d["gestureEnabled"] = enabled
    return d


def test_registry_skips_devices_with_gesture_control_off():
    reg = DeviceRegistry()
    reg.update_from_backend(_targets(
        _dev("l1", "LIGHT", False, enabled=False),
        _dev("l2", "LIGHT", True, enabled=True),
        _dev("l3", "LIGHT", True),  # older backend: no flag = enabled
        _dev("f1", "FAN", False, enabled=False),
        _dev("f2", "FAN", True, enabled=True),
    ))
    assert [d.id for d in reg.candidates("LIGHT")] == ["l2", "l3"]
    assert reg.get("l1") is None
    assert reg.default_device("FAN").id == "f2"


def _response(payload: dict) -> MagicMock:
    resp = MagicMock(status_code=200)
    resp.json.return_value = payload
    return resp


def test_sync_applies_gesture_settings(tmp_path):
    http = MagicMock()

    def get(url, **_):
        if url.endswith("/gesture-settings"):
            return _response({"result": {"idleTimeoutSeconds": 15, "disabledDeviceIds": []}})
        if url.endswith("/gesture-targets"):
            return _response({"result": _targets()})
        return _response({"result": {"shortcuts": []}})

    http.get.side_effect = get
    applied = []
    auth = MagicMock(get_access_token=MagicMock(return_value="tok"))
    sync = BackendBindingSync("http://b", auth, "h1", BindingStore(tmp_path / "b.yaml"),
                              devices=DeviceRegistry(), session=http, on_settings=applied.append)
    assert sync.sync_once() is True
    assert applied == [{"idleTimeoutSeconds": 15, "disabledDeviceIds": []}]


def test_sync_keeps_settings_when_backend_has_no_settings_endpoint(tmp_path):
    import requests

    http = MagicMock()

    def get(url, **_):
        if url.endswith("/gesture-settings"):
            resp = MagicMock(status_code=404)
            resp.raise_for_status.side_effect = requests.HTTPError("404")
            return resp
        return _response({"result": {"shortcuts": []}})

    http.get.side_effect = get
    applied = []
    auth = MagicMock(get_access_token=MagicMock(return_value=None))
    sync = BackendBindingSync("http://b", auth, "h1", BindingStore(tmp_path / "b.yaml"), session=http,
                              on_settings=applied.append)
    assert sync.sync_once() is True
    assert applied == []


def test_spoof_notifier_only_notifies_no_depth_with_cooldown(tmp_path):
    from app.perception.face.anti_spoof import LivenessResult

    no_depth = LivenessResult(False, "NO_DEPTH")
    clock = iter([0.0, 5.0, 31.0])
    notify = SpoofNotifier("front_door", cooldown_seconds=30, root=tmp_path, toast=False,
                           clock=lambda: next(clock))
    # Other reasons (too far, flat photo, no IR face...) are never notified
    for reason in ("TOO_FAR", "TOO_CLOSE", "FLAT", "BAD_SIZE", "NO_NOSE", "NO_IR_FACE"):
        assert notify("p1", LivenessResult(False, reason)) is False
    assert notify("p1", None) is False
    assert notify("unknown", no_depth) is True
    assert notify("p1", no_depth) is False  # within cooldown
    assert notify("p1", no_depth) is True
    lines = (tmp_path / ALERTS_FILE).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    alert = json.loads(lines[0])
    assert alert["type"] == "FACE_SPOOF" and alert["camera"] == "front_door"
    assert alert["title"] == "Phát hiện giả mạo khuôn mặt"
    assert "Camera cửa chính" in alert["message"]
