"""
HESTA Voice Service — Wake word "Hesta" / "Hesta ơi" không cần train model.

Cùng hướng với nhận diện lệnh: Whisper → văn bản → so khớp mờ (rapidfuzz) trên
chuỗi đã bỏ dấu. Whisper chỉ chạy trên đoạn nói ngắn đã qua lớp lọc năng lượng
(AudioGate) nên khi phòng yên lặng gần như không tốn CPU.

- WakeWordMatcher: thuần văn bản, không cần model (test dễ).
- WakeWordSpotter: cắt N giây đầu đoạn nói → Whisper tiny → WakeWordMatcher.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

import numpy as np
from rapidfuzz import fuzz

from app.text_normalize import strip_vietnamese_tones

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[^\w]+", re.UNICODE)


@dataclass
class WakeWordConfig:
    """Map từ voice_config.yaml mục 'wake_word'."""
    keyword: str = "hesta"
    # Biến thể Whisper hay nghe nhầm (đã bỏ dấu, viết liền). So khớp chính xác.
    variants: tuple[str, ...] = (
        "hesta", "hetta", "hessta", "hestar", "hesda", "hexta", "heesta",
        "esta", "hestat", "hasta", "hosta", "hiesta", "hestah",
    )
    min_score: float = 80.0          # rapidfuzz ratio tối thiểu với keyword (0-100)
    # Whisper không biết từ "Hesta" nên nghe thành 2 âm tiết tiếng Việt: "hết bà",
    # "hẹp bói", "hẹn bà", "hết ta"... (đo trên mic AB13X). Khớp theo mẫu âm (đã bỏ dấu):
    # âm 1 = h + e + (t|p|n|c|ch), âm 2 = (t|th|b|st) + (a|ao|oi|am|ai).
    phonetic_patterns: tuple[tuple[str, str], ...] = (
        (r"^h[ea](t|p|n|c|ch|s)?$", r"^(t|th|b|st|s)(a|ao|oi|am|ai)$"),
    )
    phonetic_score: float = 85.0
    max_start_token: int = 2         # wake word phải nằm trong 3 từ đầu ("à, Hesta ơi")
    max_tokens: int = 3              # wake word có thể bị tách tối đa 3 từ ("hê s ta")
    filler_after: tuple[str, ...] = ("oi", "a", "ah", "nhe", "nha", "ne", "day", "di", "hoi")
    filler_before: tuple[str, ...] = ("a", "e", "ne", "nay", "ui", "oi", "alo")
    # Audio
    min_segment_s: float = 0.25      # ngắn hơn → bỏ (tiếng gõ, click)
    max_segment_s: float = 8.0       # dài hơn → bỏ, không chạy Whisper (TV, nói chuyện dài)
    check_window_s: float = 2.0      # chỉ đưa N giây đầu vào Whisper tiny
    cooldown_s: float = 1.5
    max_no_speech_prob: float = 0.6  # Whisper cho là không có lời nói → bỏ


@dataclass
class WakeVerifyConfig:
    """Lớp 2 xác thực wake (map từ voice_config.yaml mục 'wake_word.verify').

    Lớp 1 (MFCC+DTW) chỉ so hình dáng phổ nên câu nói chuyện thường trùng nhịp/nguyên âm
    vẫn qua ngưỡng. Khi lớp 1 kích hoạt, chạy STT lệnh (Zipformer VI, đã nạp sẵn) trên đoạn
    đó và chỉ wake khi văn bản bắt đầu bằng "Hesta". Biến thể dưới đây là cách Zipformer VI
    đọc giọng gọi "Hesta ơi" (đã bỏ dấu, viết liền): "hét ta", "hec ta", "he ta", "hết ta", "hectai".
    """
    enabled: bool = True
    variants: tuple[str, ...] = (
        "hesta", "hetta", "hecta", "heta", "hectai", "hetai", "hestai", "hexta", "hetsta",
        "hecxta", "hesda", "hectoi", "hettoi",
    )
    extra_variants: tuple[str, ...] = ()   # thêm từ yaml (không ghi đè danh sách mặc định)
    # Âm 1 = h + e + (t|c|ch|s|k|p)? ; âm 2 = (t|th|st) + (a|ai). Chặt hơn mẫu của Whisper
    # (bỏ "ha…", "b…", "…ao/oi/am") để câu thường như "hẹn bà", "hát ta" không lọt.
    phonetic_patterns: tuple[tuple[str, str], ...] = (
        (r"^he(t|c|ch|s|k|p)?$", r"^(t|th|st)(a|ai)$"),
    )
    min_score: float = 85.0
    max_start_token: int = 2         # cho phép từ đệm trước: "à, Hesta ơi", "ê Hesta"
    # AudioGate chỉ giữ preroll ~240ms trước khi vượt RMS → âm "He" (nhỏ, hơi) bị cắt, Zipformer
    # chỉ nghe "ta ơi" → "tới"/"ơi" (đo 2026-12-05 trên mic laptop). Lớp 2 lấy thêm N ms audio
    # ngay trước đoạn từ bộ đệm vòng để STT nghe đủ "Hesta". DTW (lớp 1) không đổi.
    context_ms: int = 600
    # Zipformer hay thêm/bịa 1–2 từ trước ("một héc ta", "…nhé. Hesta ơi") → bỏ tối đa N từ đầu
    # khi tìm "Hesta".
    skip_tokens: int = 2
    # Zipformer đọc "Hesta ơi" nói nhanh thành "ơi"/"tới"/"hết rồi" (đo trên 10 mẫu giọng Đức
    # 2026-12-05: 4/10 khớp với pad 250/500). Lớp 2 dùng pad riêng dài hơn (cùng model trong RAM)
    # và nếu cả đoạn không khớp thì thử lại phần đầu (head_ratio) — chỉ còn "Hes-ta", Zipformer
    # đọc ra "héc ta" → 9/10 khớp trên cùng 10 mẫu. head_ratio 0 = tắt lần thử 2.
    pad_head_ms: int = 500
    pad_tail_ms: int = 1000
    head_ratio: float = 0.65


def build_verify_matcher(cfg: WakeVerifyConfig) -> WakeWordMatcher:
    return WakeWordMatcher(WakeWordConfig(
        keyword="hesta",
        variants=tuple(cfg.variants) + tuple(cfg.extra_variants),
        min_score=cfg.min_score,
        phonetic_patterns=tuple(tuple(p) for p in cfg.phonetic_patterns),
        phonetic_score=max(cfg.min_score, 85.0),
        max_start_token=cfg.max_start_token,
    ))


@dataclass
class WakeMatch:
    score: float
    matched_text: str                 # phần văn bản gốc được coi là wake word
    remainder: str                    # phần câu lệnh sau wake word (giữ dấu)
    transcript: str = ""
    stt_ms: float = 0.0
    tokens: list[str] = field(default_factory=list)


def _tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.split(text.strip()) if t]


class WakeWordMatcher:
    def __init__(self, config: WakeWordConfig | None = None):
        self.config = config or WakeWordConfig()
        self._keyword = strip_vietnamese_tones(self.config.keyword).replace(" ", "")
        self._variants = {strip_vietnamese_tones(v).replace(" ", "") for v in self.config.variants}
        self._phonetic = [(re.compile(a), re.compile(b)) for a, b in self.config.phonetic_patterns]

    def _score(self, joined: str) -> float:
        if joined in self._variants:
            return 100.0
        if len(joined) < 3:
            return 0.0
        return float(fuzz.ratio(joined, self._keyword))

    def match(self, text: str) -> WakeMatch | None:
        """Tìm wake word ở đầu câu. Trả None nếu không có."""
        if not text:
            return None
        orig = _tokenize(text)
        norm = [strip_vietnamese_tones(t) for t in orig]
        cfg = self.config

        best: tuple[float, int, int] | None = None
        for start in range(min(cfg.max_start_token + 1, len(norm))):
            # các từ đứng trước phải là từ đệm ("à", "này"...), tránh khớp giữa câu thường
            if any(n not in cfg.filler_before for n in norm[:start]):
                break
            for length in range(1, cfg.max_tokens + 1):
                end = start + length
                if end > len(norm):
                    break
                joined = "".join(norm[start:end])
                if len(joined) > len(self._keyword) + 3:
                    break
                s = self._score(joined)
                # ưu tiên điểm cao, cùng điểm thì cụm ngắn hơn
                if s >= cfg.min_score and (best is None or s > best[0]):
                    best = (s, start, end)
            if start + 1 < len(norm) and (best is None or best[0] < cfg.phonetic_score):
                a, b = norm[start], norm[start + 1]
                if any(pa.match(a) and pb.match(b) for pa, pb in self._phonetic):
                    best = (cfg.phonetic_score, start, start + 2)
        if best is None:
            return None

        score, start, end = best
        rest_idx = end
        while rest_idx < len(norm) and norm[rest_idx] in cfg.filler_after:
            rest_idx += 1
        return WakeMatch(
            score=score,
            matched_text=" ".join(orig[start:end]),
            remainder=" ".join(orig[rest_idx:]),
            transcript=text,
            tokens=orig,
        )

    def looks_hallucinated(self, text: str) -> bool:
        """Whisper ảo giác thường lặp 1 từ nhiều lần ("Hesta Hesta Hesta ...")."""
        norm = [strip_vietnamese_tones(t) for t in _tokenize(text)]
        if len(norm) < 3:
            return False
        top = max(norm.count(t) for t in set(norm))
        return top >= 3 and top / len(norm) >= 0.5

    def strip_wake(self, text: str) -> str:
        """Bỏ wake word ở đầu câu (nếu có), trả phần lệnh."""
        m = self.match(text)
        return m.remainder if m else text.strip()


class WakeWordSpotter:
    """Đoạn nói (int16 16k) → Whisper tiny → WakeWordMatcher."""

    def __init__(self, stt, config: WakeWordConfig | None = None, sample_rate: int = 16000):
        self.stt = stt
        self.config = config or WakeWordConfig()
        self.matcher = WakeWordMatcher(self.config)
        self.sample_rate = sample_rate
        self._last_trigger = 0.0
        self.stats = {"segments": 0, "skipped_len": 0, "stt_runs": 0, "triggers": 0}

    def segment_ok(self, audio: np.ndarray) -> bool:
        dur = len(audio) / self.sample_rate
        return self.config.min_segment_s <= dur <= self.config.max_segment_s

    def check(self, audio: np.ndarray) -> WakeMatch | None:
        self.stats["segments"] += 1
        if not self.segment_ok(audio):
            self.stats["skipped_len"] += 1
            return None
        now = time.monotonic()
        if now - self._last_trigger < self.config.cooldown_s:
            return None
        window = audio[: int(self.config.check_window_s * self.sample_rate)]
        self.stats["stt_runs"] += 1
        result = self.stt.transcribe(window)
        if self.matcher.looks_hallucinated(result.text):
            self.stats["hallucinated"] = self.stats.get("hallucinated", 0) + 1
            logger.debug("Wake: bỏ transcript lặp/ảo giác '%s'", result.text[:60])
            return None
        if result.segments and min(s.get("no_speech_prob", 0.0) for s in result.segments) > self.config.max_no_speech_prob:
            logger.debug("Wake: no_speech_prob cao, bỏ '%s'", result.text)
            return None
        m = self.matcher.match(result.text)
        if m is None:
            logger.debug("Wake: không khớp '%s'", result.text)
            return None
        m.stt_ms = result.duration_ms
        self._last_trigger = now
        self.stats["triggers"] += 1
        logger.info("⚡ Wake word '%s' (score=%.0f, stt=%.0fms) từ '%s'",
                    m.matched_text, m.score, m.stt_ms, result.text)
        return m
