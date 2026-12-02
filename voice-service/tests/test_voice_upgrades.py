"""
Tests cho các nâng cấp Voice AI:
1. TTS Semantic RAM Audio Fallback (không bao giờ im lặng khi thiết bị offline/lỗi hoặc Edge-TTS timeout).
2. Guardrails chống đoán bừa Intent cho câu vô nghĩa, thiết bị lạ, nhiễu.
3. Điều khiển Kịch bản (Scenes) theo số thứ tự, theo tên, tắt kịch bản, ngữ cảnh 45s.
4. Xử lý xung đột kịch bản: trùng trạng thái, ghi đè kịch bản cũ, xung đột nội bộ, và lệnh kép (Specific Overrides General).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from app.audio_gate import AudioGate, AudioGateConfig
from app.device_directory import DeviceDirectory, DeviceDirectoryConfig
from app.dialogue_state import DialogueState
from app.dispatcher import DispatchConfig, Dispatcher, SceneDispatchResult
from app.intent import IntentConfig, IntentMapper
from app.pipeline import VoicePipeline
from app.scene_directory import SceneDirectory, SceneDirectoryConfig
from app.stt import SpeechToText
from app.tts_manager import TTSManager


REAL_INTENTS_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "intents_vi.json")


class TestTTSSemanticFallback:
    def test_semantic_ram_fallback_hits_cached_error_audio(self, tmp_path: Path):
        mgr = TTSManager(cache_dir=tmp_path / "cache", bundled_dir=tmp_path / "bundled")
        offline_mp3 = b"\xff\xf3\x64\xc4offline-hoaimy"
        unknown_mp3 = b"\xff\xf3\x64\xc4unknown-hoaimy"
        denied_mp3 = b"\xff\xf3\x64\xc4denied-hoaimy"

        mgr.save_to_cache("Thiết bị hiện đang ngoại tuyến hoặc chưa kết nối.", mgr.default_voice, offline_mp3)
        mgr.save_to_cache("Tôi không hiểu yêu cầu này. Bạn vui lòng nói lại nhé.", mgr.default_voice, unknown_mp3)
        mgr.save_to_cache("Bạn không có quyền điều khiển thiết bị này.", mgr.default_voice, denied_mp3)

        assert mgr.get_fallback_cached_audio(error_code="DEVICE_OFFLINE", message="Đèn chiếu TV hiện đang ngoại tuyến.") == offline_mp3
        assert mgr.get_fallback_cached_audio(error_code="INTENT_NOT_FOUND", message="Không hiểu") == unknown_mp3
        assert mgr.get_fallback_cached_audio(error_code="ACCESS_DENIED", message="Không có quyền") == denied_mp3


class TestStrictIntentGuardrails:
    @pytest.fixture
    def real_mapper(self):
        m = IntentMapper(IntentConfig(min_confidence=68.0))
        m.load_intents(REAL_INTENTS_PATH)
        return m

    @pytest.mark.parametrize("nonsense", [
        "alo alo 1 2 3",
        "hôm nay ăn gì",
        "xin chào bạn khỏe không",
        "trời hôm nay đẹp quá",
        "bật tủ lạnh",
        "tắt máy giặt",
        "mở nhạc lên đi",
        "đóng cuốn sách",
        "bật cái máy bay lên",
        "tắt cái gì đó không biết",
        "cảm ơn nhé",
        "ok được rồi",
        "mấy giờ rồi",
        "bật máy xay",
        "tắt điện thoại đi",
    ])
    def test_nonsense_and_unsupported_commands_return_none(self, real_mapper, nonsense):
        res = real_mapper.map(nonsense)
        assert res is None, f"Should reject '{nonsense}', but mapped to {res}"

    @pytest.mark.parametrize("phrase,expected_action,expected_query", [
        ("bật kịch bản 1", "ACTIVATE_SCENE", "1"),
        ("chạy kịch bản số 2", "ACTIVATE_SCENE", "2"),
        ("bật kịch bản một", "ACTIVATE_SCENE", "1"),
        ("bật kết bạn một", "ACTIVATE_SCENE", "1"),
        ("bật kết bạn chào buổi sáng", "ACTIVATE_SCENE", "chào buổi sáng"),
        ("bật kích bản thứ hai", "ACTIVATE_SCENE", "2"),
        ("bật kịch bảng 1", "ACTIVATE_SCENE", "1"),
        ("bật kịch bản chào buổi sáng", "ACTIVATE_SCENE", "chào buổi sáng"),
        ("kích hoạt kịch bản xem phim", "ACTIVATE_SCENE", "xem phim"),
        ("tắt kịch bản nghỉ trưa", "DEACTIVATE_SCENE", "nghỉ trưa"),
        ("tắt kết bạn nghỉ trưa", "DEACTIVATE_SCENE", "nghỉ trưa"),
        ("dừng kịch bản 1", "DEACTIVATE_SCENE", "1"),
        ("hủy kịch bản đi ngủ", "DEACTIVATE_SCENE", "đi ngủ"),
    ])
    def test_scene_intents_parsed_accurately(self, real_mapper, phrase, expected_action, expected_query):
        res = real_mapper.map(phrase)
        assert res is not None, f"Failed to map scene command: {phrase}"
        assert res.device_type == "scene"
        assert res.action == expected_action
        assert res.scene_query == expected_query


class TestScenePipelineAndConflicts:
    @staticmethod
    def _build_pipeline_with_scenes(scene_exec_override=None):
        devices = [
            {"id": "l-pk-1", "name": "Đèn phòng khách", "deviceType": "LIGHT", "roomName": "Phòng khách", "homeId": "h-1"},
            {"id": "l-ms-1", "name": "Đèn ngủ master", "deviceType": "LIGHT", "roomName": "Phòng ngủ master", "homeId": "h-1"},
        ]
        scenes = [
            {"id": "sc-1", "homeId": "h-1", "name": "Chào buổi sáng", "enabled": True, "index": 1, "actions": []},
            {"id": "sc-2", "homeId": "h-1", "name": "Nghỉ trưa", "enabled": True, "index": 2, "actions": []},
            {"id": "sc-3", "homeId": "h-1", "name": "Đi ngủ", "enabled": True, "index": 3, "actions": []},
        ]
        call_order: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/internal/devices" and request.method == "GET":
                return httpx.Response(200, json=devices)
            if path == "/internal/scenes" and request.method == "GET":
                return httpx.Response(200, json=scenes)
            if path.startswith("/internal/scenes/") and request.method == "POST":
                call_order.append(path)
                if scene_exec_override:
                    return scene_exec_override(path)
                sid = path.split("/")[3]
                mode = "DEACTIVATE" if path.endswith("/deactivate") else "ACTIVATE"
                sname = next((s["name"] for s in scenes if s["id"] == sid), "Unknown")
                return httpx.Response(200, json={
                    "code": 1000,
                    "result": {
                        "sceneId": sid,
                        "sceneName": sname,
                        "mode": mode,
                        "status": "SUCCESS",
                        "success": True,
                        "totalDevices": 2,
                        "executedCount": 2,
                        "alreadyInStateCount": 0,
                        "conflictResolvedCount": 0,
                        "overriddenCount": 0,
                        "offlineCount": 0,
                        "failedCount": 0,
                    },
                })
            if path.startswith("/internal/devices/") and path.endswith("/actions") and request.method == "POST":
                call_order.append(path)
                return httpx.Response(200, json={"code": 1000, "result": {"success": True, "status": "SUCCESS"}})
            return httpx.Response(404, json={"message": "Not found"})

        client = httpx.Client(base_url="http://localhost:8080", transport=httpx.MockTransport(handler))
        dd = DeviceDirectory(DeviceDirectoryConfig(base_url="http://localhost:8080"), http_client=client)
        dd.refresh(home_id="h-1")
        sd = SceneDirectory(SceneDirectoryConfig(base_url="http://localhost:8080"), http_client=client)
        sd.refresh(home_id="h-1")

        mapper = IntentMapper(IntentConfig(min_confidence=68.0))
        mapper.load_intents(REAL_INTENTS_PATH)

        pipeline = VoicePipeline(
            audio_gate=AudioGate(AudioGateConfig()),
            stt=MagicMock(spec=SpeechToText),
            device_directory=dd,
            scene_directory=sd,
            intent_mapper=mapper,
            dispatcher=Dispatcher(DispatchConfig(base_url="http://localhost:8080"), http_client=client),
            dialogue_state=DialogueState(ttl_seconds=45),
            home_id="h-1",
        )
        return pipeline, call_order

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_activate_by_index_and_name_and_45s_context_deactivate(self):
        p, calls = self._build_pipeline_with_scenes()

        # 1. Bật theo số thứ tự: kịch bản 1 -> Chào buổi sáng (sc-1)
        r1 = p.process_text("bật kịch bản 1")
        assert r1.success is True
        assert "Chào buổi sáng" in r1.message
        assert calls[-1] == "/internal/scenes/sc-1/execute"

        # 2. Bật theo tên: Nghỉ trưa (sc-2)
        r2 = p.process_text("bật kịch bản nghỉ trưa")
        assert r2.success is True
        assert "Nghỉ trưa" in r2.message
        assert calls[-1] == "/internal/scenes/sc-2/execute"

        # 3. Ngữ cảnh 45s: 'tắt đi' phải tắt kịch bản Nghỉ trưa (sc-2)
        r3 = p.process_text("tắt đi")
        assert r3.success is True
        assert "Nghỉ trưa" in r3.message
        assert calls[-1] == "/internal/scenes/sc-2/deactivate"

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_compound_scene_and_specific_device_runs_scene_first_then_device(self):
        """Lệnh kép 'bật đèn phòng khách và bật kịch bản đi ngủ' phải chạy kịch bản TRƯỚC, thiết bị cụ thể SAU."""
        p, calls = self._build_pipeline_with_scenes()

        res = p.process_text("bật đèn phòng khách và bật kịch bản đi ngủ")
        assert res.success is True
        assert len(res.sub_results) == 2
        # Quy tắc Specific Overrides General: kịch bản Đi ngủ (sc-3) chạy trước, đèn phòng khách (l-pk-1) chạy sau!
        assert calls == [
            "/internal/scenes/sc-3/execute",
            "/internal/devices/l-pk-1/actions",
        ]

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_nonsense_command_returns_polite_cached_message(self):
        p, calls = self._build_pipeline_with_scenes()

        res = p.process_text("hôm nay trời mưa quá ăn gì bây giờ")
        assert res.success is False
        assert res.error_code == "INTENT_NOT_FOUND"
        assert res.message == "Tôi không hiểu yêu cầu này. Bạn vui lòng nói lại nhé."
        assert calls == []

    def test_scene_summary_messages_for_conflict_and_overlap_scenarios(self):
        # 1. Trùng trạng thái 100%
        r_same = SceneDispatchResult(
            scene_id="1", scene_name="Chào buổi sáng", mode="ACTIVATE",
            success=True, status="ALREADY_IN_STATE", total_devices=3, already_in_state_count=3,
        )
        assert "đúng trạng thái" in r_same.summary_message().lower()

        # 2. Ghi đè kịch bản cũ + 1 thiết bị đã đúng trạng thái + 1 xung đột nội bộ
        r_override = SceneDispatchResult(
            scene_id="3", scene_name="Đi ngủ", mode="ACTIVATE",
            success=True, status="SUCCESS", total_devices=3,
            executed_count=2, already_in_state_count=1,
            conflict_resolved_count=1, overridden_count=2, overridden_scene_name="Chào buổi sáng",
        )
        msg = r_override.summary_message()
        assert "Chào buổi sáng" in msg and "Đi ngủ" in msg
        assert "điều chỉnh 2 thiết bị" in msg
        assert "ưu tiên trạng thái sau cùng" in msg

        # 3. Một phần thiết bị ngoại tuyến
        r_partial = SceneDispatchResult(
            scene_id="1", scene_name="Chào buổi sáng", mode="ACTIVATE",
            success=True, status="PARTIAL", total_devices=4,
            executed_count=3, offline_count=1,
        )
        assert "3 thiết bị" in r_partial.summary_message()
        assert "1 thiết bị đang ngoại tuyến" in r_partial.summary_message()


class TestNaturalConversationalAndAntiHallucinationAudit:
    """Bộ kiểm thử toàn diện khóa chặt 7 lỗi ngớ ngẩn đã phát hiện + NLU đời thường + transcript polishing."""

    @pytest.fixture
    def real_mapper(self):
        m = IntentMapper(IntentConfig(min_confidence=68.0))
        m.load_intents(REAL_INTENTS_PATH)
        return m

    def test_polish_transcript_fixes_stt_misrecognitions(self):
        from app.text_normalize import polish_transcript

        assert polish_transcript("bật kết bạn Chào buổi sáng 1") == "bật kịch bản Chào buổi sáng 1"
        assert polish_transcript("tắt kết bạn nghỉ trưa") == "tắt kịch bản nghỉ trưa"
        assert polish_transcript("bật kịch bảng 1") == "bật kịch bản 1"
        assert polish_transcript("bật đèn phòng ngủ mắt tơ") == "bật đèn phòng ngủ master"
        assert polish_transcript("tắc đèn chiếu tivi") == "tắt đèn chiếu tivi"
        assert polish_transcript("mở cửa cuống") == "mở cửa cuốn"
        assert polish_transcript("bật đèn lét phòng khách") == "bật đèn LED phòng khách"
        # Câu xã giao có chữ "kết bạn" KHÔNG đứng sau động từ bật/tắt phải giữ nguyên
        assert polish_transcript("kết bạn với tôi đi") == "kết bạn với tôi đi"

    @pytest.mark.parametrize("phrase,expected_scene", [
        ("tôi muốn đi ngủ", "Đi ngủ"),
        ("chúc ngủ ngon", "Đi ngủ"),
        ("đi ngủ thôi", "Đi ngủ"),
        ("buồn ngủ quá", "Đi ngủ"),
        ("chào buổi sáng", "Chào buổi sáng"),
        ("sáng rồi", "Chào buổi sáng"),
        ("tôi muốn nghỉ trưa", "Nghỉ trưa"),
        ("tôi muốn xem phim", "Xem phim"),
        ("tôi về nhà rồi", "Về nhà"),
        ("tôi đi ra ngoài", "Ra ngoài"),
        ("đi làm đây", "Ra ngoài"),
    ])
    def test_natural_conversational_triggers_map_to_scene_never_to_wrong_device(self, real_mapper, phrase, expected_scene):
        res = real_mapper.map(phrase)
        assert res is not None, f"Expected scene trigger for '{phrase}'"
        assert res.device_type == "scene", f"'{phrase}' wrongly mapped to {res.device_type} ({res.matched_pattern})"
        assert res.action == "ACTIVATE_SCENE"
        assert res.scene_query == expected_scene

    @pytest.mark.parametrize("phrase,expected_action,expected_type", [
        ("lạnh quá", "INCREASE_TEMPERATURE", "air_conditioner"),
        ("phòng ngủ lạnh quá", "INCREASE_TEMPERATURE", "air_conditioner"),
        ("nóng quá", "DECREASE_TEMPERATURE", "air_conditioner"),
        ("phòng khách nóng quá", "DECREASE_TEMPERATURE", "air_conditioner"),
        ("tối quá", "TURN_ON", "light"),
        ("phòng khách tối quá", "TURN_ON", "light"),
        ("đèn sáng quá", "DECREASE_BRIGHTNESS", "light"),
        ("chói quá", "DECREASE_BRIGHTNESS", "light"),
        ("quạt mạnh quá", "TURN_OFF", "fan"),
    ])
    def test_implicit_comfort_intents_never_invert_direction(self, real_mapper, phrase, expected_action, expected_type):
        res = real_mapper.map(phrase)
        assert res is not None, f"Failed comfort intent for '{phrase}'"
        assert res.action == expected_action
        assert res.device_type == expected_type

    @pytest.mark.parametrize("nonsense", [
        "kết bạn với tôi đi",
        "tôi đi ăn cơm",
        "tôi đi chợ",
        "tôi đi học rồi",
        "tôi về quê",
        "hôm nay trời đẹp quá",
        "món này ngon quá",
        "bài này hay quá",
        "xin chào trợ lý",
        "alo có ai ở đó không",
    ])
    def test_pronoun_toi_and_social_phrases_never_hallucinate(self, real_mapper, nonsense):
        res = real_mapper.map(nonsense)
        assert res is None, f"Hallucinated on '{nonsense}' -> {res}"

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_natural_sleep_prioritizes_enabled_scene_and_list_scenes_works(self):
        devices = [
            {"id": "l-1", "name": "Đèn ngủ master", "deviceType": "LIGHT", "roomName": "Phòng ngủ master", "homeId": "h-1"},
            {"id": "l-2", "name": "Đèn ngủ", "deviceType": "LIGHT", "roomName": "Phòng ngủ của con", "homeId": "h-1"},
        ]
        # Mô phỏng đúng DB thực tế: "Chúc ngủ ngon" đang disabled, "Đi ngủ" đang enabled!
        scenes = [
            {"id": "sc-1", "homeId": "h-1", "name": "Chúc ngủ ngon", "enabled": False, "index": 1, "actions": []},
            {"id": "sc-2", "homeId": "h-1", "name": "Đi ngủ", "enabled": True, "index": 2, "actions": []},
            {"id": "sc-3", "homeId": "h-1", "name": "Chào buổi sáng", "enabled": False, "index": 3, "actions": []},
            {"id": "sc-4", "homeId": "h-1", "name": "Chào buổi sáng 1", "enabled": True, "index": 4, "actions": []},
        ]
        called_paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/internal/devices":
                return httpx.Response(200, json=devices)
            if path == "/internal/scenes":
                return httpx.Response(200, json=scenes)
            if path.startswith("/internal/scenes/"):
                called_paths.append(path)
                sid = path.split("/")[3]
                sname = next(s["name"] for s in scenes if s["id"] == sid)
                return httpx.Response(200, json={
                    "code": 1000,
                    "result": {
                        "sceneId": sid, "sceneName": sname, "mode": "ACTIVATE",
                        "status": "SUCCESS", "success": True, "totalDevices": 2, "executedCount": 2,
                    },
                })
            return httpx.Response(404)

        client = httpx.Client(base_url="http://localhost:8080", transport=httpx.MockTransport(handler))
        dd = DeviceDirectory(DeviceDirectoryConfig(base_url="http://localhost:8080"), http_client=client)
        dd.refresh(home_id="h-1")
        sd = SceneDirectory(SceneDirectoryConfig(base_url="http://localhost:8080"), http_client=client)
        sd.refresh(home_id="h-1")
        mapper = IntentMapper(IntentConfig(min_confidence=68.0))
        mapper.load_intents(REAL_INTENTS_PATH)

        p = VoicePipeline(
            audio_gate=AudioGate(AudioGateConfig()),
            stt=MagicMock(spec=SpeechToText),
            device_directory=dd,
            scene_directory=sd,
            intent_mapper=mapper,
            dispatcher=Dispatcher(DispatchConfig(base_url="http://localhost:8080"), http_client=client),
            dialogue_state=DialogueState(ttl_seconds=45),
            home_id="h-1",
        )

        # 1. "Tôi muốn đi ngủ" -> phải bật kịch bản Đi ngủ (sc-2 đang enabled), KHÔNG được báo "Nhà có 2 đèn ngủ"!
        r1 = p.process_text("Tôi muốn đi ngủ")
        assert r1.success is True
        assert "Đi ngủ" in r1.message
        assert called_paths[-1] == "/internal/scenes/sc-2/execute"

        # 2. "bật kết bạn Chào buổi sáng 1" -> transcript trả về được sửa thành "bật kịch bản Chào buổi sáng 1"!
        r2 = p.process_text("bật kết bạn Chào buổi sáng 1")
        assert r2.success is True
        assert r2.transcript == "bật kịch bản Chào buổi sáng 1"
        assert called_paths[-1] == "/internal/scenes/sc-4/execute"

        # 3. "nhà có những kịch bản nào" -> liệt kê danh sách kịch bản đang bật
        r3 = p.process_text("nhà có những kịch bản nào")
        assert r3.success is True
        assert "Đi ngủ" in r3.message and "Chào buổi sáng 1" in r3.message

        # 4. "tôi về nhà rồi" (nhà chưa có kịch bản Về nhà) -> báo chưa có kịch bản Về nhà, không đoán bừa!
        r4 = p.process_text("tôi về nhà rồi")
        assert r4.success is False
        assert r4.error_code == "SCENE_NOT_FOUND"
        assert "chưa có kịch bản Về nhà" in r4.message

        # 5. "hủy lệnh" -> xóa ngữ cảnh và phản hồi thân thiện
        r5 = p.process_text("hủy lệnh")
        assert r5.success is True
        assert "hủy" in r5.message.lower()

        # 6. Lệnh có từ đệm lịch sự tiếng Việt: "Bật cho tôi cái đi ngủ đi", "bật dùm cái kịch bản đi ngủ"
        r6 = p.process_text("Bật cho tôi cái đi ngủ đi")
        assert r6.success is True
        assert "Đi ngủ" in r6.message
        assert called_paths[-1] == "/internal/scenes/sc-2/execute"

        r7 = p.process_text("bật dùm cái kịch bản đi ngủ")
        assert r7.success is True
        assert "Đi ngủ" in r7.message

        # 7. Idempotency: polish_transcript chạy nhiều lần trên "bật kịch bản chào buổi sáng" không bao giờ thêm chữ n
        from app.text_normalize import polish_transcript
        s = "bật kịch bản chào buổi sáng"
        assert polish_transcript(polish_transcript(s)) == s

    def test_polite_fillers_on_device_commands(self, real_mapper):
        r1 = real_mapper.map("bật dùm tôi cái đèn phòng khách")
        assert r1 is not None and r1.action == "TURN_ON" and r1.device_type == "light" and r1.room == "phòng khách"

        r2 = real_mapper.map("tắt hộ anh cái điều hòa phòng ngủ")
        assert r2 is not None and r2.action == "TURN_OFF" and r2.device_type == "air_conditioner" and r2.room == "phòng ngủ"

        r3 = real_mapper.map("mở giúp mình cái cổng đi")
        assert r3 is not None and r3.action == "OPEN" and r3.device_type == "gate"

    @pytest.mark.parametrize("phrase,expected_action", [
        ("nhà hiện tại có mấy kịch bản", "LIST_SCENES"),
        ("nhà có bao nhiêu kịch bản", "LIST_SCENES"),
        ("kể tên các kịch bản trong nhà", "LIST_SCENES"),
        ("nhà mình hiện có mấy phòng", "LIST_ROOMS"),
        ("nhà có bao nhiêu thiết bị", "LIST_DEVICES"),
        ("phòng khách có mấy thiết bị", "LIST_DEVICES"),
    ])
    def test_flexible_discovery_queries(self, real_mapper, phrase, expected_action):
        res = real_mapper.map(phrase)
        assert res is not None, f"Failed to map discovery query: '{phrase}'"
        assert res.device_type == "system"
        assert res.action == expected_action

    def test_mode_phrase_asr_typo_and_no_device_type_unknown_leak(self, real_mapper):
        # Ảnh 2: Web Speech nghe nhầm "chào" thành "cho" -> "bật chế độ cho buổi sáng"
        custom_scenes = ["Chào buổi sáng", "Chào buổi sáng 1", "Đi ngủ", "Buổi tối xem phim"]
        r1 = real_mapper.map("bật chế độ cho buổi sáng", custom_scenes=custom_scenes)
        assert r1 is not None
        assert r1.device_type == "scene"
        assert r1.action == "ACTIVATE_SCENE"
        assert r1.scene_query == "Chào buổi sáng"

        # Không tồn tại chế độ/kịch bản nào trùng -> phải trả về None (INTENT_NOT_FOUND),
        # tuyệt đối KHÔNG rơi sang device_type=None ("Không xác định được loại thiết bị.")
        r2 = real_mapper.map("bật chế độ linh tinh không tồn tại", custom_scenes=custom_scenes)
        assert r2 is None or r2.device_type is not None

    def test_conversational_lead_in_stripping_and_negation_guard(self, real_mapper):
        custom_scenes = ["Chào buổi sáng", "Đi ngủ"]
        # Ảnh 3: Câu mở đầu "Trời sáng rồi" trước mệnh lệnh kịch bản
        r1 = real_mapper.map("Trời sáng rồi bật cho tôi kịch bản buổi sáng đi", custom_scenes=custom_scenes)
        assert r1 is not None
        assert r1.device_type == "scene"
        assert r1.action == "ACTIVATE_SCENE"
        assert r1.scene_query in ("buổi sáng", "Chào buổi sáng")

        # Câu mở đầu "Hesta ơi", "Tối rồi" trước lệnh thiết bị
        r2 = real_mapper.map("Hesta ơi bật đèn phòng khách đi")
        assert r2 is not None and r2.action == "TURN_ON" and r2.device_type == "light" and r2.room == "phòng khách"

        r3 = real_mapper.map("Tối rồi tắt điều hòa phòng ngủ giúp mình")
        assert r3 is not None and r3.action == "TURN_OFF" and r3.device_type == "air_conditioner" and r3.room == "phòng ngủ"

        # Câu phủ định KHÔNG được cắt bỏ "đừng có" để biến thành lệnh bật!
        r4 = real_mapper.map("đừng có bật đèn")
        assert r4 is None or r4.action != "TURN_ON"

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_three_screenshot_bugs_end_to_end_pipeline(self):
        p, calls = TestScenePipelineAndConflicts._build_pipeline_with_scenes()

        # Screenshot 1: "nhà hiện tại có mấy kịch bản"
        r1 = p.process_text("nhà hiện tại có mấy kịch bản")
        assert r1.success is True
        assert "Chào buổi sáng" in r1.message and "Đi ngủ" in r1.message

        # Screenshot 2: "bật chế độ cho buổi sáng"
        r2 = p.process_text("bật chế độ cho buổi sáng")
        assert r2.success is True
        assert "Chào buổi sáng" in r2.message
        assert calls[-1] == "/internal/scenes/sc-1/execute"

        # Screenshot 3: "Trời sáng rồi bật cho tôi kịch bản buổi sáng đi"
        r3 = p.process_text("Trời sáng rồi bật cho tôi kịch bản buổi sáng đi")
        assert r3.success is True
        assert "Chào buổi sáng" in r3.message
        assert calls[-1] == "/internal/scenes/sc-1/execute"

        # Bonus: "phòng khách có mấy thiết bị"
        r4 = p.process_text("phòng khách có mấy thiết bị")
        assert r4.success is True
        assert "Đèn phòng khách" in r4.message

    def test_wide_audit_bug_regressions(self, real_mapper):
        # Bug 1: "bật đèn led màu đỏ" không được khớp nhầm sang mood "Đọc sách" ("do" in "doc sach")
        dd = DeviceDirectory(DeviceDirectoryConfig())
        mode_red = dd.find_light_mode("đỏ")
        assert mode_red is not None and mode_red["name"] == "đỏ" and mode_red["r"] == 255 and mode_red["g"] == 0

        # Bug 2: "tăng nhiệt độ điều hòa lên 2 độ" phải là INCREASE_TEMPERATURE(amount=2), KHÔNG phải SET_TEMPERATURE(2°C)
        r_ac = real_mapper.map("tăng nhiệt độ điều hòa lên 2 độ")
        assert r_ac is not None
        assert r_ac.action == "INCREASE_TEMPERATURE"
        assert r_ac.parameters.get("amount") == 2
        assert "temperature" not in r_ac.parameters

        # Bug 3: Scene tên ngắn ("bep", "nhà") không được cướp lệnh thiết bị/câu ngoài phạm vi
        short_scenes = ["nhà", "bep", "Chào buổi sáng", "Đi ngủ"]
        r_all = real_mapper.map("bật tất cả thiết bị phòng bếp", custom_rooms=["Phòng bếp"], custom_scenes=short_scenes)
        assert r_all is not None and r_all.device_type == "all" and r_all.room == "Phòng bếp"
        assert real_mapper.map("mở nhạc lên đi", custom_scenes=short_scenes) is None

        # Bug 4: Bilingual room aliases (bếp -> Phòng bếp, sân vườn -> Garden, nhà xe/gara -> Garage)
        r_bep = real_mapper.map("tắt đèn bếp", custom_rooms=["Phòng bếp", "Phòng ngủ master"])
        assert r_bep is not None and r_bep.room == "Phòng bếp"
        r_garden = real_mapper.map("bật bơm nước sân vườn", custom_rooms=["Garden", "Garage"])
        assert r_garden is not None and r_garden.room == "Garden" and r_garden.device_type == "water_pump"
        r_gara = real_mapper.map("bật đèn nhà xe", custom_rooms=["Garden", "Garage"])
        assert r_gara is not None and r_gara.room == "Garage" and r_gara.device_type == "light"

        # Bug 5: 45s follow-up parameter commands (temperature & color)
        r_t1 = real_mapper.map("đặt 24 độ")
        assert r_t1 is not None and r_t1.action == "SET_TEMPERATURE" and r_t1.parameters == {"temperature": 24}
        r_t2 = real_mapper.map("tăng thêm 2 độ")
        assert r_t2 is not None and r_t2.action == "INCREASE_TEMPERATURE" and r_t2.parameters == {"amount": 2}
        r_t3 = real_mapper.map("giảm đi 1 độ")
        assert r_t3 is not None and r_t3.action == "DECREASE_TEMPERATURE" and r_t3.parameters == {"amount": 1}
        r_col = real_mapper.map("đổi sang màu xanh dương")
        assert r_col is not None and r_col.action == "SET_COLOR" and r_col.device_type == "led_rgb" and r_col.parameters["b"] == 255

        # Bug 12: Số ghép tiếng Việt (11-99) không bị cắt mất hàng đơn vị
        r_26 = real_mapper.map("mở điều hòa hai mươi sáu độ")
        assert r_26 is not None and r_26.action == "SET_TEMPERATURE" and r_26.parameters.get("temperature") == 26
        r_25 = real_mapper.map("đặt máy lạnh hai lăm độ")
        assert r_25 is not None and r_25.action == "SET_TEMPERATURE" and r_25.parameters.get("temperature") == 25

    def test_scene_cache_miss_triggers_on_demand_refresh(self):
        """Khi người dùng vừa tạo kịch bản mới trong khi cache vẫn chứa kịch bản cũ, tự động refresh on-demand."""
        from app.scene_directory import SceneDirectory, SceneDirectoryConfig

        call_count = {"get": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            call_count["get"] += 1
            if call_count["get"] == 1:
                return httpx.Response(200, json=[
                    {"id": "old-morning-id", "name": "Chào buổi sáng", "homeId": "h1", "enabled": True, "index": 1}
                ])
            return httpx.Response(200, json=[
                {"id": "new-morning-id", "name": "Chào buổi sáng", "homeId": "h1", "enabled": True, "index": 1},
                {"id": "new-sleep-id", "name": "Chúc ngủ ngon", "homeId": "h1", "enabled": True, "index": 2},
            ])

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://mock")
        sdir = SceneDirectory(SceneDirectoryConfig(base_url="http://mock"), http_client=client)
        assert sdir.refresh(home_id="h1") is True
        # Giả lập đã qua > 2s kể từ lần refresh trước
        sdir._last_refresh_time -= 5.0

        found = sdir.resolve_scene("Chúc ngủ ngon", home_id="h1")
        assert found is not None
        assert found.scene_id == "new-sleep-id"
        assert call_count["get"] == 2

    def test_scene_404_stale_id_auto_refreshes_and_retries(self, real_mapper):
        """Khi kịch bản bị xóa & tạo lại (scene_id cũ trả 404), pipeline tự refresh cache và gọi lại với scene_id mới."""
        from app.audio_gate import AudioGate
        from app.device_directory import DeviceDirectory
        from app.dialogue_state import DialogueState
        from app.dispatcher import DispatchConfig, Dispatcher
        from app.pipeline import VoicePipeline
        from app.scene_directory import SceneDirectory, SceneDirectoryConfig
        from app.stt import SpeechToText

        state = {"scenes_get": 0, "exec_ids": []}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/internal/scenes" and request.method == "GET":
                state["scenes_get"] += 1
                if state["scenes_get"] == 1:
                    return httpx.Response(200, json=[
                        {"id": "stale-id-1", "name": "Chào buổi sáng", "homeId": "h1", "enabled": True, "index": 1}
                    ])
                return httpx.Response(200, json=[
                    {"id": "fresh-id-2", "name": "Chào buổi sáng", "homeId": "h1", "enabled": True, "index": 1}
                ])
            if request.url.path == "/internal/scenes/stale-id-1/execute":
                state["exec_ids"].append("stale-id-1")
                return httpx.Response(404, json={"message": "Scene not found"})
            if request.url.path == "/internal/scenes/fresh-id-2/execute":
                state["exec_ids"].append("fresh-id-2")
                return httpx.Response(200, json={
                    "code": 1000,
                    "result": {
                        "sceneId": "fresh-id-2",
                        "sceneName": "Chào buổi sáng",
                        "status": "SUCCESS",
                        "totalDevices": 2,
                        "executedCount": 2,
                    },
                })
            return httpx.Response(200, json=[])

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://mock")
        sdir = SceneDirectory(SceneDirectoryConfig(base_url="http://mock"), http_client=client)
        sdir.refresh(home_id="h1")

        pipeline = VoicePipeline(
            audio_gate=AudioGate(),
            stt=SpeechToText(),
            device_directory=DeviceDirectory(http_client=client),
            scene_directory=sdir,
            intent_mapper=real_mapper,
            dispatcher=Dispatcher(DispatchConfig(base_url="http://mock"), http_client=client),
            dialogue_state=DialogueState(),
            home_id="h1",
        )

        res = pipeline.process_text("bật kịch bản chào buổi sáng")
        assert res.success is True
        assert state["exec_ids"] == ["stale-id-1", "fresh-id-2"]
        assert "Chào buổi sáng" in res.message

    @pytest.mark.parametrize(
        "phrase,expected_canonical",
        [
            # Lỗi user báo trực tiếp
            ("tôi buồn ngủ rồi", "Đi ngủ"),
            ("buồn ngủ rồi", "Đi ngủ"),
            ("mình buồn ngủ quá rồi", "Đi ngủ"),
            ("Hesta ơi tôi buồn ngủ rồi", "Đi ngủ"),
            ("khuya rồi đi ngủ thôi", "Đi ngủ"),
            ("trời sáng rồi", "Chào buổi sáng"),
            ("trời đã sáng rồi", "Chào buổi sáng"),
            ("Hesta ơi trời sáng rồi", "Chào buổi sáng"),
            ("ngủ dậy rồi", "Chào buổi sáng"),
            ("chào ngày mới", "Chào buổi sáng"),
            # Các kịch bản mở rộng người dùng có khả năng setup
            ("tôi về nhà rồi", "Về nhà"),
            ("đi làm về rồi", "Về nhà"),
            ("về tới nhà rồi", "Về nhà"),
            ("tôi đi học đây", "Ra ngoài"),
            ("chuẩn bị ra ngoài", "Ra ngoài"),
            ("trời lạnh quá", "Trời lạnh"),
            ("trời lạnh rồi", "Trời lạnh"),
            ("hôm nay trời lạnh quá", "Trời lạnh"),
            ("trời trở lạnh rồi", "Trời lạnh"),
            ("trời nóng quá", "Trời nóng"),
            ("trời oi bức quá", "Trời nóng"),
            ("trời mưa rồi", "Trời mưa"),
            ("trời đang mưa to", "Trời mưa"),
            ("trời tối rồi", "Buổi tối"),
            ("hoàng hôn rồi", "Buổi tối"),
            ("muốn coi phim", "Xem phim"),
            ("làm việc thôi", "Làm việc"),
            ("học bài thôi", "Làm việc"),
            ("cần tập trung", "Làm việc"),
            ("đọc sách thôi", "Thư giãn"),
            ("muốn thư giãn chút", "Thư giãn"),
            ("nhà có khách đến", "Tiếp khách"),
            ("mở tiệc thôi", "Tiếp khách"),
            ("ăn tối thôi", "Ăn tối"),
            ("vào bếp nấu ăn thôi", "Ăn tối"),
            ("buổi tối lãng mạn", "Lãng mạn"),
            ("tôi đi du lịch đây", "An ninh"),
            ("tiết kiệm điện đi", "Tiết kiệm điện"),
        ],
    )
    def test_expanded_natural_scene_triggers(self, real_mapper, phrase, expected_canonical):
        r = real_mapper.map(phrase)
        assert r is not None, f"'{phrase}' không được nhận diện"
        assert r.action == "ACTIVATE_SCENE"
        assert r.device_type == "scene"
        assert r.scene_query == expected_canonical

    def test_comfort_vs_weather_scene_smart_priority(self, real_mapper):
        """'lạnh quá'/'nóng quá' dùng điều hòa nếu chưa có kịch bản, nhưng ưu tiên bật kịch bản nếu nhà có setup."""
        # Không có kịch bản Trời lạnh -> điều chỉnh điều hòa (+2°C)
        r_ac = real_mapper.map("lạnh quá", custom_scenes=["Chào buổi sáng", "Chúc ngủ ngon"])
        assert r_ac is not None and r_ac.device_type == "air_conditioner" and r_ac.action == "INCREASE_TEMPERATURE"

        # Nhà CÓ kịch bản Trời lạnh -> kích hoạt kịch bản Trời lạnh
        r_scene = real_mapper.map("lạnh quá", custom_scenes=["Chào buổi sáng", "Trời lạnh"])
        assert r_scene is not None and r_scene.device_type == "scene" and r_scene.scene_query == "Trời lạnh"

        # Có chỉ định phòng cụ thể -> luôn chỉnh điều hòa phòng đó, không cướp sang kịch bản toàn nhà
        r_room = real_mapper.map("phòng ngủ lạnh quá", custom_rooms=["Phòng ngủ"], custom_scenes=["Trời lạnh"])
        assert r_room is not None and r_room.device_type == "air_conditioner" and r_room.room == "Phòng ngủ"

        # 'tôi buồn ngủ rồi' khớp được cả 'Chúc ngủ ngon' trong SceneDirectory
        from app.scene_directory import SceneDirectory, SceneDirectoryConfig
        def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[
                {"id": "s1", "name": "Chào buổi sáng", "homeId": "h1", "enabled": True, "index": 1},
                {"id": "s2", "name": "Chúc ngủ ngon", "homeId": "h1", "enabled": True, "index": 2},
                {"id": "s3", "name": "Về nhà", "homeId": "h1", "enabled": True, "index": 3},
                {"id": "s4", "name": "Trời lạnh", "homeId": "h1", "enabled": True, "index": 4},
            ])
        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://mock")
        sdir = SceneDirectory(SceneDirectoryConfig(base_url="http://mock"), http_client=client)
        sdir.refresh(home_id="h1")

        r_sleep = real_mapper.map("tôi buồn ngủ rồi")
        s_sleep = sdir.resolve_scene(r_sleep.scene_query, home_id="h1", aliases=r_sleep.parameters["scene_aliases"])
        assert s_sleep is not None and s_sleep.name == "Chúc ngủ ngon"

        r_morn = real_mapper.map("trời sáng rồi")
        s_morn = sdir.resolve_scene(r_morn.scene_query, home_id="h1", aliases=r_morn.parameters["scene_aliases"])
        assert s_morn is not None and s_morn.name == "Chào buổi sáng"

        r_cold = real_mapper.map("trời lạnh quá")
        s_cold = sdir.resolve_scene(r_cold.scene_query, home_id="h1", aliases=r_cold.parameters["scene_aliases"])
        assert s_cold is not None and s_cold.name == "Trời lạnh"

        # Câu xã giao an toàn vẫn phải bị từ chối
        assert real_mapper.map("tôi đi ăn cơm") is None

    def test_trailing_particles_personal_comfort_asr_ket_bai_and_che_do_scenes(self, real_mapper):
        """Kiểm tra fix: 'trời lạnh quá đi', 'tôi lạnh quá', lỗi STT 'kết bài', và 'bật chế độ <kịch bản>'."""
        from app.text_normalize import polish_transcript

        # 1. Tiểu từ cuối câu ('quá đi', 'quá trời', 'kìa')
        for phrase, expected in [
            ("trời lạnh quá đi", "Trời lạnh"),
            ("trời lạnh quá trời", "Trời lạnh"),
            ("trời nóng quá đi", "Trời nóng"),
            ("tôi buồn ngủ quá đi", "Đi ngủ"),
            ("trời sáng rồi kìa", "Chào buổi sáng"),
            ("hát karaoke thôi", "Karaoke"),
            ("chơi game thôi", "Chơi game"),
        ]:
            r = real_mapper.map(phrase)
            assert r is not None and r.device_type == "scene" and r.scene_query == expected, f"Failed: {phrase} -> {r}"

        # 2. 'tôi lạnh quá', 'tôi lạnh quá đi', 'tôi nóng quá'
        # Chưa có kịch bản Trời lạnh -> chỉnh điều hòa (+2°C)
        for phrase in ["tôi lạnh quá", "tôi lạnh quá đi", "mình thấy lạnh quá"]:
            r = real_mapper.map(phrase, custom_scenes=["Chào buổi sáng"])
            assert r is not None and r.device_type == "air_conditioner" and r.action == "INCREASE_TEMPERATURE", f"Failed: {phrase}"

        # Đã có kịch bản Trời lạnh -> ưu tiên bật kịch bản Trời lạnh
        r_cold_scene = real_mapper.map("tôi lạnh quá", custom_scenes=["Chào buổi sáng", "Trời lạnh"])
        assert r_cold_scene is not None and r_cold_scene.device_type == "scene" and r_cold_scene.scene_query == "Trời lạnh"

        r_hot = real_mapper.map("tôi nóng quá đi", custom_scenes=["Chào buổi sáng"])
        assert r_hot is not None and r_hot.device_type == "air_conditioner" and r_hot.action == "DECREASE_TEMPERATURE"

        # 3. Lỗi STT 'kết bài' -> 'kịch bản' (cả polish_transcript lẫn intent)
        assert polish_transcript("bật kết bài chào buổi sáng") == "bật kịch bản chào buổi sáng"
        assert polish_transcript("nhà có mấy kết bài") == "nhà có mấy kịch bản"
        r_kb = real_mapper.map("bật kết bài chào buổi sáng")
        assert r_kb is not None and r_kb.action == "ACTIVATE_SCENE" and r_kb.scene_query.lower() == "chào buổi sáng"
        r_kb_off = real_mapper.map("tắt kết bài đi ngủ")
        assert r_kb_off is not None and r_kb_off.action == "DEACTIVATE_SCENE" and r_kb_off.scene_query.lower() == "đi ngủ"

        # 4. 'bật/tắt chế độ <kịch bản>' cho các kịch bản người dùng tự tạo (Karaoke, Chơi game, Chill, Tập thể dục)
        user_scenes = ["Chào buổi sáng", "Karaoke", "Chơi game", "Chill", "Tập thể dục"]
        for cmd, exp_action, exp_scene in [
            ("bật chế độ karaoke", "ACTIVATE_SCENE", "Karaoke"),
            ("tắt chế độ karaoke", "DEACTIVATE_SCENE", "Karaoke"),
            ("bật chế độ chơi game", "ACTIVATE_SCENE", "Chơi game"),
            ("bật chế độ chill", "ACTIVATE_SCENE", "Chill"),
            ("bật chế độ tập thể dục", "ACTIVATE_SCENE", "Tập thể dục"),
            ("bật kịch bản tập thể dục", "ACTIVATE_SCENE", "tập thể dục"),
        ]:
            r = real_mapper.map(cmd, custom_scenes=user_scenes)
            assert r is not None and r.device_type == "scene" and r.action == exp_action and r.scene_query == exp_scene, f"Failed: {cmd} -> {r}"

        # Có chữ 'đèn' -> vẫn điều khiển đèn (kèm mode='chơi game'), KHÔNG cướp sang kịch bản!
        r_led = real_mapper.map("bật đèn chế độ chơi game", custom_scenes=user_scenes)
        assert r_led is not None and r_led.device_type in ("light", "led_rgb") and r_led.parameters.get("mode") == "chơi game"

        # Nhà CHƯA tạo kịch bản Karaoke -> 'bật chế độ karaoke' vẫn hiểu là kịch bản Karaoke (để báo rõ chưa có)
        r_kara_missing = real_mapper.map("bật chế độ karaoke", custom_scenes=["Chào buổi sáng"])
        assert r_kara_missing is not None and r_kara_missing.device_type == "scene" and r_kara_missing.scene_query == "Karaoke"

        # Chế độ linh tinh không tồn tại vẫn bị chặn
        assert real_mapper.map("bật chế độ linh tinh không tồn tại", custom_scenes=user_scenes) is None

    def test_latent_bugs_audit_fixes(self, real_mapper):
        """Kiểm thử hồi quy toàn bộ các lỗi tiềm ẩn đã phát hiện trong đợt rà soát diện rộng."""
        from app.dialogue_state import DialogueState
        from app.splitter import split_compound_command
        from app.tts_manager import TTSManager

        rooms = ["Phòng khách", "Phòng ngủ master", "Phòng ngủ của con", "Phòng bếp"]
        scenes = ["Chào buổi sáng", "Chúc ngủ ngon", "Đi ngủ"]

        # Bug 1 -> Nâng cấp Mục 2: Câu hỏi trạng thái phải map đúng QUERY_DEVICE_STATUS / QUERY_ACTIVE_DEVICES / QUERY_SENSOR
        # (tuyệt đối KHÔNG bị nhầm sang TURN_ON:all hay LIST_ROOMS!)
        r_q1 = real_mapper.map("đèn phòng khách có đang bật không", custom_rooms=rooms, custom_scenes=scenes)
        assert r_q1 is not None and r_q1.action == "QUERY_DEVICE_STATUS" and r_q1.device_type == "system" and r_q1.room == "Phòng khách"
        r_q2 = real_mapper.map("có thiết bị nào đang bật không", custom_rooms=rooms, custom_scenes=scenes)
        assert r_q2 is not None and r_q2.action == "QUERY_ACTIVE_DEVICES" and r_q2.device_type == "system"
        r_q3 = real_mapper.map("cửa cuốn đang mở hay đóng", custom_rooms=rooms, custom_scenes=scenes)
        assert r_q3 is not None and r_q3.action == "QUERY_DEVICE_STATUS" and r_q3.parameters.get("target_device_type") == "gate"
        r_q4 = real_mapper.map("kiểm tra trạng thái cổng", custom_rooms=rooms, custom_scenes=scenes)
        assert r_q4 is not None and r_q4.action == "QUERY_DEVICE_STATUS" and r_q4.parameters.get("target_device_type") == "gate"
        r_q5 = real_mapper.map("nhà đang bật những thiết bị nào", custom_rooms=rooms, custom_scenes=scenes)
        assert r_q5 is not None and r_q5.action == "QUERY_ACTIVE_DEVICES"
        r_q6 = real_mapper.map("nhiệt độ phòng khách bao nhiêu độ", custom_rooms=rooms, custom_scenes=scenes)
        assert r_q6 is not None and r_q6.action == "QUERY_SENSOR" and r_q6.room == "Phòng khách"

        # Bug 2 -> Hỗ trợ loại trừ phòng an toàn: giữ room=None và ghi excluded_rooms (TUYỆT ĐỐI không đảo ngược!)
        r_ex1 = real_mapper.map("tắt tất cả đèn trừ phòng ngủ", custom_rooms=rooms)
        assert r_ex1 is not None and r_ex1.action == "TURN_OFF" and r_ex1.room is None and [r.lower() for r in r_ex1.excluded_rooms] == ["phòng ngủ"]
        r_ex2 = real_mapper.map("bật hết quạt ngoại trừ phòng khách", custom_rooms=rooms)
        assert r_ex2 is not None and r_ex2.action == "TURN_ON" and r_ex2.room is None and [r.lower() for r in r_ex2.excluded_rooms] == ["phòng khách"]
        assert real_mapper.map("tắt tất cả đèn trừ chỗ nào đó không biết", custom_rooms=rooms) is None

        # Bug 3 -> Nâng cấp Mục 7: Lệnh hẹn giờ 'sau X phút' map sang SCHEDULE_ACTION (KHÔNG SET_BRIGHTNESS=10 hay thực thi ngay!)
        r_tm1 = real_mapper.map("hẹn giờ tắt đèn phòng khách sau 10 phút", custom_rooms=rooms)
        assert r_tm1 is not None and r_tm1.action == "SCHEDULE_ACTION" and r_tm1.parameters.get("delay_seconds") == 600
        r_tm2 = real_mapper.map("tắt đèn phòng khách sau 5 phút", custom_rooms=rooms)
        assert r_tm2 is not None and r_tm2.action == "SCHEDULE_ACTION" and r_tm2.parameters.get("delay_seconds") == 300

        # Bug 4: Splitter không ghép phòng của vế 2 vào tên kịch bản ở vế 1
        split_res = split_compound_command("bật kịch bản chào buổi sáng rồi tắt đèn phòng ngủ", custom_rooms=rooms)
        assert split_res == ["bật kịch bản chào buổi sáng", "tắt đèn phòng ngủ"]

        # Bug 5: Lời dẫn "tôi buồn ngủ rồi" không làm bẩn hint='ngủ' của vế "tắt đèn phòng khách đi"
        r_lead = real_mapper.map("tôi buồn ngủ rồi tắt đèn phòng khách đi", custom_rooms=rooms)
        assert r_lead is not None and r_lead.action == "TURN_OFF" and r_lead.room == "Phòng khách"
        assert r_lead.device_name_hint == ""

        # Bug 6: Đổi màu ngắn ("đổi màu đỏ") trong lệnh kép phải giữ SET_COLOR
        split_color = split_compound_command("bật đèn phòng khách rồi đổi màu đỏ", custom_rooms=rooms)
        assert len(split_color) == 2
        r_col = real_mapper.map(split_color[1], custom_rooms=rooms)
        assert r_col is not None and r_col.action == "SET_COLOR" and r_col.parameters.get("r") == 255

        # Bug 7: Thao tác TV / Quạt / Điều hòa chưa hỗ trợ không bị bóp méo thành TURN_ON
        for unsupported in [
            "tắt tiếng tivi",
            "giảm âm lượng tivi",
            "chuyển kênh tivi",
            "tăng tốc độ quạt phòng khách",
            "bật quạt mức 3 phòng khách",
            "chỉnh điều hòa sang chế độ hút ẩm",
        ]:
            assert real_mapper.map(unsupported, custom_rooms=rooms) is None, f"Should reject: {unsupported}"

        # Bug 8: Ổ cắm thông minh (socket) được nhận diện chính xác
        r_sock_on = real_mapper.map("bật ổ cắm phòng khách", custom_rooms=rooms)
        assert r_sock_on is not None and r_sock_on.device_type == "socket" and r_sock_on.action == "TURN_ON" and r_sock_on.room == "Phòng khách"
        r_sock_off = real_mapper.map("tắt ổ cắm phòng khách", custom_rooms=rooms)
        assert r_sock_off is not None and r_sock_off.device_type == "socket" and r_sock_off.action == "TURN_OFF"

        # Bug 9: DialogueState cô lập hoàn toàn giữa các nhà / người dùng khác nhau
        ds = DialogueState(ttl_seconds=45)
        ds.update(room="Phòng khách", device_type="light", device_ids=["d1"], action="TURN_ON", home_id="home-1", session_key="home-1:user-a")
        # User B ở Home 2 nói "tắt đi" -> KHÔNG được kế thừa Phòng khách của Home 1!
        room_b, dtype_b, _ = ds.fill_missing(None, None, home_id="home-2", action="TURN_OFF", session_key="home-2:user-b")
        assert room_b is None and dtype_b is None
        # User A ở Home 1 nói "tắt đi" -> vẫn kế thừa bình thường!
        room_a, dtype_a, _ = ds.fill_missing(None, None, home_id="home-1", action="TURN_OFF", session_key="home-1:user-a")
        assert room_a == "Phòng khách" and dtype_a == "light"

        # Bug 11: TTSManager RAM cache có giới hạn LRU (không phình RAM vô hạn)
        tts = TTSManager()
        tts._max_memory_items = 3
        for i in range(5):
            tts._put_memory_cache(f"k{i}", b"1234")
        assert len(tts._memory_cache) == 3
        assert list(tts._memory_cache.keys()) == ["k2", "k3", "k4"]


class TestVoiceUpgradesItems2_5_7_9_11:
    """Kiểm thử toàn diện đa kịch bản cho các nâng cấp Mục 2, 5, 7, 9, 11."""

    @pytest.fixture
    def real_mapper(self):
        from pathlib import Path
        from app.intent import IntentConfig, IntentMapper

        m = IntentMapper(IntentConfig(min_confidence=68.0))
        m.load_intents(Path(__file__).resolve().parent.parent / "config" / "intents_vi.json")
        return m

    @staticmethod
    def _build_full_mock_pipeline(real_mapper):
        import json as _json
        from app.audio_gate import AudioGate
        from app.device_directory import DeviceDirectory, DeviceDirectoryConfig
        from app.dialogue_state import DialogueState
        from app.dispatcher import DispatchConfig, Dispatcher
        from app.pipeline import VoicePipeline
        from app.scene_directory import SceneDirectory, SceneDirectoryConfig
        from app.stt import SpeechToText

        dispatched: list[tuple[str, str, dict | None]] = []
        mock_devices = [
            {
                "id": "dev-light-pk", "name": "Đèn phòng khách", "deviceType": "LIGHT",
                "roomName": "Phòng khách", "homeId": "home-1", "status": "ONLINE",
                "currentState": {"power": "ON", "brightness": 80},
            },
            {
                "id": "dev-light-master", "name": "Đèn ngủ master", "deviceType": "LIGHT",
                "roomName": "Phòng ngủ master", "homeId": "home-1", "status": "ONLINE",
                "currentState": {"power": "OFF"},
            },
            {
                "id": "dev-light-con", "name": "Đèn ngủ của con", "deviceType": "LIGHT",
                "roomName": "Phòng ngủ của con", "homeId": "home-1", "status": "ONLINE",
                "currentState": {"power": "OFF"},
            },
            {
                "id": "dev-ac-master", "name": "Điều hòa DAIKIN", "deviceType": "AIR_CONDITIONER",
                "roomName": "Phòng ngủ master", "homeId": "home-1", "status": "ONLINE",
                "currentState": {"power": "ON", "targetTemperature": 25},
            },
            {
                "id": "dev-gate", "name": "Cửa cuốn", "deviceType": "ROLLING_DOOR",
                "roomName": "Garage", "homeId": "home-1", "status": "ONLINE",
                "currentState": {"state": "CLOSED", "position": 0},
            },
            {
                "id": "dev-pump", "name": "Máy bơm nước", "deviceType": "WATER_PUMP",
                "roomName": "Garden", "homeId": "home-1", "status": "ONLINE",
                "currentState": {"power": "OFF"},
            },
            {
                "id": "dev-sensor-pk", "name": "Cảm biến nhiệt độ phòng khách", "deviceType": "TEMP_HUMID_SENSOR",
                "roomName": "Phòng khách", "homeId": "home-1", "status": "ONLINE",
                "currentState": {"temperature": 26.5, "humidity": 62},
            },
            {
                "id": "dev-fan-offline", "name": "Quạt phòng bếp", "deviceType": "FAN",
                "roomName": "Phòng bếp", "homeId": "home-1", "status": "OFFLINE",
                "currentState": {"power": "OFF"},
            },
        ]
        mock_scenes = [
            {"id": "sc-1", "name": "Chào buổi sáng", "homeId": "home-1", "enabled": True, "index": 1},
            {"id": "sc-2", "name": "Chúc ngủ ngon", "homeId": "home-1", "enabled": True, "index": 2},
        ]

        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/internal/devices" and req.method == "GET":
                return httpx.Response(200, json=mock_devices)
            if req.url.path == "/internal/scenes" and req.method == "GET":
                return httpx.Response(200, json=mock_scenes)
            if "/actions" in req.url.path and req.method == "POST":
                body = _json.loads(req.content.decode("utf-8") or "{}")
                dev_id = req.url.path.split("/")[-2]
                dispatched.append((dev_id, body.get("action", ""), body.get("parameters")))
                return httpx.Response(200, json={"code": 1000, "result": {"success": True}})
            if "/execute" in req.url.path and req.method == "POST":
                scene_id = req.url.path.split("/")[-2]
                dispatched.append((f"scene:{scene_id}", "ACTIVATE_SCENE", None))
                return httpx.Response(200, json={
                    "code": 1000,
                    "result": {"sceneId": scene_id, "sceneName": "Chào buổi sáng", "status": "SUCCESS", "executedCount": 2},
                })
            return httpx.Response(200, json={})

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://mock")
        ddir = DeviceDirectory(DeviceDirectoryConfig(base_url="http://mock"), http_client=client)
        ddir.refresh(home_id="home-1")
        sdir = SceneDirectory(SceneDirectoryConfig(base_url="http://mock"), http_client=client)
        sdir.refresh(home_id="home-1")

        pipeline = VoicePipeline(
            audio_gate=AudioGate(),
            stt=SpeechToText(),
            device_directory=ddir,
            scene_directory=sdir,
            intent_mapper=real_mapper,
            dispatcher=Dispatcher(DispatchConfig(base_url="http://mock"), http_client=client),
            dialogue_state=DialogueState(ttl_seconds=45),
            home_id="home-1",
        )
        return pipeline, dispatched

    def test_item2_device_and_sensor_status_queries(self, real_mapper):
        """Mục 2: Truy vấn trạng thái thiết bị đang bật/tắt/đóng/mở/offline và nhiệt độ/độ ẩm cảm biến."""
        pipeline, dispatched = self._build_full_mock_pipeline(real_mapper)
        try:
            # 1. Đèn phòng khách đang bật + độ sáng 80%
            r1 = pipeline.process_text("đèn phòng khách có đang bật không", user_id="u1", home_id="home-1")
            assert r1.success is True
            assert "đang bật" in r1.message.lower() and "80%" in r1.message

            # 2. Cửa cuốn đang đóng
            r2 = pipeline.process_text("cửa cuốn đang mở hay đóng", user_id="u1", home_id="home-1")
            assert r2.success is True and "đang đóng" in r2.message.lower()

            # 3. Quạt phòng bếp đang offline
            r3 = pipeline.process_text("quạt phòng bếp có đang bật không", user_id="u1", home_id="home-1")
            assert r3.success is True and "ngoại tuyến" in r3.message.lower()

            # 4. Nhà đang bật những thiết bị nào (test cả nhánh _owns_client=True để chắc chắn không lỗi property last_refresh_time!)
            pipeline.device_directory._owns_client = True
            pipeline.device_directory._last_refresh_time = time.time() - 10.0
            r4 = pipeline.process_text("nhà đang bật những thiết bị nào", user_id="u1", home_id="home-1")
            pipeline.device_directory._owns_client = False
            assert r4.success is True
            assert "Đèn phòng khách" in r4.message and "Điều hòa DAIKIN" in r4.message
            assert "Quạt phòng bếp" not in r4.message

            # 5. Cảm biến nhiệt độ & độ ẩm phòng khách
            r5 = pipeline.process_text("nhiệt độ phòng khách bao nhiêu độ", user_id="u1", home_id="home-1")
            assert r5.success is True and "26.5" in r5.message

            r6 = pipeline.process_text("độ ẩm phòng khách bao nhiêu", user_id="u1", home_id="home-1")
            assert r6.success is True and "62%" in r6.message

            # Đảm bảo KHÔNG có lệnh điều khiển nào bị bắn nhầm khi chỉ hỏi trạng thái!
            assert dispatched == []
        finally:
            pipeline.stop()

    def test_item5_interactive_multi_turn_disambiguation(self, real_mapper):
        """Mục 5: Hỏi đáp làm rõ nhiều lượt (chọn 1 phòng, chọn 'tất cả', hủy, hoặc đổi lệnh mới; cô lập giữa 2 user)."""
        pipeline, dispatched = self._build_full_mock_pipeline(real_mapper)
        try:
            # Kịch bản A: Lượt 1 mơ hồ ("bật đèn ngủ") -> hệ thống hỏi lại & bật needs_follow_up
            r1 = pipeline.process_text("bật đèn ngủ", user_id="u1", home_id="home-1")
            assert r1.success is False
            assert r1.needs_follow_up is True
            assert r1.error_code == "DISAMBIGUATION_REQUIRED"
            assert len(dispatched) == 0

            # User khác (u2) trả lời "phòng ngủ master" KHÔNG được ăn ké pending của u1!
            r_other = pipeline.process_text("phòng ngủ master", user_id="u2", home_id="home-1")
            assert r_other.success is False
            assert len(dispatched) == 0

            # Lượt 2: User u1 trả lời ngắn gọn "của con" -> bật đúng Đèn ngủ của con!
            r2 = pipeline.process_text("của con", user_id="u1", home_id="home-1")
            assert r2.success is True
            assert dispatched[-1][0] == "dev-light-con" and dispatched[-1][1] == "TURN_ON"

            # Kịch bản B: Lượt 1 mơ hồ -> Lượt 2 đáp "tất cả" -> bật cả 2 đèn ngủ!
            dispatched.clear()
            r3 = pipeline.process_text("bật đèn ngủ", user_id="u1", home_id="home-1")
            assert r3.needs_follow_up is True
            r4 = pipeline.process_text("tất cả", user_id="u1", home_id="home-1")
            assert r4.success is True
            assert {d[0] for d in dispatched} == {"dev-light-master", "dev-light-con"}

            # Kịch bản C: Lượt 1 mơ hồ (user mới chưa có room context) -> Lượt 2 nói "thôi" -> hủy sạch pending
            dispatched.clear()
            r_amb = pipeline.process_text("tắt đèn", user_id="u3", home_id="home-1")
            assert r_amb.needs_follow_up is True
            r5 = pipeline.process_text("thôi", user_id="u3", home_id="home-1")
            assert r5.success is True and "hủy" in r5.message.lower()
            assert len(dispatched) == 0

            # Kịch bản D: Lượt 1 mơ hồ -> Lượt 2 đổi sang lệnh mới ("mở cửa cuốn") -> chạy lệnh mới bình thường
            pipeline.process_text("bật đèn ngủ", user_id="u3", home_id="home-1")
            r6 = pipeline.process_text("mở cửa cuốn", user_id="u3", home_id="home-1")
            assert r6.success is True
            assert dispatched[-1][0] == "dev-gate" and dispatched[-1][1] == "OPEN"
        finally:
            pipeline.stop()

    def test_item7_voice_timers_delayed_duration_list_cancel(self, real_mapper):
        """Mục 7: Hẹn giờ chạy sau X giây/phút, chạy trong X giây rồi tự tắt, xem & hủy hẹn giờ, thực thi thật."""
        pipeline, dispatched = self._build_full_mock_pipeline(real_mapper)
        try:
            # 1. Hẹn giờ chạy sau 1 giây -> kiểm tra tự động thực thi thật sau ~1.2s!
            r1 = pipeline.process_text("tắt đèn phòng khách sau 1 giây", user_id="u1", home_id="home-1")
            assert r1.success is True
            assert "1 giây" in r1.message
            assert len(dispatched) == 0  # Chưa chạy ngay!

            time.sleep(1.3)
            assert any(d[0] == "dev-light-pk" and d[1] == "TURN_OFF" for d in dispatched)

            # 2. Hẹn giờ dài (15 phút), kiểm tra xem danh sách & hủy theo từ khóa
            dispatched.clear()
            r2 = pipeline.process_text("hẹn giờ tắt đèn phòng khách sau 15 phút", user_id="u1", home_id="home-1")
            assert r2.success is True and "15 phút" in r2.message

            r3 = pipeline.process_text("bật kịch bản Chào buổi sáng sau 30 phút nữa nhé", user_id="u1", home_id="home-1")
            assert r3.success is True and "30 phút" in r3.message

            r3b = pipeline.process_text("bật kịch bản chào buổi sáng sau nửa tiếng", user_id="u1", home_id="home-1")
            assert r3b.success is True and "30 phút" in r3b.message

            r_list = pipeline.process_text("xem hẹn giờ đang chạy", user_id="u1", home_id="home-1")
            assert r_list.success is True and "3 hẹn giờ" in r_list.message

            r_cancel_one = pipeline.process_text("hủy hẹn giờ đèn phòng khách", user_id="u1", home_id="home-1")
            assert r_cancel_one.success is True and "Đã hủy" in r_cancel_one.message
            assert len(pipeline.timer_manager.list_timers(home_id="home-1")) == 2

            r_cancel_all = pipeline.process_text("hủy tất cả hẹn giờ", user_id="u1", home_id="home-1")
            assert r_cancel_all.success is True
            assert len(pipeline.timer_manager.list_timers(home_id="home-1")) == 0

            # 3. Chạy trong X giây rồi tự tắt (DURATION_ACTION): bật máy bơm ngay + tự tắt sau 1s!
            dispatched.clear()
            r_dur = pipeline.process_text("bật máy bơm trong 1 giây rồi tắt", user_id="u1", home_id="home-1")
            assert r_dur.success is True
            assert "tự động tắt sau 1 giây" in r_dur.message.lower()
            assert dispatched == [("dev-pump", "TURN_ON", None)]

            time.sleep(1.3)
            assert ("dev-pump", "TURN_OFF", None) in dispatched

            # 4. Hẹn giờ lệnh rác / kịch bản không tồn tại / thiết bị không tồn tại / thiết bị mơ hồ -> từ chối NGAY!
            r_bad = pipeline.process_text("hẹn giờ bật tủ lạnh sau 5 phút", user_id="u1", home_id="home-1")
            assert r_bad.success is False
            assert len(pipeline.timer_manager.list_timers(home_id="home-1")) == 0

            r_no_scene = pipeline.process_text("bật kịch bản abc sau 2 phút", user_id="u1", home_id="home-1")
            assert r_no_scene.success is False
            assert r_no_scene.error_code == "SCENE_NOT_FOUND"
            assert "abc" in r_no_scene.message.lower()
            assert len(pipeline.timer_manager.list_timers(home_id="home-1")) == 0

            r_no_dev = pipeline.process_text("tắt điều hòa phòng bếp sau 2 phút", user_id="u1", home_id="home-1")
            assert r_no_dev.success is False
            assert r_no_dev.error_code == "DEVICE_NOT_FOUND"
            assert len(pipeline.timer_manager.list_timers(home_id="home-1")) == 0

            r_amb_timer = pipeline.process_text("tắt đèn ngủ sau 2 phút", user_id="u1", home_id="home-1")
            assert r_amb_timer.success is False
            assert r_amb_timer.error_code == "DISAMBIGUATION_REQUIRED"
            assert r_amb_timer.needs_follow_up is True
            assert len(pipeline.timer_manager.list_timers(home_id="home-1")) == 0

            # Lượt 2 sau khi hỏi phòng hẹn giờ: user đáp ngắn gọn "phòng ngủ master" -> đặt hẹn giờ ngay!
            r_amb_timer_2 = pipeline.process_text("phòng ngủ master", user_id="u1", home_id="home-1")
            assert r_amb_timer_2.success is True
            assert "phòng ngủ master" in r_amb_timer_2.message.lower() and "2 phút" in r_amb_timer_2.message
            assert len(pipeline.timer_manager.list_timers(home_id="home-1")) == 1
            pipeline.timer_manager.cancel(home_id="home-1")

            # Lượt 2 đáp "tất cả" -> đặt hẹn giờ tắt tất cả đèn ngủ!
            pipeline.process_text("tắt đèn ngủ sau 2 phút", user_id="u1", home_id="home-1")
            r_amb_timer_all = pipeline.process_text("tất cả", user_id="u1", home_id="home-1")
            assert r_amb_timer_all.success is True and "2 phút" in r_amb_timer_all.message
            pipeline.timer_manager.cancel(home_id="home-1")

            # 5. Đồng nghĩa kịch bản trong cả gọi trực tiếp lẫn hẹn giờ:
            # Nhà chỉ có "Chúc ngủ ngon" (không có "Đi ngủ") -> "bật kịch bản đi ngủ sau 2 phút" vẫn hiểu & hẹn đúng "Chúc ngủ ngon"!
            r_syn_timer = pipeline.process_text("bật kịch bản đi ngủ sau 2 phút", user_id="u1", home_id="home-1")
            assert r_syn_timer.success is True
            assert "Chúc ngủ ngon" in r_syn_timer.message and "2 phút" in r_syn_timer.message
            r_syn_short = pipeline.process_text("bật kịch bản đi ngủ sau 2p", user_id="u1", home_id="home-1")
            assert r_syn_short.success is True and "Chúc ngủ ngon" in r_syn_short.message
            pipeline.timer_manager.cancel(home_id="home-1")
        finally:
            pipeline.stop()

    def test_item9_and_item11_dynamic_suggestions_and_disk_cache_prune(self, real_mapper, tmp_path):
        """Mục 9 & 11: Lệnh mẫu động sinh theo thiết bị/kịch bản thật & tự dọn disk cache TTS trên Orange Pi."""
        from app.tts_manager import TTSManager

        pipeline, _ = self._build_full_mock_pipeline(real_mapper)
        try:
            suggestions = pipeline.get_dynamic_suggestions(home_id="home-1", limit=6)
            assert len(suggestions) == 6
            assert any("Chào buổi sáng" in s for s in suggestions)
            assert any("Phòng khách" in s for s in suggestions)
            assert any("cửa cuốn" in s.lower() for s in suggestions)
            assert any("đang bật" in s.lower() for s in suggestions)
        finally:
            pipeline.stop()

        # Mục 11: Disk cache auto-pruning khi vượt giới hạn _max_disk_files
        tts = TTSManager(cache_dir=tmp_path / "cache", bundled_dir=tmp_path / "bundled")
        tts._max_disk_files = 3
        for idx in range(5):
            tts.save_to_cache(f"câu kiểm thử số {idx}", tts.default_voice, b"ID3fakeaudio1234", persist_disk=True)
            time.sleep(0.02)
        mp3_files = list((tmp_path / "cache").glob("*.mp3"))
        assert len(mp3_files) == 3
        status = tts.get_engine_status()
        assert status["ramMaxItems"] == 300
        assert status["diskMaxFiles"] == 3
        assert status["diskCachedFiles"] == 3











# --- Edge voice (2026-12-01): lỗi STT thật từ mic USB ---
def test_polish_sau_misheard_as_six():
    from app.text_normalize import polish_transcript
    assert polish_transcript("Bật chế độ đi ngu 6 2 phục nữa.") == "Bật chế độ đi ngủ sau 2 phút nữa."
    assert polish_transcript("đặt chế độ đi ngủ 6-2 cục nữa") == "đặt chế độ đi ngủ sau 2 phút nữa"
    assert polish_transcript("tắt đèn sau 6 phút") == "tắt đèn sau 6 phút"
    assert polish_transcript("nhiệt độ 26 độ") == "nhiệt độ 26 độ"


def test_schedule_scene_with_dat_verb():
    from app.intent import _scene_needs_verb
    assert _scene_needs_verb("kịch bản đi ngủ") == "bật kịch bản đi ngủ"
    assert _scene_needs_verb("chế độ đi ngủ") == "bật chế độ đi ngủ"
    assert _scene_needs_verb("tắt đèn phòng khách") == "tắt đèn phòng khách"
    assert _scene_needs_verb("đèn phòng khách") == "đèn phòng khách"


def test_tts_reads_hesta_as_het_ta():
    from app.tts_manager import clean_tts_text
    assert clean_tts_text("Dạ, Hesta nghe") == "Dạ, Hét ta nghe"
    assert clean_tts_text("HESTA đây") == "Hét ta đây"


# Transcript Whisper thật (mic USB, 2026-12-01) → câu đúng
@pytest.mark.parametrize("raw,expected", [
    ("Bật đen phong nụ mắt ư.", "Bật đèn phòng ngủ master."),
    ("Bật đen phong ngủ bắt ớt.", "Bật đèn phòng ngủ master."),
    ("Đen phong ngủ mắt tơ.", "đèn phòng ngủ master."),
    ("Bật đen phong vụ má tươi đi.", "Bật đèn phòng ngủ master đi."),
    ("Bật kết bàn đi ngủ 6-2 phục nữa.", "Bật kịch bản đi ngủ sau 2 phút nữa."),
    ("Bật kịch bạn đi ngủ sau 2 phút nữa.", "Bật kịch bản đi ngủ sau 2 phút nữa."),
    ("Chế độ chơi game.", "bật chế độ chơi game."),
    ("Bất chìa đồ chơi game cho tôi sau 20G nào.", "Bật chế độ chơi game cho tôi sau 20 giây nào."),
])
def test_whisper_real_mishearings(raw, expected):
    from app.text_normalize import polish_transcript
    assert polish_transcript(raw) == expected


@pytest.mark.parametrize("text", ["kết bạn với tôi đi", "bất ngờ quá", "hôm nay trời đẹp quá", "đen quá"])
def test_whisper_corrections_leave_normal_text(text):
    from app.text_normalize import polish_transcript
    assert polish_transcript(text) == text


# Log edge thật 2026-12-01 (lần 2)
@pytest.mark.parametrize("raw,expected", [
    ("Bật chế độ cara ok, sau 2 phục nửa và tắt đen phong ngủ má tô.",
     "Bật chế độ karaoke, sau 2 phút nữa và tắt đèn phòng ngủ master."),
    ("Bắt đêm phong ngủ mát tư.", "tắt đèn phòng ngủ master."),
    ("Tắt đen phong mụ của có.", "Tắt đèn phòng ngủ của con."),
    ("Bật đen phong ngủ và bực kịch bản chế game 6-2 phục được.",
     "Bật đèn phòng ngủ và bật kịch bản chơi game sau 2 phút nữa."),
])
def test_whisper_real_mishearings_round2(raw, expected):
    from app.text_normalize import polish_transcript
    assert polish_transcript(raw) == expected


@pytest.mark.parametrize("text", ["đêm nay trời đẹp", "tôi bực quá", "nhà của có ba phòng"])
def test_round2_rules_leave_normal_text(text):
    from app.text_normalize import polish_transcript
    assert polish_transcript(text) == text


# Log edge (lưu bằng --save-audio) 2026-12-02
@pytest.mark.parametrize("raw,expected", [
    ("Bất chế độ đi ngủ 6-2 phút nữa và tắt đen phong khách ngay bây giờ.",
     "Bật chế độ đi ngủ sau 2 phút nữa và tắt đèn phòng khách."),
    ("Bật đen thông ngủ của con", "Bật đèn phòng ngủ của con"),
    ("Bật đen chượu TV", "Bật đèn chiếu TV"),
    ("Đặt độ sá đen chợ TV 60%.", "Đặt độ sá đèn chiếu TV 60%."),
])
def test_whisper_real_mishearings_round3(raw, expected):
    from app.text_normalize import polish_transcript
    assert polish_transcript(raw) == expected


@pytest.mark.parametrize("text", ["bây giờ là mấy giờ", "chiều nay trời đẹp", "đi chợ thôi"])
def test_round3_rules_leave_normal_text(text):
    from app.text_normalize import polish_transcript
    assert polish_transcript(text) == text
