import re
import unicodedata

# Chỉ 5 dấu THANH điệu (không phải dấu cấu trúc nguyên âm như ơ/ư/ô/â/ê/ă)
_TONE_MARKS = {
    "\u0301",  # sắc
    "\u0300",  # huyền
    "\u0309",  # hỏi
    "\u0303",  # ngã
    "\u0323",  # nặng
}

# Các quy tắc tự động sửa lỗi nhận diện âm học STT tiếng Việt (Web Speech API & Whisper)
# Dùng để chuẩn hóa đẹp câu hiển thị trên giao diện (transcript) và lịch sử lệnh.
_TRANSCRIPT_CORRECTIONS: list[tuple[re.Pattern, str]] = [
    # "bật kết bạn ..." / "bật kết bài ..." / "bật dùm cái kết bài ..." / "bật kịch bảng ..." -> "... kịch bản ..."
    (
        re.compile(
            r"\b(bật|mở|chạy|kích\s+hoạt|thực\s+thi|áp\s+dụng|chuyển\s+sang|đổi\s+sang|tắt|dừng|hủy|ngưng|thoát|đóng)"
            r"((?:\s+(?:dùm|giùm|hộ|giúp|cho|tôi|mình|anh|em|chị|cái))*)\s+"
            r"(?:kết\s+bạn|kết\s+bài|kịch\s+bài|kích\s+bài|kết\s+bản|kích\s+bản|kịch\s+bảng|kết\s+bảng|kích\s+bảng|kịch\s+bạn|kịch\s+bãn|kịp\s+bản)\b",
            re.IGNORECASE,
        ),
        r"\1\2 kịch bản",
    ),
    # "nhà có mấy kết bài / kết bạn" / "danh sách kết bài" -> "... kịch bản"
    (
        re.compile(
            r"\b(có\s+mấy|có\s+những|có\s+bao\s+nhiêu|danh\s+sách|liệt\s+kê|xem\s+các|các)\s+"
            r"(?:kết\s+bạn|kết\s+bài|kịch\s+bài|kích\s+bài|kết\s+bản|kích\s+bản|kịch\s+bảng|kết\s+bảng|kích\s+bảng|kịch\s+bạn|kịch\s+bãn|kịp\s+bản)\b",
            re.IGNORECASE,
        ),
        r"\1 kịch bản",
    ),
    # "kịch bảng" / "kích bản" / "kịch bài" / "kích bài" / "kết bản" đứng độc lập
    (re.compile(r"\b(?:kịch\s+bảng|kích\s+bản|kết\s+bảng|kích\s+bảng|kịp\s+bản|kịch\s+bài|kích\s+bài|kết\s+bản|kịch\s+bãn)\b", re.IGNORECASE), "kịch bản"),
    # "tắc đèn" / "bắt đèn" / "ngắt quạt" -> "tắt ..."
    (
        re.compile(
            r"\b(?:tắc|bắt|đắt|bắc)\s+(đèn|quạt|điều\s+hòa|máy\s+lạnh|tivi|ti\s+vi|tv|rèm|cổng|máy\s+bơm|kịch\s+bản|tất\s+cả|toàn\s+bộ|cả\s+nhà)\b",
            re.IGNORECASE,
        ),
        r"tắt \1",
    ),
    # "phòng ngủ mắt tơ / mát tơ / mác tơ" -> "phòng ngủ master"
    (
        re.compile(r"\b(phòng\s+ngủ|phòng|đèn\s+ngủ|đèn)\s+(?:mắt\s+tơ|mát\s+tơ|mác\s+tơ|ma\s+tơ|mất\s+tơ|mết\s+tơ|mắc\s+tơ|bác\s+tơ|mặt\s+tơ)\b", re.IGNORECASE),
        r"\1 master",
    ),
    # "cửa cuống" -> "cửa cuốn"
    (re.compile(r"\bcửa\s+cuống\b", re.IGNORECASE), "cửa cuốn"),
    # "đèn lét / lết / lép" -> "đèn LED"
    (re.compile(r"\bđèn\s+(?:lét|lết|lép)\b", re.IGNORECASE), "đèn LED"),
    # "chế đồ" -> "chế độ"
    (re.compile(r"\bchế\s+đồ\b", re.IGNORECASE), "chế độ"),
    # "đi ngủ sau 2 phút nữa" bị Whisper nghe "sau"→"sáu"/"6" và "phút"→"phục/phúc/cục":
    # "6 2 phục nữa", "6-2 cục nữa", "sáu 2p" -> "sau 2 phút" (log thật 2026-12-01)
    (
        re.compile(r"(?<![\d.,])(?:6|sáu)(?:\s*[-,.]\s*|\s+)(\d+)\s*(?:phút|phục|phúc|phụt|cục|p)(?!\w)", re.IGNORECASE),
        r"sau \1 phút",
    ),
    (
        re.compile(r"(?<![\d.,])(?:6|sáu)(?:\s*[-,.]\s*|\s+)(\d+)\s*(giây|tiếng|giờ)(?!\w)", re.IGNORECASE),
        r"sau \1 \2",
    ),
    # "đi ngu" -> "đi ngủ"
    (re.compile(r"\bđi\s+ngu\b", re.IGNORECASE), "đi ngủ"),
    # Thử thực địa 21/12: model fine-tune nghe "chạy kịch bản" thành "trái/trả/tra kịch bản" (giọng miền
    # Trung: ch/tr, ay/ai lẫn nhau) và bị hiểu thành TẮT kịch bản. Không ai nói "trái kịch bản".
    (re.compile(r"\b(?:trái|trải|trại|trả|tra|trà|chại|trạy|trai)\s+(?=kịch\s+bản\b)", re.IGNORECASE), "chạy "),
    # Câu hỏi "cửa cuốn đang mở hay đóng": STT nghe "hay" thành "hãy"/"ai"/"hai", "đóng" thành "đống"
    (
        re.compile(r"\b(đang\s+(?:mở|đóng))\s+(?:hãy|ai|hai|hây)\s+(?:đóng|đống|mở)\b", re.IGNORECASE),
        lambda m: m.group(1) + " hay " + ("mở" if m.group(1).lower().endswith("đóng") else "đóng"),
    ),
    # Tiếng miền Trung: "răng" = sao, "rứa"/"rớ" = thế/vậy ("răng đèn bếp còn sáng rứa, tắt đi")
    (re.compile(r"^\s*răng\s+", re.IGNORECASE), ""),
    (re.compile(r"\s+(?:rứa|rớ)\b", re.IGNORECASE), ""),
    # "<thiết bị> còn sáng/bật/chạy, tắt đi" -> "tắt <thiết bị>"
    (
        re.compile(
            r"^((?:đèn|quạt|điều\s+hòa|máy\s+lạnh|tivi|ti\s+vi|tv|máy\s+tính|máy\s+bơm|ổ\s+cắm)\b[^,]*?)"
            r"\s+(?:vẫn\s+)?còn\s+(?:sáng|bật|mở|chạy)\s*,?\s*tắt(?:\s+(?:đi|giùm|dùm|luôn|nhé|nha|hộ))*\s*$",
            re.IGNORECASE,
        ),
        r"tắt \1",
    ),
]


# Lỗi Whisper (offline, mic USB/laptop) đo thật 2026-12-01 — chạy TRƯỚC các luật trên.
# Whisper hay mất dấu huyền/hỏi: "đèn"→"đen", "phòng"→"phong", "ngủ"→"nụ/vũ".
_WHISPER_PRE_CORRECTIONS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:phong|fông|phông|phồng|thông|phỏng)(?=\s+(?:ngủ|nụ|vũ|vụ|ngụ|mụ|khách|bếp|biếp|con|tắm)\b)", re.IGNORECASE), "phòng"),
    # "… ngay bây giờ / ngay lập tức" ở cuối vế câu: chỉ là từ nhấn mạnh, bỏ để không hỏng lệnh
    (re.compile(r"\s*,?\s+(?:ngay\s+bây\s+giờ|ngay\s+lập\s+tức|bây\s+giờ\s+luôn|ngay\s+bây\s+giờ\s+luôn)(?=\s*[.!?]?\s*$|\s+và\b|\s*,)",
                re.IGNORECASE), ""),
    (re.compile(r"\bphòng\s+(?:nụ|vũ|vụ|ngụ|ruộng|mụ)\b", re.IGNORECASE), "phòng ngủ"),
    (re.compile(r"\bđêm(?=\s+(?:phòng|phong|ngủ|led|bếp|khách|chiếu|garage|gara)\b)", re.IGNORECASE), "đèn"),
    # "đèn chiếu TV" bị nghe "đen chượu / chợ / chiều / chịu TV"
    (re.compile(r"\b(?:chượu|chợ|chiều|chịu|chiệu|chiêu|chều)(?=\s+(?:tv|ti\s*vi|tivi)\b)", re.IGNORECASE), "chiếu"),
    (re.compile(r"\b(?:cara\s*ok|ca\s+ra\s+ô\s+kê|ka\s*ra\s*ô\s*kê|karaok|cà\s+ra\s+ô\s+kê)\b", re.IGNORECASE), "karaoke"),
    (re.compile(r"\b(?:chế|chề|trơi|chới)\s+game\b", re.IGNORECASE), "chơi game"),
    (re.compile(r"\b(\d+)\s*(?:phút|phục|phúc)\s+(?:nửa|nữa|được)\b", re.IGNORECASE), r"\1 phút nữa"),
    # Bỏ thán từ/từ đệm đầu câu hay lọt vào STT ("ờ bật...", "ở bật...", "ơ tắt...", "à mở...")
    (re.compile(r"^(?:ờ|ở|ơ|à)\s+(?=(?:bật|bậc|bất|bặt|tắt|mở|đóng|dừng|chỉnh|đặt|tăng|giảm|hẹn|kích\s+hoạt|chạy|có\s+bao\s+nhiêu|kiểm\s+tra|xem)\b)",
                re.IGNORECASE), ""),
    # "tắt lên phòng ngủ" / "bật lên phòng khách" -> "tắt/bật đèn phòng ..."
    (re.compile(r"\b(bật|tắt)\s+lên\s+(phòng\b)", re.IGNORECASE), r"\1 đèn \2"),
    # "hẹn như / hẹn giờ cho ..." -> "hẹn giờ ..."
    (re.compile(r"\bhẹn\s+(?:dưa|giừa|dờ|giơ|như)\b", re.IGNORECASE), "hẹn giờ"),
    (re.compile(r"\b(?:bực|bậc|bặt)(?=\s+(?:chế\s+độ|kịch\s+bản|đèn|quạt|điều\s+hòa|rèm|cửa|cổng|máy|tivi|tv))",
                re.IGNORECASE), "bật"),
    (re.compile(r"\b(phòng\s+(?:ngủ\s+)?)của\s+(?:có|còn|cong|cọn)\b", re.IGNORECASE), r"\1của con"),
    (re.compile(r"\b(bật|tắt|mở|đóng)(\s+(?:cho\s+tôi\s+|giùm\s+|dùm\s+)?(?:cái\s+)?)đen\b", re.IGNORECASE), r"\1\2đèn"),
    (re.compile(r"\bđen(?=\s+(?:phòng|ngủ|led|rgb|bếp|khách|chiếu|garage|gara|nhà|ngoài)\b)", re.IGNORECASE), "đèn"),
    # "master" bị nghe thành "má tư / mắt ư / mát tớ / má tươi / bắt ớt"
    (
        re.compile(r"\b(phòng\s+ngủ|đèn\s+ngủ|phòng|đèn)\s+(?:má\s+tư|mắt\s+ư|mắt\s+tư|mát\s+tớ|mát\s+tơ|má\s+tơ|"
                   r"mát\s+tươi|má\s+tươi|mắt\s+tơ|bắt\s+ớt|mát\s+tư|mắc\s+tơ|máp\s+tư|máp\s+tơ|mát\s+tứ|"
                   r"mạc\s+tơ|mấc\s+tơ|mát\s+xtơ|mát\s+tờ|má\s+tô|mát\s+tô|máp\s+tô)\b", re.IGNORECASE),
        r"\1 master",
    ),
    (re.compile(r"\b(?:kết\s+bàn|kịch\s+bạn|kích\s+bạn|kịch\s+bàn|kết\s+bản)\b", re.IGNORECASE), "kịch bản"),
    (re.compile(r"\b(?:chìa\s+đồ|chề\s+độ|chế\s+đổ)\b", re.IGNORECASE), "chế độ"),
    # "điều hòa" bị nghe "biu hoa / điêu hoa / điều hoa / diều hoa"; "điện hoa" chỉ sửa sau động từ điều khiển
    (re.compile(r"\b(?:biu|điêu|điều|diều|điểu|đìu)\s+hoa\b", re.IGNORECASE), "điều hòa"),
    (re.compile(r"\b(bật|tắt|bắt|mở|chỉnh|tăng|giảm)(\s+(?:nhiệt\s+độ\s+)?)điện\s+hoa\b", re.IGNORECASE), r"\1\2điều hòa"),
    # "Bất/Bậc/Hoặc chế độ…" -> "Bật …" (đầu câu, trước tên thiết bị/kịch bản)
    (re.compile(r"^(?:bất|bậc|bặt|hoặc)(?=\s+(?:chế\s+độ|kịch\s+bản|đèn|quạt|điều\s+hòa|máy|ti\s*vi|tv|rèm|cửa|cổng))",
                re.IGNORECASE), "Bật"),
    # Zipformer tiếng Việt nghe "đèn ngủ master" -> "đèn ngũ ma / phòng ngủ ma tư / ma tơ / matơ / bật đèn mát"
    (re.compile(r"\bđèn\s+ngũ\b", re.IGNORECASE), "đèn ngủ"),
    (re.compile(r"\b(phòng\s+ngủ|đèn\s+ngủ|phòng|đèn)\s+(?:ma\s+tư|ma\s+tơ|matơ|ma)\b", re.IGNORECASE), r"\1 master"),
    (re.compile(r"\b(bật|tắt)\s+đèn\s+(?:ngủ\s+)?mát\b(?!\s*(?:mẻ|lạnh|rượi))", re.IGNORECASE), r"\1 đèn ngủ master"),
    # Zipformer nghe tiếng Anh "garage" thành "ga" ("bật đèn ga", "đặt độ sáng đèn ga...")
    (re.compile(r"\bđèn\s+ga\b(?!\s*(?:bếp|bình))", re.IGNORECASE), "đèn garage"),
    # Zipformer nghe "độ sáng đèn phòng khách" -> "đạt độ sáng đề phòng khách"
    (re.compile(r"\bđạt\s+(độ\s+sáng)\b", re.IGNORECASE), r"đặt \1"),
    (re.compile(r"\b(độ\s+sáng)\s+đề(?=\s+(?:phòng|ngủ|khách|bếp|chiếu|led|gara|garage)\b)", re.IGNORECASE), r"\1 đèn"),
    # "độ sáng … 60 phút / 60 phút trăm / 60 phần" -> "60 phần trăm" (Whisper nhầm "phần trăm")
    (re.compile(r"(độ\s+sáng\b[^\d]*\d+)\s*(?:phút\s+trăm|phút|phần(?!\s+trăm))", re.IGNORECASE), r"\1 phần trăm"),
    # "20G" -> "20 giây"
    (re.compile(r"(\d+)\s*G\b"), r"\1 giây"),
]

# Câu chỉ nói tên chế độ/kịch bản ("Chế độ đi ngủ.") → hiểu là bật
_BARE_SCENE_RE = re.compile(r"^(chế\s+độ|kịch\s+bản)\b", re.IGNORECASE)


def polish_transcript(text: str) -> str:
    """Chuẩn hóa câu transcript hiển thị cho người dùng (khắc phục lỗi STT nghe nhầm như 'bật kết bạn' -> 'bật kịch bản')."""
    if not text:
        return text
    cleaned = re.sub(r"\s+", " ", text).strip()
    for pat, repl in _WHISPER_PRE_CORRECTIONS:
        cleaned = pat.sub(repl, cleaned)
    if _BARE_SCENE_RE.match(cleaned):
        cleaned = "bật " + cleaned[0].lower() + cleaned[1:]
    for pat, repl in _TRANSCRIPT_CORRECTIONS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned


def strip_vietnamese_tones(text: str) -> str:
    """Loại bỏ hoàn toàn dấu thanh và dấu nguyên âm (đưa về ASCII cơ bản).
    Dùng để so khớp fuzzy cực kỳ khoan dung với lỗi STT (khi STT đoán sai cả nguyên âm gốc).
    Ví dụ: "khắp" -> "khap", "khách" -> "khach" (so khớp rất tốt so với "tắm" -> "tam").
    """
    if not text:
        return text
    # Normalize to NFD to separate base characters and diacritics
    decomposed = unicodedata.normalize("NFD", text.lower())
    # Remove all diacritics (Nonspacing Marks)
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != 'Mn')
    # Replace special 'đ'
    return stripped.replace("đ", "d").replace("Đ", "d")
