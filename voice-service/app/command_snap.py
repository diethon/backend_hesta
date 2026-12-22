"""
HESTA Voice Service — "Bắt dính lệnh" (command snapping) cho STT offline.

Whisper chạy cục bộ nghe tiếng Việt kém (mất dấu, nhầm âm: "Bật đen phong biếp",
"Mở cửa quán", "Bật tịp bảng chút ngủ ngon"). Nhưng nhà thông minh chỉ có một TẬP LỆNH
HỮU HẠN: (động từ) × (thiết bị/kịch bản đang có trong DB) × (tham số số).

Bước này sinh sẵn toàn bộ câu lệnh hợp lệ từ DeviceDirectory/SceneDirectory, rồi so khớp
mờ (rapidfuzz, trên chuỗi đã bỏ dấu, số được thay bằng <n>) câu Whisper nghe được với tập
đó. Nếu đủ giống → thay bằng câu chuẩn (giữ nguyên các con số người dùng nói).

Chỉ dùng khi câu gốc KHÔNG hiểu được (pipeline trả lỗi), và không bao giờ "bắt dính" câu
phủ định ("đừng / không được / khoan") → không biến "đừng bật đèn" thành "bật đèn".
Thuần CPU, vài ms, không cần mạng.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from rapidfuzz import fuzz, process

from app.text_normalize import strip_vietnamese_tones

logger = logging.getLogger(__name__)

_NUM_RE = re.compile(r"\d+")
_PUNCT_RE = re.compile(r"[^\w\s<>]", re.UNICODE)
# Phủ định & ngoại lệ kiểm tra trên chữ CÓ DẤU ("đừng" và "dừng" bỏ dấu đều thành "dung";
# "trừ ..." không bao giờ được bắt dính thành điều khiển chính phòng bị loại trừ!)
_NEGATION_RE = re.compile(r"\b(?:đừng|không được|không cần|khoan|chưa|chớ|ngoại\s+trừ|trừ)\b", re.IGNORECASE)

# Cụm động từ theo loại thiết bị (chuẩn hoá chữ thường, có dấu)
_ONOFF = ["bật {d}", "tắt {d}"]
_OPENCLOSE = ["mở {d}", "đóng {d}", "dừng {d}"]
_BRIGHT = ["đặt độ sáng {d} {n} phần trăm", "tăng độ sáng {d}", "giảm độ sáng {d}"]
_TEMP = ["chỉnh {d} {n} độ", "đặt nhiệt độ {d} {n} độ", "tăng nhiệt độ {d} lên {n} độ",
         "giảm nhiệt độ {d} xuống {n} độ"]
_COLORS = ["đỏ", "xanh dương", "xanh lá", "vàng", "tím", "hồng", "cam", "trắng"]
_MOODS = ["thư giãn", "đọc sách", "tập trung", "chơi game", "xem phim", "ngủ ngon"]
_TIMER_SUFFIX = ["{c} sau {n} phút", "{c} sau {n} giây", "{c} trong {n} phút rồi tắt"]

_TYPE_TEMPLATES = {
    "light": _ONOFF + _BRIGHT,
    "led_rgb": _ONOFF + _BRIGHT + [f"đổi màu {{d}} sang màu {c}" for c in _COLORS]
    + [f"bật {{d}} chế độ {m}" for m in _MOODS],
    "fan": _ONOFF,
    "air_conditioner": _ONOFF + _TEMP,
    "tv": _ONOFF,
    "computer": _ONOFF,
    "socket": _ONOFF,
    "water_pump": _ONOFF,
    "water_heater": _ONOFF,
    "curtain": _OPENCLOSE,
    "gate": _OPENCLOSE,
    "door_lock": ["mở {d}", "đóng {d}", "khóa {d}"],
}
_NATURAL_PHRASES = [
    "tôi buồn ngủ quá", "buồn ngủ quá", "tôi đi ngủ đây", "chúc ngủ ngon",
    "tôi lạnh quá", "lạnh quá", "tôi nóng quá", "nóng quá", "tối quá", "sáng quá",
    "tôi về nhà rồi", "tôi ra ngoài đây",
    # Chế độ hay dùng (có thể chưa có kịch bản → server trả lời rõ "nhà chưa có kịch bản …")
    "bật chế độ chơi game", "bật chế độ karaoke", "bật chế độ thư giãn", "bật chế độ đọc sách",
    "bật chế độ xem phim", "bật chế độ đi ngủ", "bật chế độ ấm cúng", "bật chế độ tập trung",
]

_TYPE_NOUN = {
    "light": "đèn", "led_rgb": "đèn led", "fan": "quạt", "air_conditioner": "điều hòa", "tv": "tivi", "computer": "máy tính",
    "socket": "ổ cắm", "water_pump": "máy bơm", "water_heater": "bình nóng lạnh", "curtain": "rèm",
    "gate": "cửa cuốn", "door_lock": "cửa",
}


def _key(text: str) -> str:
    """Chuỗi so khớp: bỏ dấu, chữ thường, bỏ dấu câu, số → <n>."""
    s = strip_vietnamese_tones(text.lower()).replace("%", " phan tram ")
    s = _NUM_RE.sub(" <n> ", s)
    s = _PUNCT_RE.sub(" ", s)
    return " ".join(s.split())


@dataclass
class SnapResult:
    text: str          # câu chuẩn đã thay số
    template: str      # câu mẫu khớp
    score: float
    elapsed_ms: float


class CommandSnapper:
    def __init__(self, min_score: float = 78.0, min_margin: float = 0.0):
        self.min_score = min_score
        self.min_margin = min_margin
        self._phrases: list[str] = []     # câu mẫu có dấu, chứa {n} cho số
        self._keys: list[str] = []
        self._signature = None

    # ---- xây tập lệnh ----
    def build(self, devices: list[tuple[str, str, str]], scenes: list[str]) -> None:
        """devices: (tên thiết bị, loại chuẩn, phòng); scenes: tên kịch bản."""
        sig = (tuple(sorted(devices)), tuple(sorted(scenes)))
        if sig == self._signature:
            return
        phrases: set[str] = set()
        for name, dtype, room in devices:
            templates = _TYPE_TEMPLATES.get(dtype)
            if not templates:
                continue
            targets = {name.lower()}
            noun = _TYPE_NOUN.get(dtype)
            if noun:
                targets.add(f"{noun} {room.lower()}".strip() if room else noun)
            for d in targets:
                for t in templates:
                    phrases.add(t.format(d=d, n="{n}"))
        for sc in scenes:
            s = sc.lower()
            for verb in ("bật", "tắt", "chạy"):
                phrases.add(f"{verb} kịch bản {s}")
            phrases.add(f"bật chế độ {s}")
        # Câu tự nhiên ngắn hay bị Whisper nghe sai ("tôi buồn ngủ quá", "lạnh quá"...)
        phrases.update(_NATURAL_PHRASES)
        base = list(phrases)
        for c in base:
            if c.startswith(("bật", "tắt", "mở", "đóng", "chạy")) and "{n}" not in c:
                for suf in _TIMER_SUFFIX:
                    if suf.endswith("rồi tắt") and not c.startswith("bật"):
                        continue
                    phrases.add(suf.format(c=c, n="{n}"))
        self._phrases = sorted(phrases)
        self._keys = [_key(p.replace("{n}", "0")) for p in self._phrases]
        self._signature = sig
        logger.info("Command snapper: %d câu lệnh mẫu", len(self._phrases))

    @property
    def size(self) -> int:
        return len(self._phrases)

    # ---- so khớp ----
    def snap(self, text: str) -> SnapResult | None:
        if not text or not self._phrases:
            return None
        t0 = time.perf_counter()
        k = _key(text)
        if not k or _NEGATION_RE.search(text.lower()):
            return None
        nums = _NUM_RE.findall(text)
        hits = process.extract(k, self._keys, scorer=fuzz.ratio, limit=2)
        if not hits:
            return None
        best_key, score, idx = hits[0]
        margin = score - hits[1][1] if len(hits) > 1 else 100.0
        elapsed = (time.perf_counter() - t0) * 1000
        if score < self.min_score or margin < self.min_margin:
            logger.debug("Snap: không đủ giống (%.0f) '%s' ~ '%s'", score, text, self._phrases[idx])
            return None
        phrase = self._phrases[idx]
        n_slots = phrase.count("{n}")
        if n_slots:
            if len(nums) < n_slots:
                return None  # mẫu cần số nhưng người dùng không nói số → không đoán
            for v in nums[:n_slots]:
                phrase = phrase.replace("{n}", v, 1)
        return SnapResult(text=phrase, template=self._phrases[idx], score=float(score), elapsed_ms=elapsed)
