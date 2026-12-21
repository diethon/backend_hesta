"""Đề thử thực địa: đáp án và cách chấm (scripts/field_test_spec.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from field_test_spec import BY_ID, FIELD_COMMANDS, judge  # noqa: E402


def test_spec_has_43_unique_commands():
    assert len(FIELD_COMMANDS) == 43
    assert len({c["text"] for c in FIELD_COMMANDS}) == 43


def test_judge_must_and_may():
    c = BY_ID["F01"]   # bật đèn phòng khách: được phép bật thêm đèn chiếu TV cùng phòng
    assert judge(c, [("Đèn phòng khách", "TURN_ON", {})], "", True)[0]
    assert judge(c, [("Đèn phòng khách", "TURN_ON", {}), ("Đèn chiếu TV", "TURN_ON", {})], "", True)[0]
    ok, why = judge(c, [("Đèn phòng khách", "TURN_ON", {}), ("TV", "TURN_ON", {})], "", True)
    assert not ok and "TV" in why
    ok, why = judge(c, [("Đèn phòng khách", "TURN_OFF", {})], "", True)
    assert not ok and "thiếu" in why


def test_judge_params_and_alternatives():
    assert judge(BY_ID["F17"], [("Điều hòa DAIKIN", "SET_TEMPERATURE", {"temperature": 25})], "", True)[0]
    assert not judge(BY_ID["F17"], [("Điều hòa DAIKIN", "SET_TEMPERATURE", {"temperature": 26})], "", True)[0]
    assert judge(BY_ID["F16"], [("Cửa chính phòng khách", "TURN_OFF", {})], "", True)[0]
    assert judge(BY_ID["F16"], [("Cửa chính phòng khách", "CLOSE", {})], "", True)[0]


def test_judge_reply_commands():
    c = BY_ID["F30"]   # hẹn giờ: không điều khiển ngay, câu trả lời phải có đủ từ khóa
    assert judge(c, [], "Đã hẹn giờ tắt quạt phòng khách sau 10 phút.", True)[0]
    assert not judge(c, [], "Đã hẹn giờ tắt quạt phòng khách sau 60 phút.", True)[0]
    assert not judge(c, [("Quạt phòng khách", "TURN_OFF", {})], "Đã tắt quạt", True)[0]
