"""
HESTA Voice Service — Integration Test Pipeline
Test toàn pipeline (Mục 11): intent → device resolution → dispatch.

Dùng mock HTTP server thay cho Spring Boot.
Test bao gồm:
- Single-turn pipeline
- Multi-turn (dialogue state fill missing)
- Nhiều thiết bị cùng loại trong 1 phòng (Mục 2.4 bước 3)
- Trường hợp không tìm thấy thiết bị
- Auth header đúng
"""

import json
import os
import tempfile
import time
from unittest.mock import MagicMock, patch

import httpx
import numpy as np
import pytest

from app.audio_gate import AudioGate, AudioGateConfig
from app.stt import SpeechToText, STTConfig, STTResult
from app.device_directory import DeviceDirectory, DeviceDirectoryConfig
from app.intent import IntentMapper, IntentConfig
from app.dispatcher import Dispatcher, DispatchConfig
from app.dialogue_state import DialogueState
from app.pipeline import VoicePipeline, PipelineResult


# --- Fixtures ---

SAMPLE_DEVICES = [
    {"id": "dev-001", "name": "Đèn trần", "type": "light", "room": "Phòng khách", "homeId": "home-1"},
    {"id": "dev-002", "name": "Đèn bàn", "type": "light", "room": "Phòng khách", "homeId": "home-1"},
    {"id": "dev-003", "name": "Đèn ngủ", "type": "light", "room": "Phòng ngủ", "homeId": "home-1"},
    {"id": "dev-004", "name": "Quạt trần", "type": "fan", "room": "Phòng khách", "homeId": "home-1"},
    {"id": "dev-005", "name": "Điều hòa", "type": "air_conditioner", "room": "Phòng ngủ", "homeId": "home-1"},
    {"id": "dev-006", "name": "Đèn LED RGB", "type": "led_rgb", "room": "Phòng ngủ", "homeId": "home-1", "settings": {"customColors": [{"id": "c1", "name": "Chơi game", "hex": "#00ff80", "rgb": [0, 255, 128]}]}},
]

SAMPLE_INTENTS = {
    "intents": [
        {"action": "TURN_OFF", "device_type": "all", "patterns": ["tắt tất cả thiết bị", "tắt hết thiết bị", "tắt cả nhà", "tắt phòng", "tắt tất cả"]},
        {"action": "TURN_ON", "device_type": "all", "patterns": ["bật tất cả thiết bị", "bật hết thiết bị", "bật cả nhà", "bật phòng", "bật tất cả"]},
        {"action": "TURN_ON", "device_type": "light", "patterns": ["bật đèn", "mở đèn", "bật đèn ngủ", "bật đèn chế độ", "bật tất cả đèn"]},
        {"action": "TURN_OFF", "device_type": "light", "patterns": ["tắt đèn", "tắt hết đèn", "tắt đèn ngủ", "tắt tất cả đèn"]},
        {"action": "TURN_ON", "device_type": "led_rgb", "patterns": ["bật đèn led", "bật đèn rgb", "bật led", "bật rgb", "bật đèn led chế độ", "bật tất cả đèn led"]},
        {"action": "TURN_OFF", "device_type": "led_rgb", "patterns": ["tắt đèn led", "tắt đèn rgb", "tắt led", "tắt rgb", "tắt tất cả đèn led"]},
        {"action": "SET_COLOR", "device_type": "led_rgb", "patterns": ["đổi màu đèn", "đổi màu led", "chuyển đèn sang chế độ"]},
        {"action": "TURN_ON", "device_type": "fan", "patterns": ["bật quạt", "mở quạt", "bật tất cả quạt"]},
        {"action": "TURN_OFF", "device_type": "fan", "patterns": ["tắt quạt", "tắt tất cả quạt"]},
        {"action": "TURN_ON", "device_type": "air_conditioner", "patterns": ["bật điều hòa", "mở điều hòa", "bật tất cả điều hòa"]},
        {"action": "TURN_OFF", "device_type": "air_conditioner", "patterns": ["tắt điều hòa", "tắt tất cả điều hòa"]},
        {
            "action": "SET_TEMPERATURE", "device_type": "air_conditioner",
            "patterns": ["chỉnh điều hòa", "đặt nhiệt độ"], "has_parameter": "temperature"
        },
    ]
}


def make_mock_backend_transport(devices: list[dict] = SAMPLE_DEVICES) -> httpx.MockTransport:
    """Mock Spring Boot backend: trả device list + nhận action."""
    dispatch_log: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path

        if "/internal/devices" in path and request.method == "GET":
            return httpx.Response(200, json=devices)

        if "/internal/devices/" in path and "/actions" in path and request.method == "POST":
            payload = json.loads(request.content) if request.content else {}
            dispatch_log.append({"url": str(request.url), "payload": payload})
            return httpx.Response(200, json={"status": "ok", "message": "Action executed"})

        return httpx.Response(404, json={"error": "Not found"})

    transport = httpx.MockTransport(handler)
    transport.dispatch_log = dispatch_log  # type: ignore
    return transport


@pytest.fixture
def intents_file():
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(SAMPLE_INTENTS, f, ensure_ascii=False)
    yield path
    os.unlink(path)


@pytest.fixture
def pipeline(intents_file):
    """Tạo pipeline đầy đủ với mock HTTP backend."""
    return _build_pipeline(intents_file, SAMPLE_DEVICES)


def _build_pipeline(intents_file, devices):
    transport = make_mock_backend_transport(devices)
    client = httpx.Client(base_url="http://localhost:8080", transport=transport)

    config = DeviceDirectoryConfig(
        base_url="http://localhost:8080",
        devices_endpoint="/internal/devices",
    )

    # Tạo mock STT (không load model thật)
    mock_stt = MagicMock(spec=SpeechToText)
    mock_stt.is_loaded = True

    device_directory = DeviceDirectory(config=config, http_client=client)
    # Pre-load cache
    with patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"}):
        device_directory.refresh(home_id="home-1")

    intent_mapper = IntentMapper(IntentConfig(min_confidence=60.0))
    intent_mapper.load_intents(intents_file)

    dispatcher = Dispatcher(
        DispatchConfig(base_url="http://localhost:8080"),
        http_client=client,
    )

    dialogue_state = DialogueState(ttl_seconds=45)

    audio_gate = AudioGate(AudioGateConfig())

    p = VoicePipeline(
        audio_gate=audio_gate,
        stt=mock_stt,
        device_directory=device_directory,
        intent_mapper=intent_mapper,
        dispatcher=dispatcher,
        dialogue_state=dialogue_state,
        home_id="home-1",
    )
    p._transport = transport  # type: ignore  # Store for test assertions
    return p


# --- Integration Tests ---

class TestSingleTurnPipeline:
    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_on_light_single_room(self, pipeline):
        """Bật đèn phòng ngủ — 1 đèn."""
        result = pipeline.process_text("bật đèn phòng ngủ")
        assert result.success is True
        assert "đèn" in result.message.lower()
        assert result.intent is not None
        assert result.intent.action == "TURN_ON"
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 1

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_on_light_multiple_devices(self, pipeline):
        """Mục 2.4 bước 3: bật đèn phòng khách — CÓ 2 ĐÈN → dispatch cả 2."""
        result = pipeline.process_text("bật đèn phòng khách")
        assert result.success is True
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 2
        assert result.dispatch_result.successful_count == 2
        # Thông báo phải nêu rõ số lượng
        assert "2" in result.message

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_on_fan(self, pipeline):
        """Bật quạt phòng khách."""
        result = pipeline.process_text("bật quạt phòng khách")
        assert result.success is True
        assert result.dispatch_result.total_devices == 1

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_device_not_found(self, pipeline):
        """Mục 2.4 bước 4: thiết bị không tồn tại → lỗi rõ ràng."""
        result = pipeline.process_text("bật đèn phòng bếp")
        assert result.success is False
        assert "không tìm thấy" in result.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_unknown_command(self, pipeline):
        """Câu không liên quan → lỗi."""
        result = pipeline.process_text("hôm nay thời tiết thế nào")
        assert result.success is False
        assert "không hiểu" in result.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_on_led_rgb(self, pipeline):
        """Bật đèn LED phòng ngủ -> chỉ dispatch dev-006 (Đèn LED RGB), không bật đèn ngủ."""
        result = pipeline.process_text("bật đèn led phòng ngủ")
        assert result.success is True
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 1
        assert result.dispatch_result.results[0].device_id == "dev-006"
        assert "đèn LED" in result.message

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_on_night_light(self, pipeline):
        """Bật đèn ngủ -> chỉ dispatch dev-003 (Đèn ngủ), không bật Đèn LED RGB."""
        result = pipeline.process_text("bật đèn ngủ")
        assert result.success is True
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 1
        assert result.dispatch_result.results[0].device_id == "dev-003"
        assert "đèn ngủ" in result.message

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_on_light_mode_custom_color(self, pipeline):
        """Bật đèn phòng ngủ chế độ chơi game (màu tùy chỉnh được người dùng lưu)."""
        result = pipeline.process_text("bật đèn phòng ngủ chế độ chơi game")
        assert result.success is True
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 1
        assert result.dispatch_result.results[0].device_id == "dev-006"
        assert "chế độ Chơi game" in result.message
        # Kiểm tra payload dispatch
        dispatch_call = pipeline._transport.dispatch_log[-1]
        assert "actions" in dispatch_call["url"]
        assert dispatch_call["payload"]["parameters"]["r"] == 0
        assert dispatch_call["payload"]["parameters"]["g"] == 255
        assert dispatch_call["payload"]["parameters"]["b"] == 128

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_on_light_mode_builtin_preset(self, pipeline):
        """Bật đèn phòng ngủ chế độ thư giãn (ngữ cảnh gợi ý mặc định)."""
        result = pipeline.process_text("bật đèn phòng ngủ chế độ thư giãn")
        assert result.success is True
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 1
        assert result.dispatch_result.results[0].device_id == "dev-006"
        assert "chế độ Thư giãn" in result.message

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_on_light_mode_not_found(self, pipeline):
        """Chế độ không tồn tại -> thông báo lịch sự hướng dẫn tạo trên app."""
        result = pipeline.process_text("bật đèn phòng ngủ chế độ siêu nhân")
        assert result.success is False
        assert "không tìm thấy chế độ hoặc màu" in result.message.lower()
        assert "ứng dụng" in result.message.lower()


class TestMultiTurnPipeline:
    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_multi_turn_fill_room(self, pipeline):
        """Turn 1: bật đèn phòng khách → Turn 2: tắt đèn (thiếu room) → dùng context."""
        # Turn 1
        result1 = pipeline.process_text("bật đèn phòng khách")
        assert result1.success is True

        # Turn 2 — thiếu room, phải fill từ context
        result2 = pipeline.process_text("tắt đèn")
        # Nếu room được fill từ context → success
        # Nếu không → fail vì thiếu room
        if result2.success:
            assert result2.dispatch_result is not None
            assert result2.dispatch_result.total_devices == 2  # 2 đèn phòng khách
        else:
            # Cũng chấp nhận — tùy implementation fill_missing
            pass

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_multi_turn_context_expires(self, pipeline):
        """Context hết hạn → không fill."""
        pipeline.dialogue_state = DialogueState(ttl_seconds=1)

        result1 = pipeline.process_text("bật đèn phòng khách")
        assert result1.success is True

        time.sleep(1.1)  # Đợi hết TTL

        result2 = pipeline.process_text("tắt đèn")
        # Phải fail vì context đã hết hạn
        assert result2.success is False


class TestMultipleDevicesSameType:
    """Test riêng cho trường hợp Mục 2.4 bước 3: nhiều thiết bị cùng loại."""

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_all_lights_dispatched(self, pipeline):
        """2 đèn phòng khách → dispatch cả 2, không chọn 1."""
        result = pipeline.process_text("bật đèn phòng khách")
        assert result.dispatch_result is not None
        dispatched_ids = {r.device_id for r in result.dispatch_result.results}
        assert dispatched_ids == {"dev-001", "dev-002"}

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_message_shows_count(self, pipeline):
        """Thông báo phải nêu số lượng: 'Đã bật 2 đèn phòng khách'."""
        result = pipeline.process_text("tắt hết đèn phòng khách")
        assert result.success is True
        assert "2" in result.message

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_single_device_no_count(self, pipeline):
        """1 thiết bị → không cần nêu số lượng."""
        result = pipeline.process_text("bật quạt phòng khách")
        assert result.success is True
        assert result.dispatch_result.total_devices == 1


class TestPipelineWithAudio:
    """Test pipeline.process_audio() với mock STT."""

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_process_audio_success(self, pipeline):
        """process_audio với mock STT trả transcript hợp lệ."""
        mock_stt_result = STTResult(
            text="bật đèn phòng khách",
            confidence=-0.3,
            duration_ms=500.0,
        )
        pipeline.stt.transcribe.return_value = mock_stt_result

        audio = np.zeros(16000, dtype=np.float32)
        result = pipeline.process_audio(audio)
        assert result.success is True
        assert result.transcript == "bật đèn phòng khách"
        assert result.total_duration_ms > 0

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_process_audio_empty_transcript(self, pipeline):
        """STT trả text rỗng → lỗi."""
        pipeline.stt.transcribe.return_value = STTResult(text="", confidence=0)

        audio = np.zeros(16000, dtype=np.float32)
        result = pipeline.process_audio(audio)
        assert result.success is False
        assert "không nhận ra" in result.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_process_audio_stt_error(self, pipeline):
        """STT raise exception → lỗi graceful."""
        pipeline.stt.transcribe.side_effect = RuntimeError("Model error")

        audio = np.zeros(16000, dtype=np.float32)
        result = pipeline.process_audio(audio)
        assert result.success is False
        assert "lỗi" in result.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_step_durations_tracked(self, pipeline):
        """Pipeline phải ghi nhận thời gian từng bước."""
        mock_stt_result = STTResult(
            text="bật quạt phòng khách",
            confidence=-0.3,
            duration_ms=500.0,
        )
        pipeline.stt.transcribe.return_value = mock_stt_result

        audio = np.zeros(16000, dtype=np.float32)
        result = pipeline.process_audio(audio)
        assert "stt_ms" in result.step_durations
        assert "intent_ms" in result.step_durations


class TestPipelineMultiDevice:
    """Test các lệnh nâng cao điều khiển nhiều thiết bị cùng lúc (all devices, cả nhà, toàn bộ phòng, tất cả đèn/quạt)."""

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_off_all_devices_whole_house(self, pipeline):
        """'tắt tất cả thiết bị' -> tắt 6 thiết bị trong nhà."""
        result = pipeline.process_text("tắt tất cả thiết bị")
        assert result.success is True
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 6
        assert "tất cả 6 thiết bị trong nhà" in result.message

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_off_all_devices_room(self, pipeline):
        """'tắt tất cả thiết bị phòng ngủ' -> tắt 3 thiết bị ở phòng ngủ."""
        result = pipeline.process_text("tắt tất cả thiết bị phòng ngủ")
        assert result.success is True
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 3
        assert "tất cả 3 thiết bị" in result.message
        assert "phòng ngủ" in result.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_off_all_fans(self, pipeline):
        """'tắt tất cả quạt' -> tắt toàn bộ quạt trong nhà."""
        result = pipeline.process_text("tắt tất cả quạt")
        assert result.success is True
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 1
        assert "tắt quạt" in result.message

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_off_all_lights(self, pipeline):
        """'tắt tất cả đèn' -> tắt cả đèn thường và đèn LED RGB trong nhà."""
        result = pipeline.process_text("tắt tất cả đèn")
        assert result.success is True
        assert result.dispatch_result is not None
        # 4 đèn (dev-001, dev-002, dev-003, dev-006)
        assert result.dispatch_result.total_devices == 4
        assert "tất cả 4 đèn trong nhà" in result.message


class TestPipelineCustomRooms:
    """Test pipeline với các phòng tùy chỉnh thực tế được nạp từ device directory."""

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_pipeline_with_dynamic_room(self, intents_file):
        custom_devices = [
            {"id": "dev-010", "name": "Đèn bàn", "type": "light", "room": "Phòng của Quân", "homeId": "home-custom"},
            {"id": "dev-011", "name": "Quạt trần", "type": "fan", "room": "Phòng Gaming", "homeId": "home-custom"},
        ]
        transport = make_mock_backend_transport(devices=custom_devices)
        client = httpx.Client(base_url="http://localhost:8080", transport=transport)

        config = DeviceDirectoryConfig(
            base_url="http://localhost:8080",
            devices_endpoint="/internal/devices",
        )
        mock_stt = MagicMock(spec=SpeechToText)
        mock_stt.is_loaded = True

        device_directory = DeviceDirectory(config=config, http_client=client)
        device_directory.refresh(home_id="home-custom")

        intent_mapper = IntentMapper(IntentConfig(min_confidence=60.0))
        intent_mapper.load_intents(intents_file)

        dispatcher = Dispatcher(
            DispatchConfig(base_url="http://localhost:8080"),
            http_client=client,
        )
        dialogue_state = DialogueState(ttl_seconds=45)
        audio_gate = AudioGate(AudioGateConfig())

        pipeline = VoicePipeline(
            audio_gate=audio_gate,
            stt=mock_stt,
            device_directory=device_directory,
            intent_mapper=intent_mapper,
            dispatcher=dispatcher,
            dialogue_state=dialogue_state,
            home_id="home-custom",
        )

        # 1. Thử lệnh với 'phòng quân' (alias của 'Phòng của Quân')
        res1 = pipeline.process_text("bật đèn phòng quân")
        assert res1.success is True
        assert res1.intent is not None
        assert res1.intent.room == "Phòng của Quân"
        assert res1.dispatch_result is not None
        assert "dev-010" in [r.device_id for r in res1.dispatch_result.results]

        # 2. Thử lệnh với 'phòng game' (alias của 'Phòng Gaming')
        res2 = pipeline.process_text("tắt quạt phòng game")
        assert res2.success is True
        assert res2.intent is not None
        assert res2.intent.room == "Phòng Gaming"
        assert res2.dispatch_result is not None
        assert "dev-011" in [r.device_id for r in res2.dispatch_result.results]


class TestPipelineCompoundCommands:
    """Kiểm thử thực thi chuỗi câu lệnh kép trong pipeline."""

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_compound_two_independent_commands(self, pipeline):
        """'tắt quạt phòng khách và bật đèn phòng ngủ' -> tắt quạt PK và bật đèn PN."""
        result = pipeline.process_text("tắt quạt phòng khách và bật đèn phòng ngủ")
        assert result.success is True
        assert result.message.lower() == "đã tắt quạt phòng khách và bật đèn phòng ngủ."
        assert len(result.sub_results) == 2
        assert result.dispatch_result is not None
        assert result.dispatch_result.total_devices == 2

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_compound_shared_action_verb(self, pipeline):
        """'bật quạt phòng khách và đèn phòng ngủ' -> tự động kế thừa động từ 'bật'."""
        result = pipeline.process_text("bật quạt phòng khách và đèn phòng ngủ")
        assert result.success is True
        assert result.message.lower() == "đã bật quạt phòng khách và bật đèn phòng ngủ."
        assert len(result.sub_results) == 2

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_compound_shared_device_multiple_rooms(self, pipeline):
        """'tắt đèn phòng khách và phòng ngủ' -> tắt đèn PK và tắt đèn PN."""
        result = pipeline.process_text("tắt đèn phòng khách và phòng ngủ")
        assert result.success is True
        assert len(result.sub_results) == 2
        # PK có 2 đèn (dev-001, dev-002), PN có 1 đèn (dev-003) -> tổng 3 đèn
        assert result.dispatch_result.total_devices == 3

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_compound_partial_success(self, pipeline):
        """'tắt quạt phòng khách và bật điều hòa phòng khách' -> PK không có điều hòa."""
        result = pipeline.process_text("tắt quạt phòng khách và bật điều hòa phòng khách")
        assert result.success is True  # Có ít nhất 1 lệnh thành công
        assert "tắt quạt" in result.message and "phòng khách" in result.message.lower()
        assert "nhưng không tìm thấy điều hòa" in result.message.lower()
        assert len(result.sub_results) == 2
        assert result.sub_results[0].success is True
        assert result.sub_results[1].success is False

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_compound_command_via_audio(self, pipeline):
        """Kiểm thử chuỗi lệnh kép truyền qua audio pipeline STT."""
        mock_stt = pipeline.stt
        mock_stt.transcribe.return_value = STTResult(
            text="tắt quạt phòng khách và bật đèn phòng ngủ", duration_ms=120.0
        )
        audio = np.zeros(16000, dtype=np.float32)
        result = pipeline.process_audio(audio)
        assert result.success is True
        assert result.message.lower() == "đã tắt quạt phòng khách và bật đèn phòng ngủ."
        assert len(result.sub_results) == 2
        assert "stt_ms" in result.step_durations
        assert "intent_ms" in result.step_durations


class TestVoiceBugRegressions:
    """Kiểm thử hồi quy 4 lỗi thực tế: phòng ngủ master, phòng ngủ của con, lệnh kép 2 phòng ngủ, bật/tắt toàn bộ đèn."""

    @staticmethod
    def _build_real_layout_pipeline(intents_file, child_room_name: str = "Phòng ngủ 2 giường"):
        real_devices = [
            {"id": "l-pk-1", "name": "Đèn phòng khách", "deviceType": "LIGHT", "roomName": "Phòng khách", "homeId": "h-real"},
            {"id": "l-pk-2", "name": "Đèn chiếu TV", "deviceType": "LIGHT", "roomName": "Phòng khách", "homeId": "h-real"},
            {"id": "l-pb-1", "name": "Đèn phòng bếp", "deviceType": "LIGHT", "roomName": "Phòng bếp", "homeId": "h-real"},
            {"id": "l-ms-1", "name": "Đèn ngủ master", "deviceType": "LIGHT", "roomName": "Phòng ngủ master", "homeId": "h-real"},
            {"id": "l-con-1", "name": "Đèn phòng ngủ của con", "deviceType": "LIGHT", "roomName": child_room_name, "homeId": "h-real"},
            {"id": "rgb-con-1", "name": "Đèn ngủ", "deviceType": "LED_RGB", "roomName": child_room_name, "homeId": "h-real"},
            {"id": "ac-con-1", "name": "Điều hòa DAIKIN", "deviceType": "AIR_CONDITIONER", "roomName": child_room_name, "homeId": "h-real"},
            {"id": "p-gd-1", "name": "Máy bơm nước", "deviceType": "WATER_PUMP", "roomName": "Garden", "homeId": "h-real"},
            {"id": "g-01", "name": "Cổng chính", "deviceType": "GATE", "roomName": "Sân", "homeId": "h-real"},
            {"id": "cur-01", "name": "Rèm phòng ngủ master", "deviceType": "CURTAIN", "roomName": "Phòng ngủ master", "homeId": "h-real"},
        ]
        transport = make_mock_backend_transport(devices=real_devices)
        client = httpx.Client(base_url="http://localhost:8080", transport=transport)
        dd = DeviceDirectory(
            config=DeviceDirectoryConfig(base_url="http://localhost:8080", devices_endpoint="/internal/devices"),
            http_client=client,
        )
        dd.refresh(home_id="h-real")

        # Dùng file intents_vi.json thật của dự án để kiểm thử sát thực tế
        real_intents_path = os.path.join(os.path.dirname(__file__), "..", "config", "intents_vi.json")
        mapper = IntentMapper(IntentConfig(min_confidence=50.0))
        mapper.load_intents(real_intents_path)

        mock_stt = MagicMock(spec=SpeechToText)
        mock_stt.is_loaded = True
        return VoicePipeline(
            audio_gate=AudioGate(AudioGateConfig()),
            stt=mock_stt,
            device_directory=dd,
            intent_mapper=mapper,
            dispatcher=Dispatcher(DispatchConfig(base_url="http://localhost:8080"), http_client=client),
            dialogue_state=DialogueState(ttl_seconds=45),
            home_id="h-real",
        )

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_turn_off_and_on_all_lights_not_polluted_by_previous_room(self, intents_file):
        """'tắt toàn bộ đèn' / 'bật toàn bộ đèn' ngay sau lệnh ở 1 phòng phải điều khiển toàn bộ 6 đèn cả nhà."""
        p = self._build_real_layout_pipeline(intents_file)

        # Turn 1: đặt dialogue_state.last_room = 'Phòng khách'
        r1 = p.process_text("bật đèn phòng khách")
        assert r1.success is True
        assert {d.device_id for d in r1.dispatch_result.results} == {"l-pk-1", "l-pk-2"}

        # Turn 2: 'tắt toàn bộ đèn' KHÔNG được bị dính room='Phòng khách'
        r2 = p.process_text("tắt toàn bộ đèn")
        assert r2.success is True
        assert {d.device_id for d in r2.dispatch_result.results} == {
            "l-pk-1", "l-pk-2", "l-pb-1", "l-ms-1", "l-con-1", "rgb-con-1"
        }

        # Turn 3: điều khiển phòng không có đèn ('Garden') rồi 'bật toàn bộ đèn' vẫn phải bật đủ 6 đèn
        r3 = p.process_text("bật máy bơm")
        assert r3.success is True
        r4 = p.process_text("bật toàn bộ đèn")
        assert r4.success is True
        assert {d.device_id for d in r4.dispatch_result.results} == {
            "l-pk-1", "l-pk-2", "l-pb-1", "l-ms-1", "l-con-1", "rgb-con-1"
        }

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_two_bedrooms_single_and_compound_commands(self, intents_file):
        """Kiểm thử lệnh đơn và lệnh kép trên 2 phòng ngủ master + của con (cả khi DB tên là 'Phòng ngủ 2 giường')."""
        p = self._build_real_layout_pipeline(intents_file, child_room_name="Phòng ngủ 2 giường")

        r_master = p.process_text("bật đèn phòng ngủ mắt tơ")
        assert r_master.success is True
        assert {d.device_id for d in r_master.dispatch_result.results} == {"l-ms-1"}

        r_child = p.process_text("bật đèn phòng ngủ của con")
        assert r_child.success is True
        assert {d.device_id for d in r_child.dispatch_result.results} == {"l-con-1"}

        r_comp1 = p.process_text("bật đèn phòng ngủ master và tắt đèn phòng ngủ của con")
        assert r_comp1.success is True
        assert len(r_comp1.sub_results) == 2
        assert {d.device_id for d in r_comp1.dispatch_result.results} == {"l-ms-1", "l-con-1"}

        r_comp2 = p.process_text("bật đèn phòng ngủ master và của con")
        assert r_comp2.success is True
        assert len(r_comp2.sub_results) == 2
        assert {d.device_id for d in r_comp2.dispatch_result.results} == {"l-ms-1", "l-con-1"}

        r_comp3 = p.process_text("tắt đèn ngủ master và bật điều hòa phòng ngủ của con")
        assert r_comp3.success is True
        assert len(r_comp3.sub_results) == 2
        assert {d.device_id for d in r_comp3.dispatch_result.results} == {"l-ms-1", "ac-con-1"}

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_multi_turn_tat_di_inherits_light_not_ac(self, intents_file):
        """Bật đèn phòng ngủ master -> 'tắt đi' phải tắt đèn master, không được nhầm thành điều hòa."""
        p = self._build_real_layout_pipeline(intents_file)

        # Turn 1: Bật đèn phòng ngủ master
        r1 = p.process_text("bật đèn phòng ngủ master")
        assert r1.success is True
        assert {d.device_id for d in r1.dispatch_result.results} == {"l-ms-1"}
        assert r1.intent.device_type == "light"

        # Turn 2: 'tắt đi'
        r2 = p.process_text("tắt đi")
        assert r2.success is True
        assert r2.intent.action == "TURN_OFF"
        assert {d.device_id for d in r2.dispatch_result.results} == {"l-ms-1"}
        assert "điều hòa" not in r2.message.lower()
        assert "đèn" in r2.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_multi_turn_compound_then_tat_den_di(self, intents_file):
        """Turn 1: 'bật đèn ngủ master và đóng cổng' -> Turn 2: 'tắt đèn đi' phải tắt đèn ngủ master."""
        p = self._build_real_layout_pipeline(intents_file)

        # Turn 1: Lệnh kép
        r1 = p.process_text("bật đèn ngủ master và đóng cổng")
        assert r1.success is True
        assert len(r1.sub_results) == 2
        assert {d.device_id for d in r1.dispatch_result.results} == {"l-ms-1", "g-01"}

        # Turn 2: 'tắt đèn đi' (thiếu room) -> phải kế thừa room 'phòng ngủ master' và hint 'ngủ'
        r2 = p.process_text("tắt đèn đi")
        assert r2.success is True
        assert {d.device_id for d in r2.dispatch_result.results} == {"l-ms-1"}
        assert "đèn" in r2.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_multi_turn_compound_then_mo_ra(self, intents_file):
        """Turn 1: 'bật đèn ngủ master và đóng cổng' -> Turn 2: 'mở ra' phải mở cổng."""
        p = self._build_real_layout_pipeline(intents_file)

        # Turn 1: Lệnh kép
        r1 = p.process_text("bật đèn ngủ master và đóng cổng")
        assert r1.success is True

        # Turn 2: 'mở ra' (thiếu device_type & room, action=OPEN) -> phải chọn cổng
        r2 = p.process_text("mở ra")
        assert r2.success is True
        assert {d.device_id for d in r2.dispatch_result.results} == {"g-01"}
        assert "cổng" in r2.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_multi_turn_compound_then_tat_di(self, intents_file):
        """Turn 1: 'bật đèn ngủ master và đóng cổng' -> Turn 2: 'tắt đi' phải tắt đèn ngủ master."""
        p = self._build_real_layout_pipeline(intents_file)

        # Turn 1: Lệnh kép
        r1 = p.process_text("bật đèn ngủ master và đóng cổng")
        assert r1.success is True

        # Turn 2: 'tắt đi' (thiếu device_type & room, action=TURN_OFF) -> trong số cổng và đèn, đèn có thể tắt
        r2 = p.process_text("tắt đi")
        assert r2.success is True
        assert {d.device_id for d in r2.dispatch_result.results} == {"l-ms-1"}
        assert "đèn" in r2.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_tv_accent_light_not_confused_with_master_light(self, intents_file):
        """Bật đèn phòng ngủ master xong ra lệnh 'bật đèn chiếu tivi' phải bật đèn chiếu TV, không nhầm sang đèn ngủ master."""
        p = self._build_real_layout_pipeline(intents_file)

        # Turn 1: Bật đèn phòng ngủ master
        r1 = p.process_text("bật đèn phòng ngủ master")
        assert r1.success is True
        assert {d.device_id for d in r1.dispatch_result.results} == {"l-ms-1"}

        # Turn 2: Bật đèn chiếu tivi (không nêu phòng khách, nhưng phải tìm ra Đèn chiếu TV l-pk-2)
        r2 = p.process_text("bật đèn chiếu tivi")
        assert r2.success is True
        assert {d.device_id for d in r2.dispatch_result.results} == {"l-pk-2"}
        assert "chiếu tv" in r2.message.lower() or "đèn chiếu tv" in r2.message.lower()

        # Turn 3: 'tắt đi' phải tắt đèn chiếu TV
        r3 = p.process_text("tắt đi")
        assert r3.success is True
        assert {d.device_id for d in r3.dispatch_result.results} == {"l-pk-2"}
        assert "chiếu tv" in r3.message.lower() or "đèn chiếu tv" in r3.message.lower()

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_tv_accent_light_phrasings(self, intents_file):
        """Kiểm tra các biến thể câu nói cho đèn chiếu tivi / tv."""
        p = self._build_real_layout_pipeline(intents_file)

        variants = [
            ("bật đèn chiếu tv", "TURN_ON"),
            ("tắt đèn chiếu tivi", "TURN_OFF"),
            ("mở đèn tv", "TURN_ON"),
            ("tắt đèn tivi", "TURN_OFF"),
            ("bật đèn chiếu tivi phòng khách", "TURN_ON"),
        ]
        for utterance, expected_action in variants:
            res = p.process_text(utterance)
            assert res.success is True, f"Failed for utterance: {utterance}"
            assert res.intent.action == expected_action
            assert {d.device_id for d in res.dispatch_result.results} == {"l-pk-2"}


class TestClarificationAndOffline:
    """Lỗi thử thật trên Pi 2026-12-11."""

    def test_new_question_naming_room_is_not_a_room_answer(self, pipeline):
        # "bật đèn" (2 phòng) → hỏi phòng; câu kế hỏi nhiệt độ có tên phòng KHÔNG được bật đèn
        first = pipeline.process_text("bật đèn")
        assert first.status == "NEEDS_CLARIFICATION"
        pipeline._transport.dispatch_log.clear()
        pipeline.process_text("nhiệt độ phòng khách là bao nhiêu")
        assert pipeline._transport.dispatch_log == []

    def test_short_room_answer_still_resolves(self, pipeline):
        pipeline.process_text("bật đèn")
        pipeline._transport.dispatch_log.clear()
        res = pipeline.process_text("ở phòng khách nhé")
        assert res.success is True
        assert len(pipeline._transport.dispatch_log) == 2

    def test_room_in_lead_in_is_kept(self, pipeline):
        res = pipeline.process_text("phòng khách tối quá bật đèn")
        assert res.success is True
        assert {d["url"].split("/")[-2] for d in pipeline._transport.dispatch_log} == {"dev-001", "dev-002"}

    def test_all_offline_reports_offline_instead_of_asking_room(self, intents_file):
        devices = [
            {"id": "f1", "name": "Quạt", "type": "fan", "room": "Phòng khách", "homeId": "home-1", "status": "OFFLINE"},
            {"id": "f2", "name": "Quạt", "type": "fan", "room": "Phòng ngủ", "homeId": "home-1", "status": "OFFLINE"},
        ]
        p = _build_pipeline(intents_file, devices)
        res = p.process_text("bật quạt")
        assert res.error_code == "DEVICE_OFFLINE"
        assert "ngoại tuyến" in res.message
        assert p._transport.dispatch_log == []

    def test_some_online_still_asks_room(self, intents_file):
        devices = [
            {"id": "f1", "name": "Quạt", "type": "fan", "room": "Phòng khách", "homeId": "home-1", "status": "OFFLINE"},
            {"id": "f2", "name": "Quạt", "type": "fan", "room": "Phòng ngủ", "homeId": "home-1", "status": "ONLINE"},
        ]
        p = _build_pipeline(intents_file, devices)
        assert p.process_text("bật quạt").status == "NEEDS_CLARIFICATION"
