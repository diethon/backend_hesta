"""Speaker announcements of the Gesture AI (app/announce.py) and the state manager hooks they use."""

from __future__ import annotations

import threading
import time

import pytest

from app.announce import (
    AnnounceConfig,
    Announcer,
    GestureAnnouncer,
    control_message,
    device_label,
    load_announce_config,
    result_message,
    selection_message,
    warmup_phrases,
)
from app.config import Settings
from app.intent.devices import DeviceRegistry, GestureDevice
from app.intent.gesture_intent import GestureStateManager
from app.intent.models import CommandStatus, ExecutionResult, Intent, TwoHandFrame

TARGETS = {
    "devices": [
        {"id": "l-ceiling", "name": "Đèn trần", "deviceType": "LIGHT", "roomName": "Phòng khách", "defaultDevice": True},
        {"id": "l-desk", "name": "Đèn bàn", "deviceType": "LIGHT", "defaultDevice": True},
        {"id": "l-bed", "name": "Đèn ngủ phòng ngủ", "deviceType": "LIGHT", "roomName": "Phòng ngủ", "defaultDevice": True},
        {"id": "fan-1", "name": "Quạt", "deviceType": "FAN", "defaultDevice": True},
        {"id": "c-1", "name": "Rèm", "gestureType": "CURTAIN", "deviceType": "ROLLING_DOOR", "nodeId": "n2",
         "defaultDevice": True},
    ],
    "scenes": [{"id": "scene-1", "name": "Xem phim"}],
}


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        backend_base_url="http://localhost:8080", backend_token="", backend_email="", backend_password="",
        default_device_id="", camera_index=0, api_host="127.0.0.1", api_port=8090,
        gesture={}, gesture_map={}, bindings_path=tmp_path / "bindings.yaml",
    )


@pytest.fixture
def mgr(settings) -> GestureStateManager:
    registry = DeviceRegistry()
    registry.update_from_backend(TARGETS)
    return GestureStateManager(settings, devices=registry)


class FakeAnnouncer:
    def __init__(self, **cfg):
        self.config = AnnounceConfig(**cfg)
        self.said: list[str] = []
        self.warmed: list[str] = []

    def say(self, text):
        if text:
            self.said.append(text)

    def warmup(self, phrases):
        self.warmed = list(phrases)

    def close(self):
        pass


def ok(intent: Intent) -> ExecutionResult:
    return ExecutionResult(device_id=intent.device_id, action=intent.action, status=CommandStatus.SUCCEEDED, success=True)


class TestMessages:
    def test_device_label_adds_room_once(self):
        assert device_label(GestureDevice("a", "Đèn trần", "LIGHT", room_name="Phòng khách")) == "Đèn trần Phòng khách"
        assert device_label(GestureDevice("b", "Đèn ngủ phòng ngủ", "LIGHT", room_name="Phòng ngủ")) == "Đèn ngủ phòng ngủ"
        assert device_label(GestureDevice("c", "Quạt", "FAN")) == "Quạt"

    @pytest.mark.parametrize("action,expected", [
        ("POWER_ON", "Đã bật Đèn bàn."),
        ("POWER_OFF", "Đã tắt Đèn bàn."),
        ("TURN_ON", "Đã bật Đèn bàn."),
        ("OPEN", "Đã mở Đèn bàn."),
        ("CLOSE", "Đã đóng Đèn bàn."),
    ])
    def test_power_success(self, action, expected):
        intent = Intent(device_id="x", action=action, target_name="Đèn bàn")
        assert result_message(intent, ok(intent)) == expected

    def test_failure_reason(self):
        intent = Intent(device_id="x", action="TURN_OFF", target_name="Quạt")
        res = ExecutionResult("x", "TURN_OFF", CommandStatus.DEVICE_OFFLINE, False, error_code="DEVICE_OFFLINE")
        assert result_message(intent, res) == "Không tắt được Quạt, thiết bị đang ngoại tuyến."
        res = ExecutionResult("x", "TURN_OFF", CommandStatus.FAILED, False, error_code="WHATEVER")
        assert result_message(intent, res) == "Không tắt được Quạt."

    def test_scene_and_group(self):
        scene = Intent(device_id="s", action="RUN_SCENE", kind="SCENE", target_name="Xem phim")
        assert result_message(scene, ok(scene)) == "Đã chạy kịch bản Xem phim."
        group = Intent(device_id="g", action="TURN_OFF", kind="GROUP", target_name="Đèn tầng 1")
        assert result_message(group, ok(group)) == "Đã tắt nhóm Đèn tầng 1."

    @pytest.mark.parametrize("action", ["SET_BRIGHTNESS", "SET_RGB", "TV_KEY", "TEMPERATURE_PLUS", "STOP"])
    def test_other_actions_are_silent(self, action):
        intent = Intent(device_id="x", action=action, target_name="Đèn")
        assert result_message(intent, ok(intent)) is None

    def test_selection_adds_position_only_for_same_names(self):
        a, b = GestureDevice("a", "Đèn", "LIGHT"), GestureDevice("b", "Đèn", "LIGHT")
        assert selection_message(b, 2, 2, [a, b]) == "Đã chọn Đèn, số 2 trên 2."
        c = GestureDevice("c", "Đèn ngủ", "LIGHT")
        assert selection_message(c, 2, 2, [a, c]) == "Đã chọn Đèn ngủ."

    def test_control(self):
        assert control_message(True) == "Đã bật điều khiển cử chỉ."
        assert control_message(False) == "Đã tắt điều khiển cử chỉ."
        assert control_message(False, "idle") == "Đã tự tắt điều khiển cử chỉ."


class TestStateManagerHooks:
    def test_selection_announced_once_per_change_and_only_with_several_devices(self, mgr):
        speaker = FakeAnnouncer()
        GestureAnnouncer(speaker, mgr)

        for _ in range(5):  # the left hand re-selects lights every frame
            mgr.process_frame(TwoHandFrame(left_hand_fingers=1))
        assert speaker.said == ["Đã chọn Đèn trần Phòng khách."]

        mgr.process_frame(TwoHandFrame(left_hand_fingers=3))  # the only fan: nothing to choose
        assert speaker.said == ["Đã chọn Đèn trần Phòng khách."]

        mgr.process_frame(TwoHandFrame(left_hand_fingers=1))
        mgr.process_frame(TwoHandFrame(right_hand_gesture="FINGER_GUN"))  # next light
        assert speaker.said[-2:] == ["Đã chọn Đèn trần Phòng khách.", "Đã chọn Đèn bàn."]

    def test_cycle_wraps_and_announces(self, mgr):
        speaker = FakeAnnouncer()
        GestureAnnouncer(speaker, mgr)
        mgr.select_type("LIGHT")
        for _ in range(3):
            mgr.cycle_device(1)
        assert speaker.said == ["Đã chọn Đèn trần Phòng khách.", "Đã chọn Đèn bàn.",
                                "Đã chọn Đèn ngủ phòng ngủ.", "Đã chọn Đèn trần Phòng khách."]

    def test_control_toggle(self, mgr):
        speaker = FakeAnnouncer()
        GestureAnnouncer(speaker, mgr)
        mgr.set_control_active(False, reason="startup")  # camera just opened: silent
        mgr.set_control_active(True)
        mgr.set_control_active(False, reason="idle")
        mgr.set_control_active(False)  # no change: silent
        assert speaker.said == ["Đã bật điều khiển cử chỉ.", "Đã tự tắt điều khiển cử chỉ."]

    def test_reactivation_announces_selection_again(self, mgr):
        speaker = FakeAnnouncer(control_toggle=False)
        GestureAnnouncer(speaker, mgr)
        mgr.select_type("LIGHT")
        mgr.set_control_active(False)
        mgr.set_control_active(True)
        mgr.select_type("LIGHT")
        assert speaker.said == ["Đã chọn Đèn trần Phòng khách.", "Đã chọn Đèn trần Phòng khách."]

    def test_disabled_parts_stay_silent(self, mgr):
        speaker = FakeAnnouncer(device_select=False, control_toggle=False, failures=False)
        gesture_speaker = GestureAnnouncer(speaker, mgr)
        mgr.select_type("LIGHT")
        mgr.cycle_device(1)
        mgr.set_control_active(False)
        intent = mgr.process_frame(TwoHandFrame(right_hand_gesture="FIST"))
        gesture_speaker.on_result(intent, ExecutionResult(intent.device_id, intent.action, CommandStatus.TIMEOUT, False,
                                                          error_code="TIMEOUT_NO_ACK"))
        assert speaker.said == []

    def test_app_setting_mutes_gestures_only(self, mgr, settings, monkeypatch):
        """speakerAnnouncements from the SYNA app (gesture-settings sync) mutes / unmutes the gesture speaker."""
        import logging

        import app.intent.gesture_intent as gi
        from app.main import _apply_gesture_settings

        monkeypatch.setattr(gi, "_default_manager", mgr)
        mgr.settings = settings
        speaker = FakeAnnouncer()
        gesture_speaker = GestureAnnouncer(speaker, mgr)
        log = logging.getLogger("test")

        _apply_gesture_settings(settings, {"idleTimeoutSeconds": 30, "speakerAnnouncements": False}, log)
        assert mgr.speaker_enabled is False and mgr.idle_timeout_seconds == 30
        mgr.select_type("LIGHT")
        mgr.set_control_active(False)
        intent = mgr.process_frame(TwoHandFrame(right_hand_gesture="OPEN_PALM"))
        gesture_speaker.on_result(intent, ok(intent))
        assert speaker.said == []

        _apply_gesture_settings(settings, {"idleTimeoutSeconds": 30}, log)  # older backend: keep current value
        assert mgr.speaker_enabled is False
        _apply_gesture_settings(settings, {"idleTimeoutSeconds": 30, "speakerAnnouncements": True}, log)
        mgr.set_control_active(True)
        mgr.cycle_device(1)
        assert speaker.said == ["Đã bật điều khiển cử chỉ.", "Đã chọn Đèn bàn."]

    def test_app_setting_require_activation(self, mgr, settings, monkeypatch):
        """requireActivation from the SYNA app (gesture-settings sync) turns the 2-hand SHAKA start gesture on / off;
        the change itself is not announced."""
        import logging

        import app.intent.gesture_intent as gi
        from app.main import _apply_gesture_settings

        monkeypatch.setattr(gi, "_default_manager", mgr)
        mgr.settings = settings
        speaker = FakeAnnouncer()
        GestureAnnouncer(speaker, mgr)
        log = logging.getLogger("test")

        assert mgr.require_activation is True
        _apply_gesture_settings(settings, {"idleTimeoutSeconds": 30, "requireActivation": False}, log)
        assert mgr.require_activation is False
        _apply_gesture_settings(settings, {"idleTimeoutSeconds": 30}, log)  # older backend: keep current value
        assert mgr.require_activation is False
        _apply_gesture_settings(settings, {"requireActivation": True}, log)
        assert mgr.require_activation is True

        mgr.set_control_active(False, reason="setting")
        mgr.set_control_active(True, reason="setting")
        assert speaker.said == []

    def test_result_uses_device_label_with_room(self, mgr):
        speaker = FakeAnnouncer()
        gesture_speaker = GestureAnnouncer(speaker, mgr)
        mgr.select_type("LIGHT")
        intent = mgr.process_frame(TwoHandFrame(right_hand_gesture="OPEN_PALM"))
        gesture_speaker.on_result(intent, ok(intent))
        assert speaker.said[-1] == "Đã bật Đèn trần Phòng khách."

    def test_listener_error_does_not_break_control(self, mgr):
        def boom(*_):
            raise RuntimeError("speaker gone")
        mgr.on_select = boom
        mgr.on_control = boom
        mgr.select_type("LIGHT")
        mgr.cycle_device(1)
        mgr.set_control_active(False)
        assert mgr.active_target().id == "l-desk" and mgr.control_active is False

    def test_warmup_phrases(self, mgr):
        phrases = warmup_phrases(mgr.devices, AnnounceConfig())
        assert "Đã chọn Đèn bàn." in phrases
        assert "Đã bật Quạt." in phrases and "Đã mở Rèm." in phrases
        assert not any(p.startswith("Đã chọn Quạt") for p in phrases)  # one fan only


class TestAnnouncer:
    def test_plays_in_background_and_caches(self, tmp_path):
        played, fetched = [], []
        done = threading.Event()

        def fetch(text):
            fetched.append(text)
            return b"MP3" * 200

        def play(data):
            played.append(data)
            done.set()

        a = Announcer(AnnounceConfig(), cache_dir=tmp_path, fetcher=fetch, player=play)
        a.say("Đã bật Quạt.")
        assert done.wait(2)
        assert fetched == ["Đã bật Quạt."] and played
        # second instance: read from the disk cache, no fetch
        b = Announcer(AnnounceConfig(), cache_dir=tmp_path, fetcher=lambda t: pytest.fail("fetched again"),
                      player=lambda d: None)
        assert b.audio_for("Đã bật Quạt.") == b"MP3" * 200
        a.close()
        b.close()

    def test_keeps_only_latest_pending(self, tmp_path):
        gate = threading.Event()
        played: list[bytes] = []

        def play(data):
            gate.wait(2)
            played.append(data)

        a = Announcer(AnnounceConfig(), cache_dir=None, fetcher=lambda t: t.encode(), player=play, max_pending=2)
        a.say("1")
        time.sleep(0.1)  # "1" is playing
        for text in ("2", "3", "4", "4"):
            a.say(text)
        gate.set()
        deadline = time.monotonic() + 2
        while len(played) < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert played == [b"1", b"3", b"4"]
        a.close()

    def test_disabled_without_player(self, monkeypatch):
        monkeypatch.setattr("app.announce.shutil.which", lambda _: None)
        a = Announcer(AnnounceConfig(player_cmd=["nope"]), cache_dir=None, fetcher=lambda t: b"x")
        assert not a.enabled
        a.say("hello")  # no error


class TestConfig:
    def test_yaml_and_env(self, settings, monkeypatch):
        s = Settings(**{**settings.__dict__, "gesture": {"announce": {
            "device_select": False, "tts_url": "http://pi:8001/api/voice/tts", "player_cmd": "mpg123 -q -"}}})
        monkeypatch.delenv("GESTURE_ANNOUNCE", raising=False)
        monkeypatch.delenv("ANNOUNCE_TTS_URL", raising=False)
        monkeypatch.delenv("ANNOUNCE_PLAYER", raising=False)
        cfg = load_announce_config(s)
        assert cfg.enabled and not cfg.device_select
        assert cfg.tts_url == "http://pi:8001/api/voice/tts" and cfg.player_cmd == ["mpg123", "-q", "-"]
        monkeypatch.setenv("GESTURE_ANNOUNCE", "0")
        assert load_announce_config(s).enabled is False
