"""Test app/name_resolver.py — ưu tiên tên thiết bị người dùng tự đặt (dữ liệu DB thật 2026-12-01)."""

import pytest

from app.name_resolver import name_first_intent

DEVS = [
    {"deviceType": "ROLLING_DOOR", "name": "Cửa cuốn", "roomName": "Garage"},
    {"deviceType": "LED_RGB", "name": "cửa cuốn", "roomName": "gara"},
    {"deviceType": "FAN", "name": "Quạt phòng khách", "roomName": "Phòng khách"},
    {"deviceType": "LED_RGB", "name": "quạt", "roomName": "Phòng ngủ"},
    {"deviceType": "LED_RGB", "name": "đèn trần", "roomName": "Phòng khách"},
    {"deviceType": "CURTAIN", "name": "Rèm phòng ngủ", "roomName": "Phòng ngủ master"},
    {"deviceType": "DOOR", "name": "Cửa chính phòng khách", "roomName": "Phòng khách"},
    {"deviceType": "SMOKE_SENSOR", "name": "Cảm biến khói", "roomName": "Phòng khách"},
]


@pytest.mark.parametrize("text,action,dtype,name", [
    ("mở cửa cuốn", "OPEN", "gate", "cửa cuốn"),
    ("dừng cửa cuốn", "STOP", "gate", "cửa cuốn"),
    ("bật cửa cuốn gara", "TURN_ON", "led_rgb", "cửa cuốn"),
    ("tắt cửa cuốn ở gara", "TURN_OFF", "led_rgb", "cửa cuốn"),
    ("bật quạt phòng ngủ", "TURN_ON", "led_rgb", "quạt"),
    ("bật đèn trần", "TURN_ON", "led_rgb", "đèn trần"),
    ("Tắt giúp tôi cái đèn trần đi", "TURN_OFF", "led_rgb", "đèn trần"),

    ("đóng cửa chính phòng khách", "TURN_OFF", "door_lock", "cửa chính phòng khách"),
])
def test_custom_names_resolved(text, action, dtype, name):
    i = name_first_intent(text, DEVS)
    assert i is not None and (i.action, i.device_type, i.device_name_hint) == (action, dtype, name)


@pytest.mark.parametrize("text", [
    "bật quạt",            # LED tên "quạt" + quạt thật → mơ hồ, để luồng cũ hỏi lại
    "bật cửa cuốn",        # LED tên "cửa cuốn" + cửa cuốn thật
    "đừng bật đèn trần",   # phủ định
    "bật đèn trần 50 phần trăm",
    "đổi màu đèn trần sang màu đỏ",
    "bật đèn trần và tắt quạt phòng ngủ",
    "bật cảm biến khói",   # cảm biến không điều khiển
    "bật đèn bàn",         # không có thiết bị tên này
])
def test_not_handled_falls_back(text):
    assert name_first_intent(text, DEVS) is None
