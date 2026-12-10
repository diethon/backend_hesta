"""
HESTA Voice Service — Test Dispatcher
Integration test cho dispatcher.py (Mục 11)

Test:
- Đúng header X-Internal-Api-Key
- Đúng payload
- Test trường hợp bị từ chối (401/403)
- Batch dispatch cho nhiều thiết bị
"""

from unittest.mock import patch

import httpx
import pytest

from app.dispatcher import Dispatcher, DispatchConfig, DispatchResult, DispatchBatchResult


# --- Fixtures ---

def make_mock_transport(
    status_code: int = 200,
    response_body: dict | None = None,
    require_api_key: bool = True,
    expected_api_key: str = "test-key-123",
) -> httpx.MockTransport:
    """Tạo mock transport cho httpx.Client mô phỏng Spring Boot."""

    def handler(request: httpx.Request) -> httpx.Response:
        # Kiểm tra auth
        if require_api_key:
            api_key = request.headers.get("X-Internal-Api-Key", "")
            if not api_key:
                return httpx.Response(401, json={"error": "Missing API key"})
            if api_key != expected_api_key:
                return httpx.Response(403, json={"error": "Invalid API key"})

        body = response_body or {"status": "ok", "message": "Action executed"}
        return httpx.Response(status_code, json=body)

    return httpx.MockTransport(handler)


@pytest.fixture
def config():
    return DispatchConfig(base_url="http://localhost:8080")


@pytest.fixture
def dispatcher(config):
    transport = make_mock_transport()
    client = httpx.Client(base_url=config.base_url, transport=transport)
    return Dispatcher(config=config, http_client=client)


# --- Tests ---

class TestDispatchSingle:
    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_dispatch_success(self, dispatcher):
        result = dispatcher.dispatch("dev-001", "TURN_ON")
        assert result.success is True
        assert result.device_id == "dev-001"
        assert result.status_code == 200
        assert result.duration_ms > 0

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_dispatch_with_parameters(self, config):
        """Gửi action có tham số (VD: nhiệt độ)."""
        received_payload = {}

        def handler(request: httpx.Request) -> httpx.Response:
            import json
            nonlocal received_payload
            received_payload = json.loads(request.content)
            return httpx.Response(200, json={"status": "ok"})

        transport = httpx.MockTransport(handler)
        client = httpx.Client(base_url=config.base_url, transport=transport)
        dispatcher = Dispatcher(config=config, http_client=client)

        result = dispatcher.dispatch("dev-005", "SET_TEMPERATURE", {"temperature": 25})
        assert result.success is True
        assert received_payload["action"] == "SET_TEMPERATURE"
        assert received_payload["parameters"]["temperature"] == 25

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "wrong-key"})
    def test_dispatch_wrong_api_key(self, config):
        """API key sai → 403."""
        transport = make_mock_transport(expected_api_key="correct-key")
        client = httpx.Client(base_url=config.base_url, transport=transport)
        dispatcher = Dispatcher(config=config, http_client=client)

        result = dispatcher.dispatch("dev-001", "TURN_ON")
        assert result.success is False
        assert result.status_code == 403

    @patch.dict("os.environ", {}, clear=True)
    def test_dispatch_missing_api_key(self, config):
        """Thiếu API key → 401."""
        transport = make_mock_transport()
        client = httpx.Client(base_url=config.base_url, transport=transport)
        dispatcher = Dispatcher(config=config, http_client=client)

        result = dispatcher.dispatch("dev-001", "TURN_ON")
        assert result.success is False
        assert result.status_code == 401

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_dispatch_server_error(self, config):
        """Server trả 500 → dispatch failed."""
        transport = make_mock_transport(status_code=500)
        client = httpx.Client(base_url=config.base_url, transport=transport)
        dispatcher = Dispatcher(config=config, http_client=client)

        result = dispatcher.dispatch("dev-001", "TURN_ON")
        assert result.success is False
        assert result.status_code == 500

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_dispatch_connection_error(self, config):
        """Không kết nối được → error message."""
        dispatcher = Dispatcher(config=DispatchConfig(
            base_url="http://localhost:99999",
            request_timeout_seconds=1.0,
        ))

        result = dispatcher.dispatch("dev-001", "TURN_ON")
        assert result.success is False
        assert result.error_message != ""

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_correct_endpoint_url(self, config):
        """Endpoint URL phải chứa device_id."""
        requested_url = ""

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal requested_url
            requested_url = str(request.url)
            return httpx.Response(200, json={"status": "ok"})

        transport = httpx.MockTransport(handler)
        client = httpx.Client(base_url=config.base_url, transport=transport)
        dispatcher = Dispatcher(config=config, http_client=client)

        dispatcher.dispatch("abc-123", "TURN_ON")
        assert "abc-123" in requested_url
        assert "/internal/devices/" in requested_url


class TestDispatchBatch:
    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_batch_all_success(self, dispatcher):
        """Dispatch cho 3 thiết bị, tất cả thành công."""
        batch = dispatcher.dispatch_batch(
            ["dev-001", "dev-002", "dev-003"],
            "TURN_ON",
        )
        assert batch.total_devices == 3
        assert batch.successful_count == 3
        assert batch.failed_count == 0
        assert batch.all_success is True
        assert batch.total_duration_ms > 0

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_batch_partial_failure(self, config):
        """1 trong 3 thiết bị fail."""
        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            if call_count == 2:  # Thiết bị thứ 2 fail
                return httpx.Response(500, json={"error": "Device offline"})
            return httpx.Response(200, json={"status": "ok"})

        transport = httpx.MockTransport(handler)
        client = httpx.Client(base_url=config.base_url, transport=transport)
        dispatcher = Dispatcher(config=config, http_client=client)

        batch = dispatcher.dispatch_batch(
            ["dev-001", "dev-002", "dev-003"],
            "TURN_ON",
        )
        assert batch.total_devices == 3
        assert batch.successful_count == 2
        assert batch.failed_count == 1
        assert batch.all_success is False

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_batch_empty_list(self, dispatcher):
        batch = dispatcher.dispatch_batch([], "TURN_ON")
        assert batch.total_devices == 0
        assert batch.successful_count == 0

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key-123"})
    def test_batch_parallel_execution(self, config):
        """Kiểm tra batch dispatch chạy song song (parallel) thay vì tuần tự."""
        import time

        def slow_handler(request: httpx.Request) -> httpx.Response:
            time.sleep(0.08)  # Mỗi request tốn 80ms
            return httpx.Response(200, json={"status": "ok"})

        transport = httpx.MockTransport(slow_handler)
        client = httpx.Client(base_url=config.base_url, transport=transport)
        dispatcher = Dispatcher(config=config, http_client=client)

        t_start = time.perf_counter()
        batch = dispatcher.dispatch_batch(
            ["dev-1", "dev-2", "dev-3", "dev-4"],
            "TURN_ON",
        )
        total_time = time.perf_counter() - t_start

        assert batch.total_devices == 4
        assert batch.all_success is True
        # Nếu tuần tự: 4 * 0.08 = 0.32s. Nếu song song: < 0.25s
        assert total_time < 0.25, f"Expected parallel batch < 0.25s, but took {total_time:.3f}s"


class TestDispatchBatchResultMessages:
    def test_summary_single_success(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=1, failed_count=0
        )
        msg = batch.summary_message("TURN_ON", "light", "phòng khách")
        assert "bật" in msg
        assert "đèn" in msg
        assert "phòng khách" in msg

    def test_summary_multiple_success(self):
        """Mục 2.4 bước 3: 'Đã bật 2 đèn phòng khách'."""
        batch = DispatchBatchResult(
            total_devices=2, successful_count=2, failed_count=0
        )
        msg = batch.summary_message("TURN_ON", "light", "phòng khách")
        assert "2" in msg
        assert "đèn" in msg

    def test_summary_partial_failure(self):
        batch = DispatchBatchResult(
            total_devices=3, successful_count=2, failed_count=1
        )
        msg = batch.summary_message("TURN_OFF", "light", "phòng khách")
        assert "2/3" in msg
        assert "lỗi" in msg

    def test_summary_all_failed(self):
        batch = DispatchBatchResult(
            total_devices=2, successful_count=0, failed_count=2
        )
        msg = batch.summary_message("TURN_ON", "fan")
        assert "không thể" in msg.lower()

    def test_summary_no_room(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=1, failed_count=0
        )
        msg = batch.summary_message("TURN_ON", "light")
        assert "đèn" in msg
        # Không có tên phòng

    def test_summary_led_rgb(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=1, failed_count=0
        )
        msg_led = batch.summary_message("TURN_ON", "led_rgb", "phòng khách", pattern="bật đèn led")
        assert "bật" in msg_led
        assert "đèn LED" in msg_led
        assert "phòng khách" in msg_led

        msg_rgb = batch.summary_message("TURN_OFF", "led_rgb", "phòng ngủ", pattern="tắt đèn rgb")
        assert "tắt" in msg_rgb
        assert "đèn RGB" in msg_rgb
        assert "phòng ngủ" in msg_rgb

    def test_summary_set_color(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=1, failed_count=0
        )
        msg = batch.summary_message(
            "SET_COLOR", "led_rgb", "phòng khách",
            parameters={"color": "đỏ", "r": 255, "g": 0, "b": 0},
            pattern="đổi màu đèn led sang màu đỏ"
        )
        assert "đổi màu" in msg
        assert "màu đỏ" in msg
        assert "đèn LED" in msg

    def test_summary_night_light(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=1, failed_count=0
        )
        msg = batch.summary_message("TURN_ON", "light", "phòng ngủ", pattern="bật đèn ngủ")
        assert "bật" in msg
        assert "đèn ngủ" in msg

    def test_summary_mode(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=1, failed_count=0
        )
        msg = batch.summary_message(
            "SET_COLOR", "led_rgb", "phòng ngủ",
            parameters={"mode": "Chơi game", "r": 0, "g": 255, "b": 128},
            pattern="bật đèn led phòng ngủ chế độ chơi game"
        )
        assert "bật" in msg
        assert "chế độ Chơi game" in msg
        assert "phòng ngủ" in msg

    def test_summary_all_devices(self):
        batch = DispatchBatchResult(
            total_devices=3, successful_count=3, failed_count=0
        )
        msg = batch.summary_message("TURN_OFF", "all", "phòng ngủ", pattern="tắt tất cả thiết bị phòng ngủ")
        assert "tắt" in msg
        assert "tất cả 3 thiết bị" in msg
        assert "phòng ngủ" in msg

        batch_house = DispatchBatchResult(
            total_devices=7, successful_count=7, failed_count=0
        )
        msg_house = batch_house.summary_message("TURN_OFF", "all", None, pattern="tắt cả nhà")
        assert "tắt" in msg_house
        assert "tất cả 7 thiết bị trong nhà" in msg_house

        batch_fans = DispatchBatchResult(
            total_devices=2, successful_count=2, failed_count=0
        )
        msg_fans = batch_fans.summary_message("TURN_OFF", "fan", None, pattern="tắt tất cả quạt")
        assert "tất cả 2 quạt trong nhà" in msg_fans

    def test_summary_access_denied(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=0, failed_count=1,
            results=[DispatchResult(device_id="d-1", success=False, status_code=403, error_code="ACCESS_DENIED")]
        )
        msg = batch.summary_message("TURN_ON", "light", "phòng ngủ")
        assert "Bạn không có quyền bật đèn phòng ngủ." in msg

    def test_summary_device_offline(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=0, failed_count=1,
            results=[DispatchResult(device_id="d-1", success=False, status_code=200, error_code="DEVICE_OFFLINE")]
        )
        msg = batch.summary_message("TURN_ON", "light", "phòng ngủ")
        assert "hiện đang ngoại tuyến hoặc chưa kết nối" in msg

    def test_summary_gateway_disconnected(self):
        batch = DispatchBatchResult(
            total_devices=1, successful_count=0, failed_count=1,
            results=[DispatchResult(device_id="d-1", success=False, status_code=200, error_code="GATEWAY_DISCONNECTED")]
        )
        msg = batch.summary_message("TURN_ON", "fan", "phòng khách")
        assert "Không thể kết nối đến Gateway" in msg

    def test_summary_curtain_messages(self):
        batch = DispatchBatchResult(total_devices=1, successful_count=1, failed_count=0)

        # Mở rèm
        msg1 = batch.summary_message("OPEN", "curtain", "phòng khách", pattern="mở rèm")
        assert msg1 == "Đã mở rèm phòng khách"

        # Mở rèm cửa
        msg2 = batch.summary_message("OPEN", "curtain", "phòng khách", pattern="mở rèm cửa")
        assert msg2 == "Đã mở rèm cửa phòng khách"

        # Bật rèm cửa
        msg3 = batch.summary_message("OPEN", "curtain", "phòng ngủ", pattern="bật rèm cửa")
        assert msg3 == "Đã bật rèm cửa phòng ngủ"

        # Đóng rèm
        msg4 = batch.summary_message("CLOSE", "curtain", "phòng khách", pattern="đóng rèm")
        assert msg4 == "Đã đóng rèm phòng khách"

        # Tắt rèm cửa
        msg5 = batch.summary_message("CLOSE", "curtain", "phòng ngủ", pattern="tắt rèm cửa")
        assert msg5 == "Đã tắt rèm cửa phòng ngủ"

        # Dừng rèm cửa
        msg6 = batch.summary_message("STOP", "curtain", "phòng khách", pattern="dừng rèm cửa")
        assert msg6 == "Đã dừng rèm cửa phòng khách"

    def test_summary_partial_rbac_denied_does_not_say_error(self):
        """Khi 3 đèn thành công và 3 đèn còn lại bị từ chối quyền (403/404), không được báo 'thiết bị lỗi'."""
        batch = DispatchBatchResult(
            total_devices=6,
            successful_count=3,
            failed_count=3,
            results=[
                DispatchResult(device_id="d-1", success=True, status_code=200),
                DispatchResult(device_id="d-2", success=True, status_code=200),
                DispatchResult(device_id="d-3", success=True, status_code=200),
                DispatchResult(device_id="d-4", success=False, status_code=403, error_code="ACCESS_DENIED"),
                DispatchResult(device_id="d-5", success=False, status_code=404, error_code="ACCESS_DENIED"),
                DispatchResult(device_id="d-6", success=False, status_code=404, error_code="ACCESS_DENIED"),
            ],
        )
        msg = batch.summary_message("TURN_ON", "light", None, pattern="bật toàn bộ đèn")
        assert msg == "Đã bật 3 đèn trong nhà trong phạm vi quyền của bạn"
        assert "lỗi" not in msg.lower()
        assert "3/6" not in msg

    def test_summary_partial_mixed_denied_and_offline(self):
        """Phân tách rõ giữa thiết bị không có quyền và thiết bị ngoại tuyến."""
        batch = DispatchBatchResult(
            total_devices=5,
            successful_count=2,
            failed_count=3,
            results=[
                DispatchResult(device_id="d-1", success=True, status_code=200),
                DispatchResult(device_id="d-2", success=True, status_code=200),
                DispatchResult(device_id="d-3", success=False, status_code=403, error_code="ACCESS_DENIED"),
                DispatchResult(device_id="d-4", success=False, status_code=404, error_code="ACCESS_DENIED"),
                DispatchResult(device_id="d-5", success=False, status_code=200, error_code="DEVICE_OFFLINE"),
            ],
        )
        msg = batch.summary_message("TURN_OFF", "light", None, pattern="tắt toàn bộ đèn")
        assert "2 thiết bị không có quyền" in msg
        assert "1 thiết bị ngoại tuyến" in msg
        assert "thiết bị lỗi" not in msg

    @patch.dict("os.environ", {"INTERNAL_API_KEY": "test-key"})
    def test_dispatch_404_with_user_id_maps_to_access_denied(self):
        """Backend fail-closed trả 404 cho thiết bị NONE của CUSTOM member -> map sang ACCESS_DENIED."""
        transport = make_mock_transport(
            status_code=404,
            response_body={"code": 1102, "message": "Device not found"},
            expected_api_key="test-key",
        )
        client = httpx.Client(base_url="http://localhost:8080", transport=transport)
        d = Dispatcher(DispatchConfig(base_url="http://localhost:8080"), http_client=client)
        res = d.dispatch("dev-hidden", "TURN_ON", user_id="member-123")
        assert res.success is False
        assert res.status_code == 404
        assert res.error_code == "ACCESS_DENIED"


def test_summary_uses_device_own_name_when_called_by_name():
    # LED RGB đặt tên "quạt": người dùng nói "bật quạt phòng ngủ" → trả lời bằng tên, không "đèn LED RGB"
    batch = DispatchBatchResult(total_devices=1, successful_count=1, failed_count=0)
    msg = batch.summary_message("TURN_ON", "led_rgb", "phòng ngủ", name_override="quạt")
    assert msg == "Đã bật quạt phòng ngủ"
    off = DispatchBatchResult(total_devices=1, successful_count=0, failed_count=1,
                              results=[DispatchResult(device_id="x", success=False, error_code="DEVICE_OFFLINE")])
    assert off.summary_message("TURN_ON", "led_rgb", "phòng ngủ", name_override="quạt").startswith("Quạt phòng ngủ hiện đang ngoại tuyến")
