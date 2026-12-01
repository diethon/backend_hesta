"""
HESTA Voice Service — Wake word bằng mẫu giọng (MFCC + DTW), không train model.

Mỗi người ghi 3–5 lần "Hesta" / "Hesta ơi" (scripts/edge_mic_check.py --enroll).
Khi có đoạn nói mới (đã qua AudioGate RMS), so đặc trưng MFCC của PHẦN ĐẦU đoạn
với từng mẫu bằng DTW đầu-mở (open-end): khoảng cách nhỏ hơn ngưỡng → wake.
Open-end cho phép "Hesta bật đèn phòng khách" liền 1 câu: biết wake kết thúc ở
mẫu nào → cắt phần lệnh phía sau đưa Whisper.

Chỉ dùng numpy. Không cần Whisper ở bước wake → gần như không tốn CPU khi nghe.
"""

from __future__ import annotations

import logging
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

SR = 16000
WIN = 400        # 25ms
HOP = 160        # 10ms
NFFT = 512
N_MELS = 26
N_CEPS = 13


def _mel_filterbank(n_mels: int = N_MELS, n_fft: int = NFFT, sr: int = SR,
                    fmin: float = 80.0, fmax: float = 7600.0) -> np.ndarray:
    def hz2mel(h):
        return 2595 * np.log10(1 + h / 700)

    def mel2hz(m):
        return 700 * (10 ** (m / 2595) - 1)

    pts = mel2hz(np.linspace(hz2mel(fmin), hz2mel(fmax), n_mels + 2))
    bins = np.floor((n_fft + 1) * pts / sr).astype(int)
    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for i in range(1, n_mels + 1):
        lo, c, hi = bins[i - 1], bins[i], bins[i + 1]
        if c > lo:
            fb[i - 1, lo:c] = (np.arange(lo, c) - lo) / (c - lo)
        if hi > c:
            fb[i - 1, c:hi] = (hi - np.arange(c, hi)) / (hi - c)
    return fb


_FB = _mel_filterbank()
_DCT = np.cos(np.pi / N_MELS * (np.arange(N_MELS)[:, None] + 0.5) * np.arange(N_CEPS)[None, :]).astype(np.float32)
_WINDOW = np.hamming(WIN).astype(np.float32)


@dataclass
class Features:
    ceps: np.ndarray      # (frames, N_CEPS-1), đã trừ trung bình (CMN)
    start_frame: int      # frame đầu sau khi cắt im lặng (trong audio gốc)


def mfcc(audio: np.ndarray, trim_db: float = 6.0) -> Features:
    """MFCC 12 hệ số (bỏ c0), cắt khung năng lượng thấp ở hai đầu, chuẩn hoá CMN."""
    x = audio.astype(np.float32)
    if audio.dtype == np.int16:
        x = x / 32768.0
    if len(x) < WIN:
        x = np.pad(x, (0, WIN - len(x)))
    x = np.append(x[0], x[1:] - 0.97 * x[:-1])
    n = 1 + (len(x) - WIN) // HOP
    idx = np.arange(WIN)[None, :] + HOP * np.arange(n)[:, None]
    frames = x[idx] * _WINDOW
    power = np.abs(np.fft.rfft(frames, NFFT)) ** 2
    logmel = np.log(power @ _FB.T + 1e-8)
    energy = logmel.mean(axis=1)
    keep = np.where(energy > energy.max() - trim_db)[0]
    start, end = (int(keep.min()), int(keep.max()) + 1) if len(keep) else (0, n)
    ceps = (logmel[start:end] @ _DCT)[:, 1:]
    ceps = ceps - ceps.mean(axis=0)
    return Features(ceps=ceps.astype(np.float32), start_frame=start)


def dtw_open_end(template: np.ndarray, query: np.ndarray) -> tuple[float, int]:
    """DTW mẫu (đủ dài) với phần đầu query (kết thúc tuỳ ý).

    Returns: (khoảng cách chuẩn hoá theo độ dài đường đi, frame kết thúc trong query).
    """
    n, m = len(template), len(query)
    if n == 0 or m == 0:
        return float("inf"), 0
    d = np.sqrt(((template[:, None, :] - query[None, :, :]) ** 2).sum(-1))
    acc = np.full((n + 1, m + 1), np.inf, dtype=np.float64)
    acc[0, 0] = 0.0
    for i in range(1, n + 1):
        prev = acc[i - 1]
        row = acc[i]
        di = d[i - 1]
        diag_up = np.minimum(prev[1:], prev[:-1])  # min(acc[i-1,j], acc[i-1,j-1])
        # acc[i,j] = d + min(diag_up[j-1], acc[i,j-1]) — phụ thuộc tuần tự theo j
        left = np.inf
        for j in range(1, m + 1):
            v = di[j - 1] + (diag_up[j - 1] if diag_up[j - 1] < left else left)
            row[j] = v
            left = v
    norm = acc[n, 1:] / (n + np.arange(1, m + 1))
    j = int(np.argmin(norm))
    return float(norm[j]), j + 1


@dataclass
class TemplateWakeConfig:
    templates_dir: str = "wake_templates"
    threshold: float = 11.0          # khoảng cách DTW tối đa để coi là wake (chỉnh bằng --eval)
    max_query_ratio: float = 1.6     # chỉ so phần đầu dài tối đa 1.6 × mẫu dài nhất
    min_frames_ratio: float = 0.5    # đoạn ngắn hơn 0.5 × mẫu ngắn nhất → bỏ
    # Đoạn có 100ms to nhất vẫn nhỏ hơn mức này → tiếng ồn/nói xa → bỏ, không so DTW.
    # (MFCC đã chuẩn hoá mức âm nên tiếng ồn nhỏ có thể "giống" mẫu; đo 2026-12-01:
    #  wake nói gần mic ≥ ~730, câu nói xa 390–520)
    min_peak_rms: float = 250.0
    # Tiếng gõ phím / va chạm to nhưng KHÔNG có cao độ (không tuần hoàn). "Hesta" có nguyên âm
    # e/a hữu thanh → yêu cầu tối thiểu N ms khung hữu thanh (tự tương quan ở dải 75–400 Hz).
    min_voiced_ms: float = 100.0
    voicing_threshold: float = 0.35


def voiced_ms(audio: np.ndarray, threshold: float = 0.45, sr: int = SR) -> float:
    """Tổng thời lượng (ms) các khung 30ms có tính tuần hoàn cao độ (giọng nói hữu thanh)."""
    x = audio.astype(np.float32)
    win, hop = int(0.03 * sr), int(0.01 * sr)
    if len(x) < win:
        return 0.0
    n = 1 + (len(x) - win) // hop
    frames = x[np.arange(win)[None, :] + hop * np.arange(n)[:, None]]
    frames = frames - frames.mean(axis=1, keepdims=True)
    energy = (frames ** 2).sum(axis=1)
    loud = energy > max(energy.max() * 0.01, 1e-3)   # chỉ xét khung đủ to
    if not loud.any():
        return 0.0
    f = frames[loud] * np.hanning(win).astype(np.float32)
    spec = np.fft.rfft(f, 2 * win)
    ac = np.fft.irfft(np.abs(spec) ** 2)[:, :win]
    ac = ac / np.maximum(ac[:, :1], 1e-9)
    lo, hi = int(sr / 400), int(sr / 75)              # độ trễ ứng với 400 Hz .. 75 Hz
    peak = ac[:, lo:hi].max(axis=1)
    return float((peak >= threshold).sum() * hop * 1000 / sr)


def peak_rms(audio: np.ndarray, win: int = 1600) -> float:
    """RMS của cửa sổ 100ms to nhất."""
    x = audio.astype(np.float32)
    n = len(x) // win
    if n == 0:
        return float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0
    frames = x[: n * win].reshape(n, win)
    return float(np.sqrt((frames ** 2).mean(axis=1)).max())


@dataclass
class TemplateMatch:
    score: float                      # khoảng cách DTW (càng nhỏ càng giống)
    template: str
    end_sample: int                   # mẫu audio nơi wake word kết thúc
    elapsed_ms: float = 0.0
    remainder: str = ""               # tương thích WakeMatch (lệnh sẽ do Whisper đọc)


def load_wav_int16(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != SR or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path}: cần WAV 16kHz mono int16")
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


class TemplateWakeDetector:
    def __init__(self, config: TemplateWakeConfig | None = None, base_dir: Path | None = None):
        self.config = config or TemplateWakeConfig()
        self.templates: list[tuple[str, np.ndarray]] = []
        d = Path(self.config.templates_dir)
        if not d.is_absolute() and base_dir is not None:
            d = base_dir / d
        self.dir = d
        self.reload()

    def reload(self) -> None:
        self.templates = []
        if self.dir.is_dir():
            for p in sorted(self.dir.rglob("*.wav")):
                try:
                    feats = mfcc(load_wav_int16(p))
                except Exception as e:
                    logger.warning("Bỏ mẫu %s: %s", p, e)
                    continue
                if len(feats.ceps) >= 10:
                    self.templates.append((str(p.relative_to(self.dir)), feats.ceps))
        logger.info("Wake template: %d mẫu trong %s", len(self.templates), self.dir)

    def add_template(self, name: str, ceps: np.ndarray) -> None:
        self.templates.append((name, ceps))

    @property
    def ready(self) -> bool:
        return bool(self.templates)

    def distances(self, audio: np.ndarray) -> list[tuple[float, str, int]]:
        """(khoảng cách, tên mẫu, end_frame trong feats.ceps) cho mọi mẫu, tăng dần."""
        feats = mfcc(audio)
        q = feats.ceps
        longest = max(len(t) for _, t in self.templates)
        shortest = min(len(t) for _, t in self.templates)
        if len(q) < self.config.min_frames_ratio * shortest:
            return []
        q = q[: int(self.config.max_query_ratio * longest)]
        out = []
        for name, t in self.templates:
            dist, end = dtw_open_end(t, q)
            out.append((dist, name, feats.start_frame + end))
        out.sort()
        return out

    def check(self, audio: np.ndarray) -> TemplateMatch | None:
        if not self.templates:
            return None
        level = peak_rms(audio)
        v = voiced_ms(audio, self.config.voicing_threshold)
        t0 = time.perf_counter()
        ds = self.distances(audio)
        elapsed = (time.perf_counter() - t0) * 1000
        if not ds:
            return None
        dist, name, end_frame = ds[0]
        logger.debug("Wake DTW: %.2f (%s) %.0fms", dist, name, elapsed)
        if dist > self.config.threshold:
            return None
        # Giống mẫu "Hesta" nhưng bị loại bởi bộ lọc âm lượng / hữu thanh → báo rõ để chỉnh ngưỡng
        if level < self.config.min_peak_rms or v < self.config.min_voiced_ms:
            logger.info("Wake giống mẫu (DTW=%.2f) nhưng bị loại: peak=%.0f (cần ≥%.0f), hữu thanh=%.0fms (cần ≥%.0f)",
                        dist, level, self.config.min_peak_rms, v, self.config.min_voiced_ms)
            return None
        end_sample = min(len(audio), end_frame * HOP + WIN)
        return TemplateMatch(score=dist, template=name, end_sample=end_sample, elapsed_ms=elapsed)
