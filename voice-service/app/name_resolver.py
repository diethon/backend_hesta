"""
HESTA Voice Service — Ưu tiên TÊN THIẾT BỊ người dùng tự đặt.

Người dùng có thể đặt tên thiết bị/phòng tuỳ ý, kể cả trùng tên loại khác:
đèn LED tên "quạt", đèn LED tên "cửa cuốn" ở phòng "gara", đèn LED tên "đèn trần"...
Khi đó suy luận theo loại ("quạt" → FAN) sẽ sai hoặc báo "nhà có 2 cổng".

Bước này chạy TRƯỚC intent mapper, chỉ cho câu điều khiển đơn giản
"<động từ> <tên thiết bị> [<phòng>]": nếu khớp ĐÚNG tên 1 thiết bị trong DB (bỏ dấu,
không phân biệt hoa thường; có thể kèm tên phòng) và động từ hợp với loại thiết bị
(mở/đóng/dừng → rèm/cửa cuốn/cửa; bật/tắt → thiết bị bật tắt) → trả intent nhắm đúng
thiết bị đó, dùng loại thật trong DB.

Không xử lý (trả None, để luồng cũ lo): câu phủ định, câu có số/tham số/hẹn giờ/câu kép,
không khớp đúng tên, khớp nhiều thiết bị, hoặc tên chỉ là danh từ loại ("quạt") trong khi
nhà còn thiết bị đúng loại đó khác → để luồng cũ hỏi lại cho chắc.
"""

from __future__ import annotations

import re
from typing import Any

from app.intent import IntentResult
from app.text_normalize import strip_vietnamese_tones

_NEGATION_RE = re.compile(r"\b(?:đừng|không|chưa|khoan|chớ)\b", re.IGNORECASE)
_CMD_RE = re.compile(
    r"^(?:hay\s+)?(bat|tat|mo|dong|dung|khoa|keo)\b"
    r"(?:\s+(?:giup|gium|dum|ho|cho)(?:\s+(?:toi|minh|em|anh|chi|tao))?)?"
    r"(?:\s+cai)?\s+(.+?)"
    r"(?:\s+(?:di|nhe|nha|voi|giup|gium|dum|ho|luon|ngay|a|lai|ra|len))*$"
)
_SKIP_RE = re.compile(r"\d|\b(?:do|mau|sang|sau|trong|va|roi|che do|kich ban|tat ca|toan bo|het|ca nha)\b")

_DB_TO_STD = {
    "light": "light", "led_rgb": "led_rgb", "fan": "fan", "air_conditioner": "air_conditioner",
    "tv": "tv", "smart_plug": "socket", "socket": "socket", "water_pump": "water_pump",
    "water_heater": "water_heater", "curtain": "curtain", "rolling_door": "gate", "gate": "gate",
    "garage_door": "gate", "door": "door_lock", "door_lock": "door_lock", "smart_lock": "door_lock",
}
_OPENABLE = {"curtain", "gate"}
# Danh từ loại chung → loại chuẩn (để phát hiện "bật quạt" khi có cả FAN thật lẫn LED tên "quạt")
_TYPE_NOUNS = {
    "quat": "fan", "den": "light", "dieu hoa": "air_conditioner", "may lanh": "air_conditioner",
    "tivi": "tv", "ti vi": "tv", "tv": "tv", "rem": "curtain", "rem cua": "curtain",
    "cua cuon": "gate", "cong": "gate", "o cam": "socket", "may bom": "water_pump",
    "may tinh": "computer", "may vi tinh": "computer", "pc": "computer",
}


def _norm(s: str) -> str:
    s = strip_vietnamese_tones((s or "").lower())
    s = re.sub(r"[^\w\s]", " ", s)
    return " ".join(s.split())


def _action(verb: str, std: str) -> str | None:
    if std in _OPENABLE:
        return {"mo": "OPEN", "bat": "OPEN", "keo": "OPEN", "dong": "CLOSE", "tat": "CLOSE",
                "dung": "STOP"}.get(verb)
    if std == "door_lock":
        return {"mo": "TURN_ON", "bat": "TURN_ON", "dong": "TURN_OFF", "tat": "TURN_OFF",
                "khoa": "TURN_OFF"}.get(verb)
    return {"bat": "TURN_ON", "mo": "TURN_ON", "tat": "TURN_OFF", "dong": "TURN_OFF"}.get(verb)


def name_first_intent(text: str, raw_devices: list[dict[str, Any]]) -> IntentResult | None:
    if not text or not raw_devices or _NEGATION_RE.search(text):
        return None
    m = _CMD_RE.match(_norm(text))
    if not m:
        return None
    verb, obj = m.group(1), m.group(2).strip()
    if not obj or _SKIP_RE.search(obj):
        return None

    devices = []
    for d in raw_devices:
        std = _DB_TO_STD.get(str(d.get("deviceType", "")).strip().lower())
        if std and d.get("name"):
            devices.append((d, std, _norm(d["name"]), _norm(d.get("roomName") or "")))

    cands = []
    for d, std, n, r in devices:
        forms = {n}
        if r:
            forms |= {f"{n} {r}", f"{n} o {r}", f"{n} trong {r}", f"{n} cua {r}", f"{n} {r.removeprefix('phong ')}"}
        if obj in forms:
            cands.append((d, std, n, r))
    if not cands:
        return None

    wants_open = verb in {"mo", "dong", "dung", "keo"}
    preferred = [c for c in cands if (c[1] in _OPENABLE or c[1] == "door_lock") == wants_open]
    if preferred:
        cands = preferred
    if len(cands) != 1:
        return None
    d, std, n, r = cands[0]

    # Tên chỉ là danh từ loại ("quạt") mà nhà còn thiết bị ĐÚNG loại đó khác → mơ hồ, để luồng cũ hỏi
    noun_type = _TYPE_NOUNS.get(n)
    if noun_type and noun_type != std and obj == n:
        if any(s == noun_type and dd is not d for dd, s, _, _ in devices):
            return None

    # Tên kiểu "<loại> <phòng>" ("Đèn phòng khách") = cách nói theo loại + phòng → luồng cũ xử lý
    # (bật TẤT CẢ đèn trong phòng khách, không chỉ thiết bị trùng tên)
    for noun, ntype in _TYPE_NOUNS.items():
        if n.startswith(noun + " ") and (ntype == std or (ntype == "light" and std == "led_rgb")):
            rest = n[len(noun) + 1:]
            rooms = {rr for _, _, _, rr in devices if rr}
            if rest in rooms or ("phong " + rest) in rooms:
                return None

    action = _action(verb, std)
    if action is None:
        return None
    return IntentResult(
        action=action,
        device_type=std,
        room=(d.get("roomName") or "").lower() or None,
        confidence=99.0,
        matched_pattern=f"tên thiết bị: {d['name']}",
        raw_text=text,
        device_name_hint=d["name"].lower(),
    )
