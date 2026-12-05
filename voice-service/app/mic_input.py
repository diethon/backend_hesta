"""
HESTA Voice Service — Mic input cho chế độ edge (Orange Pi + mic USB).

Không phụ thuộc engine wake word. Gồm:
- Dò thiết bị thu ALSA theo tên (VD: "USB") thay vì hard-code hw:1,0
- Chọn sample rate mic hỗ trợ (ưu tiên 16k, sau đó 48k/44.1k) và resample về 16k
- Half-duplex: bỏ audio trong lúc loa đang phát để loa không tự kích hoạt wake word

Callback của PortAudio chỉ copy dữ liệu vào queue (rất nhẹ); toàn bộ xử lý
(resample, wake word, gate) chạy trên thread đọc, không block luồng audio.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from math import gcd
from typing import Any, Iterator

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class MicConfig:
    """Cấu hình mic, map từ voice_config.yaml mục 'mic'."""
    device: str | int | None = None          # tên (chuỗi con, không phân biệt hoa thường) hoặc index; None = mặc định
    target_rate: int = 16000                 # rate cho Whisper / wake word
    candidate_rates: tuple[int, ...] = (16000, 48000, 44100, 32000)
    chunk_ms: int = 80                       # 80ms = 1280 sample @16k (khung chuẩn của openWakeWord)
    post_playback_mute_ms: int = 250         # bỏ thêm sau khi loa tắt (dư âm phòng)
    queue_max_chunks: int = 50               # ~4s buffer; đầy thì bỏ chunk cũ nhất

    @property
    def chunk_size(self) -> int:
        return int(self.target_rate * self.chunk_ms / 1000)


def find_input_device(sd: Any, hint: str | int | None) -> int | None:
    """Tìm index thiết bị thu theo tên. Trả None để dùng thiết bị mặc định.

    Raises:
        RuntimeError: nếu có hint mà không tìm thấy thiết bị thu phù hợp.
    """
    if hint is None or hint == "":
        return None
    devices = list(sd.query_devices())
    if isinstance(hint, int) or (isinstance(hint, str) and hint.isdigit()):
        idx = int(hint)
        if 0 <= idx < len(devices) and devices[idx].get("max_input_channels", 0) > 0:
            return idx
        raise RuntimeError(f"Thiết bị thu index {idx} không hợp lệ")

    needle = hint.lower()
    matches = [
        i for i, d in enumerate(devices)
        if d.get("max_input_channels", 0) > 0 and needle in str(d.get("name", "")).lower()
    ]
    if not matches:
        names = [d.get("name") for d in devices if d.get("max_input_channels", 0) > 0]
        raise RuntimeError(f"Không tìm thấy mic chứa '{hint}'. Các thiết bị thu: {names}")
    # Ưu tiên thiết bị hw trực tiếp (ít overhead hơn plugin dsnoop/pulse)
    for i in matches:
        if "hw:" in str(devices[i].get("name", "")):
            return i
    return matches[0]


def pick_capture_rate(sd: Any, device: int | None, candidates: tuple[int, ...]) -> int:
    """Chọn sample rate đầu tiên mà mic chấp nhận (mono, int16)."""
    for rate in candidates:
        try:
            sd.check_input_settings(device=device, channels=1, dtype="int16", samplerate=rate)
            return rate
        except Exception:
            continue
    raise RuntimeError(f"Mic không hỗ trợ rate nào trong {candidates}")


class StreamResampler:
    """Resample int16 mono theo luồng (giữ trạng thái giữa các chunk).

    Lọc FIR thông thấp (anti-alias) ở rate gốc, rồi lấy mẫu tại các vị trí
    cách nhau src/dst. Tỉ lệ nguyên (48k→16k) rơi đúng mẫu nguyên = decimate
    chính xác; tỉ lệ lẻ (44.1k→16k) nội suy tuyến tính giữa 2 mẫu đã lọc.
    Chỉ dùng numpy, chi phí ~numtaps phép nhân mỗi mẫu đầu vào.
    """

    def __init__(self, src_rate: int, dst_rate: int, numtaps: int = 63):
        self.src_rate = src_rate
        self.dst_rate = dst_rate
        self.passthrough = src_rate == dst_rate
        if self.passthrough:
            return
        if dst_rate > src_rate:
            raise ValueError("Chỉ hỗ trợ hạ rate (src >= dst)")
        numtaps |= 1
        cutoff = 0.9 * dst_rate / src_rate  # tỉ lệ so với Nyquist của src
        n = np.arange(numtaps) - (numtaps - 1) / 2
        h = cutoff * np.sinc(cutoff * n) * np.hamming(numtaps)
        self._h = (h / h.sum()).astype(np.float32)
        self._hist = np.zeros(numtaps - 1, dtype=np.float32)
        g = gcd(src_rate, dst_rate)
        self._int_step = src_rate // dst_rate if g == dst_rate else None
        self._step = src_rate / dst_rate
        self._t = 0.0            # vị trí mẫu kế tiếp, tính từ đầu chunk đã lọc hiện tại
        self._prev = 0.0         # mẫu đã lọc cuối cùng của chunk trước

    def process(self, chunk: np.ndarray) -> np.ndarray:
        if self.passthrough:
            return chunk.astype(np.int16, copy=False)
        x = chunk.astype(np.float32).reshape(-1)
        buf = np.concatenate([self._hist, x])
        y = np.convolve(buf, self._h, mode="valid")  # len(y) == len(x)
        self._hist = buf[len(buf) - (len(self._h) - 1):]
        n = len(y)
        if n == 0:
            return np.zeros(0, dtype=np.int16)

        if self._int_step is not None:
            start = int(round(self._t))
            out = y[start::self._int_step]
            last = start + (len(out) - 1) * self._int_step if len(out) else start - self._int_step
            self._t = float(last + self._int_step - n)
        else:
            # arr[0] = mẫu cuối chunk trước → vị trí t ứng với arr[t + 1]
            arr = np.concatenate([[self._prev], y])
            count = int(np.floor((n - 1 - self._t) / self._step)) + 1 if self._t <= n - 1 else 0
            pos = self._t + self._step * np.arange(count) + 1.0
            out = np.interp(pos, np.arange(len(arr)), arr)
            last = self._t + self._step * (count - 1)
            self._t = last + self._step - n
        self._prev = float(y[-1])
        return np.clip(np.round(out), -32768, 32767).astype(np.int16)


@dataclass
class _Stats:
    overflows: int = 0
    dropped_chunks: int = 0
    muted_chunks: int = 0


class MicStream:
    """Luồng mic 16kHz mono int16, chunk cố định, có half-duplex mute.

    Sử dụng:
        with MicStream(MicConfig(device="USB")) as mic:
            for chunk in mic.chunks():
                ...
            with mic.muted():          # khi phát loa
                play(...)
    """

    def __init__(self, config: MicConfig | None = None, sd: Any = None):
        self.config = config or MicConfig()
        if sd is None:
            import sounddevice as sd  # import trễ: test không cần PortAudio
        self._sd = sd
        self.device = find_input_device(sd, self.config.device)
        self.capture_rate = pick_capture_rate(sd, self.device, self.config.candidate_rates)
        self._resampler = StreamResampler(self.capture_rate, self.config.target_rate)
        self._q: queue.Queue[np.ndarray] = queue.Queue(maxsize=self.config.queue_max_chunks)
        self._pending = np.zeros(0, dtype=np.int16)
        self._mute_depth = 0
        self._mute_until = 0.0
        self._lock = threading.Lock()
        self._stream = None
        self.stats = _Stats()
        logger.info(
            "Mic: device=%s capture_rate=%d → %d Hz, chunk=%dms",
            self.device if self.device is not None else "default",
            self.capture_rate, self.config.target_rate, self.config.chunk_ms,
        )

    # --- PortAudio callback: chỉ copy, không xử lý ---
    def _callback(self, indata, frames, time_info, status) -> None:
        if status and getattr(status, "input_overflow", False):
            self.stats.overflows += 1
        if self.is_muted:
            self.stats.muted_chunks += 1
            return
        data = np.asarray(indata).reshape(-1).copy()
        try:
            self._q.put_nowait(data)
        except queue.Full:
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            self._q.put_nowait(data)
            self.stats.dropped_chunks += 1

    def start(self) -> None:
        blocksize = int(self.capture_rate * self.config.chunk_ms / 1000)
        self._stream = self._sd.InputStream(
            device=self.device,
            samplerate=self.capture_rate,
            channels=1,
            dtype="int16",
            blocksize=blocksize,
            callback=self._callback,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def __enter__(self) -> "MicStream":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # --- Half-duplex ---
    @property
    def is_muted(self) -> bool:
        return self._mute_depth > 0 or time.monotonic() < self._mute_until

    @contextmanager
    def muted(self, post_mute_ms: int | None = None) -> Iterator[None]:
        """Bỏ audio trong lúc loa phát và thêm post_mute_ms sau đó (mặc định dùng config)."""
        extra_ms = self.config.post_playback_mute_ms if post_mute_ms is None else max(0, int(post_mute_ms))
        with self._lock:
            self._mute_depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._mute_depth -= 1
                if self._mute_depth == 0:
                    self._mute_until = (time.monotonic() + extra_ms / 1000) if extra_ms > 0 else 0.0
            self.flush()

    def flush(self) -> None:
        """Xả audio đang chờ (VD: phần 'ơi' sau 'Hesta', hoặc tiếng vọng)."""
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._pending = np.zeros(0, dtype=np.int16)

    # --- Đọc ---
    def feed_raw(self, raw: np.ndarray) -> list[np.ndarray]:
        """Resample + cắt thành chunk 16k cố định. Tách riêng để test được."""
        res = self._resampler.process(raw)
        buf = np.concatenate([self._pending, res]) if self._pending.size else res
        size = self.config.chunk_size
        n_full = len(buf) // size
        out = [buf[i * size:(i + 1) * size] for i in range(n_full)]
        self._pending = buf[n_full * size:]
        return out

    def read(self, timeout: float | None = 1.0) -> np.ndarray | None:
        """Trả 1 chunk 16k (chunk_size sample) hoặc None nếu hết timeout."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            size = self.config.chunk_size
            if len(self._pending) >= size:
                chunk, self._pending = self._pending[:size], self._pending[size:]
                return chunk
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                raw = self._q.get(timeout=remaining)
            except queue.Empty:
                return None
            chunks = self.feed_raw(raw)
            if chunks:
                # đưa phần dư về đầu pending để giữ thứ tự
                rest = chunks[1:]
                if rest:
                    self._pending = np.concatenate(rest + [self._pending])
                return chunks[0]

    def chunks(self) -> Iterator[np.ndarray]:
        while True:
            c = self.read(timeout=None)
            if c is not None:
                yield c
