"""
HESTA Voice — Bộ đề thử thực địa (5 người miền Trung, 2026-12): 43 lệnh cố định kèm ĐÁP ÁN.

Đáp án viết tay theo thiết bị thật của nhà mẫu (recordings/regression/inventory.json, chỉ nhà 37fd02b2…),
KHÔNG lấy từ kết quả pipeline, để chấm được cả lỗi hiểu lệnh (NLU) chứ không chỉ lỗi nghe (STT).

Mỗi lệnh:
  must  — các thao tác BẮT BUỘC phải có: (tên thiết bị, hành động[|hành động khác], tham số con)
  may   — thao tác được phép có thêm (VD "đèn phòng khách" bật luôn đèn chiếu TV cùng phòng)
  reply — lệnh không điều khiển ngay (hẹn giờ, hỏi trạng thái): mọi từ khóa phải có trong câu trả lời

Dùng chung cho scripts/collect_eval_set.py --only field|field2 và scripts/score_field_test.py.
"""
from __future__ import annotations

import re
import unicodedata

ON, OFF = "TURN_ON", "TURN_OFF"
SCENE = "EXEC"

# (id, nhóm, câu nói, must, may, reply)
_RAW: list[tuple] = [
    # --- Bật/tắt 1 thiết bị (tên thiết bị thật trong nhà) ---
    ("F01", "co_ban", "bật đèn phòng khách", [("Đèn phòng khách", ON)], [("Đèn chiếu TV", ON)], None),
    ("F02", "co_ban", "tắt đèn phòng bếp", [("Đèn phòng bếp", OFF)], [], None),
    ("F03", "co_ban", "bật đèn ngủ master", [("Đèn ngủ master", ON)], [], None),
    ("F04", "co_ban", "tắt đèn garage", [("Đèn garage", OFF)], [], None),
    ("F05", "co_ban", "bật đèn chiếu TV", [("Đèn chiếu TV", ON)], [], None),
    ("F06", "co_ban", "bật quạt phòng khách", [("Quạt phòng khách", ON)], [], None),
    ("F07", "co_ban", "tắt TV", [("TV", OFF)], [], None),
    ("F08", "co_ban", "bật máy tính", [("Máy tính", ON)], [], None),
    ("F09", "co_ban", "tắt máy bơm nước", [("Máy bơm nước", OFF)], [], None),
    ("F10", "co_ban", "tắt ổ cắm phòng ngủ của con", [("Ổ Cắm Thông Minh HESTA PowerPlug v1", OFF)], [], None),
    ("F11", "co_ban", "bật điều hòa DAIKIN", [("Điều hòa DAIKIN", ON)], [], None),
    ("F12", "co_ban", "bật đèn led RGB phòng con", [("Đèn led RGB phòng con", ON)], [], None),
    # --- Rèm / cửa ---
    ("F13", "rem_cua", "mở rèm phòng ngủ", [("Rèm phòng ngủ", "OPEN|TURN_ON")], [], None),
    ("F14", "rem_cua", "đóng rèm phòng ngủ", [("Rèm phòng ngủ", "CLOSE|TURN_OFF")], [], None),
    ("F15", "rem_cua", "mở cửa cuốn", [("Cửa cuốn", "OPEN|TURN_ON")], [], None),
    ("F16", "rem_cua", "đóng cửa chính phòng khách", [("Cửa chính phòng khách", "CLOSE|TURN_OFF")], [], None),
    # --- Có giá trị ---
    ("F17", "gia_tri", "chỉnh điều hòa 25 độ", [("Điều hòa DAIKIN", "SET_TEMPERATURE", {"temperature": 25})], [], None),
    ("F18", "gia_tri", "tăng nhiệt độ điều hòa lên 2 độ",
     [("Điều hòa DAIKIN", "INCREASE_TEMPERATURE", {"amount": 2})], [], None),
    ("F19", "gia_tri", "đặt độ sáng đèn ngủ master 50 phần trăm",
     [("Đèn ngủ master", "SET_BRIGHTNESS", {"brightness": 50})], [], None),
    ("F20", "gia_tri", "đổi màu đèn led RGB phòng con sang màu đỏ",
     [("Đèn led RGB phòng con", "SET_COLOR", {"color": "đỏ"})], [], None),
    ("F21", "gia_tri", "giảm độ sáng đèn ngủ master", [("Đèn ngủ master", "DECREASE_BRIGHTNESS")], [], None),
    # --- Nhiều thiết bị trong 1 câu ---
    ("F22", "nhieu", "bật đèn phòng khách và bật quạt phòng khách",
     [("Đèn phòng khách", ON), ("Quạt phòng khách", ON)], [("Đèn chiếu TV", ON)], None),
    ("F23", "nhieu", "tắt TV và tắt đèn chiếu TV", [("TV", OFF), ("Đèn chiếu TV", OFF)], [], None),
    ("F24", "nhieu", "đóng cửa cuốn và tắt đèn garage",
     [("Cửa cuốn", "CLOSE|TURN_OFF"), ("Đèn garage", OFF)], [], None),
    ("F25", "nhieu", "mở rèm phòng ngủ và tắt đèn ngủ master",
     [("Rèm phòng ngủ", "OPEN|TURN_ON"), ("Đèn ngủ master", OFF)], [], None),
    ("F26", "nhieu", "bật đèn phòng bếp rồi tắt đèn phòng khách",
     [("Đèn phòng bếp", ON), ("Đèn phòng khách", OFF)], [("Đèn chiếu TV", OFF)], None),
    # --- Kịch bản ---
    ("F27", "kich_ban", "bật kịch bản Chúc ngủ ngon", [("Scene:Chúc ngủ ngon(ACTIVATE)", SCENE)], [], None),
    ("F28", "kich_ban", "chạy kịch bản Về nhà", [("Scene:Về nhà(ACTIVATE)", SCENE)], [], None),
    ("F29", "kich_ban", "tôi đi ngủ đây", [("Scene:Chúc ngủ ngon(ACTIVATE)", SCENE)], [], None),
    # --- Hẹn giờ ---
    ("F30", "hen_gio", "sau 10 phút tắt quạt phòng khách", [], [], ["hẹn giờ", "quạt", "10 phút"]),
    ("F31", "hen_gio", "20 phút nữa tắt điều hòa", [], [], ["hẹn giờ", "điều hòa", "20 phút"]),
    # --- Hỏi trạng thái ---
    ("F32", "hoi", "nhiệt độ phòng khách là bao nhiêu", [], [], ["nhiệt độ"]),
    ("F33", "hoi", "độ ẩm trong nhà bao nhiêu", [], [], ["độ ẩm"]),
    ("F34", "hoi", "cửa cuốn đang mở hay đóng", [], [], ["cửa cuốn", "đang"]),
    # --- Nói tự nhiên / từ địa phương miền Trung ---
    ("F35", "tu_nhien", "tắt cái đèn phòng khách đi hỉ", [("Đèn phòng khách", OFF)], [("Đèn chiếu TV", OFF)], None),
    ("F36", "tu_nhien", "mở cửa cuốn ra cho tui với", [("Cửa cuốn", "OPEN|TURN_ON")], [], None),
    ("F37", "tu_nhien", "nóng quá bật điều hòa lên đi", [("Điều hòa DAIKIN", ON)], [], None),
    ("F38", "tu_nhien", "tắt giùm cái TV đi", [("TV", OFF)], [], None),
    ("F39", "tu_nhien", "bật cái quạt phòng khách lên coi", [("Quạt phòng khách", ON)], [], None),
    ("F40", "tu_nhien", "răng đèn phòng bếp còn sáng rứa, tắt đi", [("Đèn phòng bếp", OFF)], [], None),
    # --- Thêm theo yêu cầu của Đức (2026-12-21): gọi kịch bản theo số thứ tự / theo ý ---
    ("F41", "kich_ban", "bật kịch bản 1", [("Scene:Chúc ngủ ngon(ACTIVATE)", SCENE)], [], None),   # kịch bản số 1 trong app
    ("F42", "kich_ban", "tôi buồn ngủ quá", [("Scene:Chúc ngủ ngon(ACTIVATE)", SCENE)], [], None),
    ("F43", "tu_nhien", "tôi lạnh quá", [("Điều hòa DAIKIN", "INCREASE_TEMPERATURE|TURN_OFF")], [], None),
]

CATEGORY_NAMES = {
    "co_ban": "Bật/tắt 1 thiết bị", "rem_cua": "Rèm, cửa", "gia_tri": "Có giá trị (nhiệt độ, độ sáng, màu)",
    "nhieu": "Nhiều thiết bị 1 câu", "kich_ban": "Kịch bản", "hen_gio": "Hẹn giờ", "hoi": "Hỏi trạng thái",
    "tu_nhien": "Nói tự nhiên / từ địa phương",
}

CONDITIONS = {
    "c1": "Gần, yên tĩnh: cách mic ~50 cm, không bật TV/quạt",
    "c2": "Xa, có tiếng nền: cách mic ~2 m, bật TV hoặc nhạc vừa nghe",
}


def _op(t: tuple) -> dict:
    return {"device": t[0], "actions": t[1].split("|"), "params": t[2] if len(t) > 2 else {}}


FIELD_COMMANDS: list[dict] = [
    {"id": i, "category": c, "text": txt, "must": [_op(m) for m in must], "may": [_op(m) for m in may],
     "reply": reply}
    for i, c, txt, must, may, reply in _RAW
]
N_FIELD = len(_RAW)
assert N_FIELD == 43 and len({c["id"] for c in FIELD_COMMANDS}) == N_FIELD
BY_ID = {c["id"]: c for c in FIELD_COMMANDS}
BY_TEXT = {c["text"].lower(): c for c in FIELD_COMMANDS}


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFC", (s or "").lower())
    return re.sub(r"\s+", " ", s)


def answer_text(cmd: dict) -> str:
    """Đáp án dạng chữ cho bảng in."""
    if cmd["reply"]:
        return "Trả lời có: " + ", ".join(f"“{k}”" for k in cmd["reply"])
    parts = []
    for op in cmd["must"]:
        p = ", ".join(f"{k}={v}" for k, v in op["params"].items())
        parts.append(f"{op['device']} → {'/'.join(op['actions'])}" + (f" ({p})" if p else ""))
    if cmd["may"]:
        parts.append("được phép thêm: " + "; ".join(op["device"] for op in cmd["may"]))
    return " · ".join(parts)


def _op_matches(op: dict, name: str, action: str, params: dict) -> bool:
    if _fold(op["device"]) != _fold(name) or action not in op["actions"]:
        return False
    for k, v in op["params"].items():
        got = params.get(k)
        if isinstance(v, str):
            if _fold(str(got)) != _fold(v):
                return False
        elif got is None or float(got) != float(v):
            return False
    return True


def judge(cmd: dict, targets: list[tuple[str, str, dict]], message: str, success: bool) -> tuple[bool, str]:
    """So kết quả pipeline với đáp án. targets = [(tên thiết bị, hành động, tham số)]. Trả (đúng?, lý do)."""
    if cmd["reply"]:
        if targets:
            return False, "điều khiển thiết bị trong khi lẽ ra chỉ trả lời/hẹn giờ"
        missing = [k for k in cmd["reply"] if _fold(k) not in _fold(message)]
        return (not missing and success), ("" if not missing else "câu trả lời thiếu: " + ", ".join(missing))
    missing = [op["device"] for op in cmd["must"] if not any(_op_matches(op, *t) for t in targets)]
    extra = [t[0] for t in targets
             if not any(_op_matches(op, *t) for op in cmd["must"] + cmd["may"])]
    reason = "; ".join(x for x in (
        "thiếu: " + ", ".join(missing) if missing else "",
        "thừa/sai: " + ", ".join(extra) if extra else "") if x)
    return (not missing and not extra), reason


def print_sheet() -> None:
    print("| # | Nhóm | Câu nói | Đáp án |\n|---|---|---|---|")
    for c in FIELD_COMMANDS:
        print(f"| {c['id']} | {CATEGORY_NAMES[c['category']]} | {c['text']} | {answer_text(c)} |")


if __name__ == "__main__":
    print_sheet()
