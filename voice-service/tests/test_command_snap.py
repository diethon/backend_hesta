"""Test app/command_snap.py — bắt dính câu Whisper nghe sai vào lệnh hợp lệ (transcript thật 2026-12-01)."""

import pytest

from app.command_snap import CommandSnapper
from app.text_normalize import polish_transcript

DEVICES = [
    ("Cửa cuốn", "gate", "garage"),
    ("Đèn chiếu TV", "light", "phòng khách"),
    ("Đèn phòng khách", "light", "phòng khách"),
    ("Đèn phòng bếp", "light", "phòng bếp"),
    ("Đèn led RGB phòng con", "led_rgb", "phòng ngủ của con"),
    ("Điều hòa DAIKIN", "air_conditioner", "phòng ngủ của con"),
    ("Quạt phòng khách", "fan", "phòng khách"),
    ("Cửa chính phòng khách", "door_lock", "phòng khách"),
    ("TV TCL", "tv", "phòng khách"),
]
SCENES = ["Chúc ngủ ngon", "Về nhà", "test1"]


@pytest.fixture(scope="module")
def snapper():
    s = CommandSnapper()
    s.build(DEVICES, SCENES)
    return s


@pytest.mark.parametrize("heard,expected", [
    ("Mở cửa quán.", "mở cửa cuốn"),
    ("Dừng cửa quán.", "dừng cửa cuốn"),
    ("Bật đen chượu TV", "bật đèn chiếu tv"),
    ("Bực đen phong biếp.", "bật đèn phòng bếp"),
    ("Bật tịp bảng chút ngủ ngon.", "bật kịch bản chúc ngủ ngon"),
    ("Đặt độ sáng đêm phong biệp 60 phút trăm.", "đặt độ sáng đèn phòng bếp 60 phần trăm"),
])
def test_real_mishearings_snap(snapper, heard, expected):
    hit = snapper.snap(polish_transcript(heard))
    assert hit is not None and hit.text.lower() == expected


@pytest.mark.parametrize("text", [
    "đừng bật đèn", "đừng có mở cổng", "không được tắt điều hòa", "khoan hãy mở cửa",
    "bật tủ lạnh", "tắt máy giặt", "mở nhạc lên đi", "đóng cuốn sách", "kết bạn với tôi đi",
    "hôm nay trời đẹp quá", "mấy giờ rồi", "cảm ơn các bạn đã theo dõi", "alo alo 1 2 3",
])
def test_no_snap_for_negation_or_out_of_scope(snapper, text):
    assert snapper.snap(text) is None


def test_number_kept_and_required(snapper):
    hit = snapper.snap("chỉnh điều hoà daikin 23 độ")
    assert hit is not None and "23 độ" in hit.text
    # mẫu cần số mà người dùng không nói số → không đoán
    assert snapper.snap("chỉnh điều hoà daikin độ") is None or "{n}" not in snapper.snap("chỉnh điều hoà daikin độ").text


def test_dung_is_stop_not_negation(snapper):
    # "dừng" (stop) khác "đừng" (đừng làm) dù bỏ dấu đều là "dung"
    assert snapper.snap("Dừng cửa quán.") is not None


def test_rebuild_is_cached(snapper):
    n = snapper.size
    snapper.build(DEVICES, SCENES)
    assert snapper.size == n > 50


@pytest.mark.parametrize("heard,expected", [
    ("Bật biu hoa.", "bật điều hòa"),
    ("Bắt điện hoa.", "tắt điều hòa"),
    ("Đặt độ sá đen chợ TV 60%.", "đặt độ sáng đèn chiếu tv 60 phần trăm"),
])
def test_ac_and_percent_mishearings(snapper, heard, expected):
    text = polish_transcript(heard)
    hit = snapper.snap(text)
    got = (hit.text if hit else text).lower().strip(" .")
    assert got == expected


def test_dien_hoa_not_changed_outside_command():
    assert polish_transcript("tiệm điện hoa gần nhà") == "tiệm điện hoa gần nhà"
