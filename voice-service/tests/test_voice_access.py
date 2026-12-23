"""Phân quyền theo giọng nói (app/voice_access.py + chỗ kiểm tra trong pipeline).

Kịch bản kiểm tra: nhà có 2 phòng. Giọng "Việt" chỉ được điều khiển phòng khách, chỉ được xem
điều hòa phòng ngủ, không được đụng đèn phòng ngủ. Giọng "Đức" không phân quyền (ALL).
Mọi lệnh đi qua pipeline thật (intents_vi.json thật) với backend giả; kiểm tra cả việc
backend có thật sự nhận lệnh hay không.
"""
from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import httpx
import pytest

from app import voice_access
from app.audio_gate import AudioGate, AudioGateConfig
from app.device_directory import DeviceDirectory, DeviceDirectoryConfig
from app.dialogue_state import DialogueState
from app.dispatcher import DispatchConfig, Dispatcher
from app.intent import IntentConfig, IntentMapper
from app.pipeline import VoicePipeline
from app.scene_directory import SceneDirectory, SceneDirectoryConfig
from app.stt import SpeechToText
from app.voice_access import VoiceAccessStore, level_of, normalize

REAL_INTENTS_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "intents_vi.json")

ROOM_PK, ROOM_PN = "room-pk", "room-pn"
DEVICES = [
    {"id": "l-pk", "name": "Đèn phòng khách", "deviceType": "LIGHT", "roomName": "Phòng khách", "roomId": ROOM_PK, "homeId": "h-1",
     "currentState": {"power": "OFF"}},
    {"id": "f-pk", "name": "Quạt phòng khách", "deviceType": "FAN", "roomName": "Phòng khách", "roomId": ROOM_PK, "homeId": "h-1",
     "currentState": {"power": "OFF"}},
    {"id": "l-pn", "name": "Đèn phòng ngủ", "deviceType": "LIGHT", "roomName": "Phòng ngủ", "roomId": ROOM_PN, "homeId": "h-1",
     "currentState": {"power": "ON"}},
    {"id": "ac-pn", "name": "Điều hòa phòng ngủ", "deviceType": "AIR_CONDITIONER", "roomName": "Phòng ngủ", "roomId": ROOM_PN,
     "homeId": "h-1", "currentState": {"power": "ON", "temperature": 26}},
]
SCENES = [
    {"id": "sc-pk", "homeId": "h-1", "name": "Tiếp khách", "enabled": True, "index": 1,
     "actions": [{"deviceId": "l-pk", "action": "TURN_ON"}, {"deviceId": "f-pk", "action": "TURN_ON"}]},
    {"id": "sc-ngu", "homeId": "h-1", "name": "Đi ngủ", "enabled": True, "index": 2,
     "actions": [{"deviceId": "l-pk", "action": "TURN_OFF"}, {"deviceId": "l-pn", "action": "TURN_OFF"}]},
]
# Việt: phòng khách CONTROL, phòng ngủ NONE, riêng điều hòa phòng ngủ VIEW
VIET_ACCESS = {"scope": "CUSTOM",
               "rooms": [{"roomId": ROOM_PK, "level": "CONTROL"}, {"roomId": ROOM_PN, "level": "NONE"}],
               "devices": [{"deviceId": "ac-pn", "level": "VIEW"}]}


def _build(tmp_path):
    sent: list[str] = []      # thiết bị / kịch bản backend thật sự nhận lệnh

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/internal/devices" and request.method == "GET":
            return httpx.Response(200, json=DEVICES)
        if path == "/internal/scenes" and request.method == "GET":
            return httpx.Response(200, json=SCENES)
        if path.startswith("/internal/devices/") and path.endswith("/actions"):
            sent.append(path.split("/")[3])
            return httpx.Response(200, json={"code": 1000, "result": {"success": True, "status": "SUCCESS"}})
        if path.startswith("/internal/scenes/") and request.method == "POST":
            sid = path.split("/")[3]
            sent.append(sid)
            return httpx.Response(200, json={"code": 1000, "result": {
                "sceneId": sid, "sceneName": sid, "mode": "ACTIVATE", "status": "SUCCESS", "success": True,
                "totalDevices": 2, "executedCount": 2}})
        return httpx.Response(404, json={"message": "Not found"})

    client = httpx.Client(base_url="http://localhost:8080", transport=httpx.MockTransport(handler))
    with patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"}):
        dd = DeviceDirectory(DeviceDirectoryConfig(base_url="http://localhost:8080"), http_client=client)
        dd.refresh(home_id="h-1")
        sd = SceneDirectory(SceneDirectoryConfig(base_url="http://localhost:8080"), http_client=client)
        sd.refresh(home_id="h-1")
    mapper = IntentMapper(IntentConfig(min_confidence=68.0))
    mapper.load_intents(REAL_INTENTS_PATH)
    p = VoicePipeline(
        audio_gate=AudioGate(AudioGateConfig()), stt=MagicMock(spec=SpeechToText),
        device_directory=dd, scene_directory=sd, intent_mapper=mapper,
        dispatcher=Dispatcher(DispatchConfig(base_url="http://localhost:8080"), http_client=client),
        dialogue_state=DialogueState(ttl_seconds=45), home_id="h-1",
    )
    p.voice_access = VoiceAccessStore(tmp_path / "voice_access.json")
    p.voice_access.set("Việt", VIET_ACCESS)
    return p, sent


@pytest.fixture
def env():
    with patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"}):
        yield


# ---------------- store / quy tắc mức quyền ----------------

def test_level_rules_match_account_editor():
    e = normalize(VIET_ACCESS)
    assert level_of(e, "l-pk", ROOM_PK) == "CONTROL"      # theo phòng
    assert level_of(e, "l-pn", ROOM_PN) == "NONE"
    assert level_of(e, "ac-pn", ROOM_PN) == "VIEW"        # mức riêng của thiết bị thắng mức phòng
    assert level_of(e, "x", "") == "NONE"                 # thiết bị không phòng, không mức riêng
    assert level_of(None, "l-pn", ROOM_PN) == "CONTROL"   # chưa phân quyền = toàn quyền
    assert level_of(normalize({"scope": "ALL"}), "l-pn", ROOM_PN) == "CONTROL"


def test_normalize_rejects_bad_payload():
    with pytest.raises(ValueError):
        normalize({"scope": "SOME"})
    with pytest.raises(ValueError):
        normalize({"scope": "CUSTOM", "rooms": [{"roomId": "r", "level": "ADMIN"}]})
    with pytest.raises(ValueError):
        normalize({"scope": "CUSTOM", "devices": [{"deviceId": "", "level": "VIEW"}]})


def test_store_persists_and_all_scope_clears(tmp_path):
    s = VoiceAccessStore(tmp_path / "a.json")
    s.set("Việt", VIET_ACCESS)
    assert VoiceAccessStore(tmp_path / "a.json").level("Việt", "l-pn", ROOM_PN) == "NONE"   # đọc lại từ file
    s.set("Việt", {"scope": "ALL"})
    assert s.get("Việt") is None
    assert json.loads((tmp_path / "a.json").read_text(encoding="utf-8")) == {}
    s.set("Việt", VIET_ACCESS)
    s.remove("Việt")
    assert s.level("Việt", "l-pn", ROOM_PN) == "CONTROL"
    assert s.level(None, "l-pn", ROOM_PN) == "CONTROL"


def test_store_sees_changes_written_by_other_process(tmp_path):
    reader, writer = VoiceAccessStore(tmp_path / "a.json"), VoiceAccessStore(tmp_path / "a.json")
    assert reader.level("Việt", "l-pn", ROOM_PN) == "CONTROL"
    writer.set("Việt", VIET_ACCESS)
    os.utime(tmp_path / "a.json", (1, 1))          # đảm bảo mtime khác lần đọc trước
    assert reader.level("Việt", "l-pn", ROOM_PN) == "NONE"


# ---------------- pipeline: điều khiển ----------------

def test_viet_controls_own_device(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("bật đèn phòng khách", speaker="Việt")
    assert r.success is True
    assert sent == ["l-pk"]


def test_viet_denied_other_room_and_backend_not_called(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("tắt đèn phòng ngủ", speaker="Việt")
    assert r.success is False
    assert r.error_code == "ACCESS_DENIED"
    assert "không có quyền" in r.message.lower()
    assert sent == []                                  # lệnh không hề được gửi tới thiết bị


def test_view_level_cannot_control(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("tắt điều hòa phòng ngủ", speaker="Việt")
    assert r.error_code == "ACCESS_DENIED"
    assert sent == []


def test_owner_voice_without_rules_controls_everything(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("tắt đèn phòng ngủ", speaker="Đức")
    assert r.success is True
    assert sent == ["l-pn"]


def test_no_speaker_keeps_old_behaviour(tmp_path, env):
    """Lệnh từ nút trên web (không có giọng) không bị áp phân quyền giọng."""
    p, sent = _build(tmp_path)
    assert p.process_text("tắt đèn phòng ngủ").success is True
    assert sent == ["l-pn"]


def test_all_lights_only_hits_permitted_ones(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("tắt tất cả đèn", speaker="Việt")
    assert sent == ["l-pk"]                            # đèn phòng ngủ bị bỏ qua
    assert r.dispatch_result.successful_count == 1
    assert any(x.error_code == "ACCESS_DENIED" and x.device_id == "l-pn" for x in r.dispatch_result.results)


def test_compound_command_mixed(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("bật quạt phòng khách và tắt đèn phòng ngủ", speaker="Việt")
    assert sent == ["f-pk"]
    assert "không có quyền" in r.message.lower()


def test_speaker_context_does_not_leak(tmp_path, env):
    p, sent = _build(tmp_path)
    p.process_text("tắt đèn phòng ngủ", speaker="Việt")
    assert voice_access.current_speaker.get() is None
    assert p.process_text("tắt đèn phòng ngủ").success is True


# ---------------- pipeline: hỏi trạng thái ----------------

def test_status_query_view_allowed(tmp_path, env):
    p, _ = _build(tmp_path)
    r = p.process_text("điều hòa phòng ngủ đang bật hay tắt", speaker="Việt")
    assert r.error_code != "ACCESS_DENIED", r.message
    assert r.success is True


def test_status_query_none_denied(tmp_path, env):
    p, _ = _build(tmp_path)
    r = p.process_text("đèn phòng ngủ đang bật hay tắt", speaker="Việt")
    assert r.error_code == "ACCESS_DENIED", r.message
    assert "không có quyền xem" in r.message


# ---------------- pipeline: kịch bản và hẹn giờ ----------------

def test_scene_allowed_when_all_devices_permitted(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("bật kịch bản tiếp khách", speaker="Việt")
    assert r.success is True, r.message
    assert sent == ["sc-pk"]


def test_scene_denied_when_any_device_not_permitted(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("bật kịch bản đi ngủ", speaker="Việt")
    assert r.error_code == "ACCESS_DENIED", r.message
    assert "kịch bản" in r.message
    assert sent == []


def test_timer_denied_at_creation(tmp_path, env):
    p, sent = _build(tmp_path)
    r = p.process_text("sau 10 phút tắt đèn phòng ngủ", speaker="Việt")
    assert r.error_code == "ACCESS_DENIED", r.message
    assert p.timer_manager.list_timers("h-1") == []
    assert sent == []


def test_timer_callback_keeps_speaker(tmp_path, env):
    """Hẹn giờ hợp lệ: lúc chạy vẫn mang giọng Việt (đổi quyền sau đó vẫn bị chặn)."""
    p, sent = _build(tmp_path)
    captured = {}

    def fake_schedule(**kw):
        captured.update(kw)
        return MagicMock()

    p.timer_manager.schedule = fake_schedule
    r = p.process_text("sau 10 phút tắt đèn phòng khách", speaker="Việt")
    assert r.success is True, r.message
    p.voice_access.set("Việt", {"scope": "CUSTOM", "rooms": [{"roomId": ROOM_PK, "level": "NONE"}]})
    res = captured["callback"]()
    assert res.error_code == "ACCESS_DENIED"
    assert sent == []
