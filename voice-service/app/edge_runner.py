"""
HESTA Voice Service — Chế độ edge: mic USB trên Orange Pi + wake word "Hesta".

Process riêng (systemd `hesta-voice-edge`), KHÔNG chạy pipeline/intent riêng:
    mic → AudioGate (RMS) → Whisper tiny + so khớp "hesta" → "Dạ, Hesta nghe"
        → AudioGate → Whisper small → POST text tới server.py /api/voice/process
        → phát audio Hoài My server trả về qua loa (Bluetooth qua PulseAudio/PipeWire)

Server giữ dialogue state, device directory, TTS cache → không trùng lặp.

Chạy: python run.py --edge [--config config/voice_config.yaml]
"""

from __future__ import annotations

import base64
import dataclasses
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from app.audio_gate import AudioGate, AudioGateConfig, compute_rms
from app.mic_input import MicConfig, MicStream
from app.speaker_verify import SpeakerVerifier, SpeakerVerifyConfig
from app.stt import SpeechToText, STTConfig
from app.wake_template import TemplateWakeConfig, TemplateWakeDetector, peak_rms, voiced_ms
from app.wake_word import (
    WakeVerifyConfig,
    WakeWordConfig,
    WakeWordMatcher,
    WakeWordSpotter,
    build_verify_matcher,
)

logger = logging.getLogger("voice-edge")

VOICE_SERVICE_ROOT = Path(__file__).resolve().parent.parent

@dataclass
class EdgeConfig:
    """Map từ voice_config.yaml mục 'edge'."""
    server_url: str = "http://127.0.0.1:8001"
    home_id: str = ""
    user_id: str = ""                           # ID chủ nhà cho lệnh từ mic Pi (HESTA_USER_ID trong .env)
    # Lệnh kép + thiết bị offline: backend chờ thiết bị phản hồi (~6s/lệnh con) → cần dư thời gian
    request_timeout_s: float = 15.0
    # Viết "Hét ta" để TTS đọc đúng (viết "Hesta" bị đọc thành "hé gờ ta"). Chọn ngẫu nhiên mỗi lần.
    ready_texts: list[str] = field(default_factory=lambda: [
        "Hét ta nghe", "Hét ta đây", "Dạ, em nghe", "Dạ",
    ])
    ready_sound: str = ""                       # file âm thanh thay cho ready_text (tuỳ chọn)
    listen_timeout_s: float = 5.0               # chờ người dùng bắt đầu nói lệnh
    max_command_s: float = 10.0
    one_shot_min_extra_s: float = 0.6           # "Hesta bật đèn" liền 1 câu
    follow_up_turns: int = 2                    # server hỏi lại (needsFollowUp) → nghe tiếp không cần wake
    player_cmd: list[str] = field(default_factory=lambda: [
        "ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "pipe:0",
    ])
    playback_tail_ms: int = 400                 # loa Bluetooth trễ → tắt mic thêm sau khi phát
    # Loa Bluetooth mini (BT3401) + PulseAudio suspend-on-idle "nuốt" vài trăm ms đầu khi loa
    # đã im lâu → câu ngắn "Dạ" mất hẳn. Chèn N ms im lặng (khung MP3 rỗng) trước audio nếu loa
    # đã im ≥ lead_silence_after_idle_s. 0 = tắt.
    lead_silence_ms: int = 0
    lead_silence_after_idle_s: float = 3.0
    # Câu lệnh có khoảng nghỉ giữa các từ dài hơn "Hesta" → ngắt câu sau 800ms im lặng
    command_max_silence_ms: int = 800
    command_preroll_ms: int = 400
    # Tài nguyên
    nice: int = 10
    wake_cpu_cores: list[int] = field(default_factory=list)      # VD [2, 3] (A55)
    command_cpu_cores: list[int] = field(default_factory=list)   # VD [6, 7] (A76)
    preload_command_model: bool = True
    command_idle_unload_s: float = 0.0          # >0: giải phóng Whisper small sau N giây không dùng
    save_command_audio: str = ""                # thư mục lưu từng câu lệnh (WAV + JSON) để chỉnh offline; "" = tắt


# --------------------------------------------------------------------------- #
# Tài nguyên CPU
# --------------------------------------------------------------------------- #

def _set_nice(value: int) -> None:
    if value and hasattr(os, "nice"):
        try:
            os.nice(value)
            logger.info("nice +%d", value)
        except OSError as e:
            logger.warning("Không đặt được nice: %s", e)


@contextmanager
def cpu_affinity(cores: list[int]) -> Iterator[None]:
    """Tạm ghim THREAD hiện tại vào cores. Thread tạo ra bên trong (thread pool
    CTranslate2 khi load model) kế thừa affinity này. Chỉ Linux; nơi khác bỏ qua."""
    if not cores or not hasattr(os, "sched_setaffinity"):
        yield
        return
    old = os.sched_getaffinity(0)
    try:
        os.sched_setaffinity(0, set(cores))
    except OSError as e:
        logger.warning("Không ghim được core %s: %s", cores, e)
        yield
        return
    try:
        yield
    finally:
        os.sched_setaffinity(0, old)


# Câu Whisper hay "bịa" khi đoạn âm gần như im lặng (học từ phụ đề YouTube)
_HALLUCINATION_RE = re.compile(
    r"(cảm ơn các bạn đã|hãy subscribe|đăng ký kênh|hẹn gặp lại các bạn|"
    r"chào tạm biệt|ghiền mì gõ|like và share|subscribe cho kênh)",
    re.IGNORECASE,
)


def _is_whisper_hallucination(text: str) -> bool:
    return bool(text) and bool(_HALLUCINATION_RE.search(text))


# Âm đệm/nhiễu 1 âm tiết STT hay sinh ra từ tiếng ù nền khi người dùng gọi wake xong nhưng im lặng
_NOISE_FILLERS = frozenset({
    "ừ", "ừm", "ờ", "ờm", "ơ", "à", "ư", "hả", "hử", "hừ",
    "ê", "ô", "a", "e", "i", "o", "u", "uh", "um", "ah", "oh",
})


def _is_noise_only(text: str) -> bool:
    cleaned = re.sub(r"[^\w\s]", "", (text or "").lower()).strip()
    if not cleaned:
        return True
    words = cleaned.split()
    return len(words) == 1 and words[0] in _NOISE_FILLERS


# --------------------------------------------------------------------------- #
# Loa
# --------------------------------------------------------------------------- #

_MP3_BITRATES = {  # kbps, Layer III
    1: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _id3_end(data: bytes) -> int:
    """Vị trí ngay sau thẻ ID3v2 ở đầu file (0 nếu không có)."""
    if data[:3] == b"ID3" and len(data) >= 10:
        size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        return min(len(data), 10 + size + (10 if data[5] & 0x10 else 0))
    return 0


def _mp3_first_header(data: bytes) -> bytes | None:
    """Header 4 byte của khung MPEG Layer III đầu tiên (bỏ qua thẻ ID3v2). None nếu không phải MP3."""
    pos = _id3_end(data)
    end = min(len(data) - 4, pos + 4096)
    while pos <= end:
        b1 = data[pos + 1]
        if data[pos] == 0xFF and (b1 & 0xE0) == 0xE0:
            ver, layer = (b1 >> 3) & 3, (b1 >> 1) & 3
            br_idx, sr_idx = data[pos + 2] >> 4, (data[pos + 2] >> 2) & 3
            if ver != 1 and layer == 1 and 0 < br_idx < 15 and sr_idx != 3:
                return bytes(data[pos:pos + 4])
        pos += 1
    return None


def mp3_silence(like: bytes, ms: int) -> bytes:
    """Các khung MP3 im lặng (side info = 0) cùng định dạng với `like`. b"" nếu `like` không phải MP3.

    Ghép trước dữ liệu MP3 gốc → mpg123/ffplay phát im lặng N ms rồi mới tới câu thật,
    loa Bluetooth kịp "thức" mà không mất chữ đầu.
    """
    if ms <= 0 or not like:
        return b""
    h = _mp3_first_header(like)
    if h is None:
        return b""
    ver = (h[1] >> 3) & 3
    mpeg1 = ver == 3
    br = _MP3_BITRATES[1 if mpeg1 else 2][h[2] >> 4] * 1000
    sr = _MP3_RATES[ver][(h[2] >> 2) & 3]
    mono = (h[3] >> 6) == 3
    header = bytes((0xFF, h[1] | 0x01, h[2] & ~0x02 & 0xFF, h[3]))   # bỏ CRC, bỏ padding
    frame_len = (144 if mpeg1 else 72) * br // sr
    side = (17 if mono else 32) if mpeg1 else (9 if mono else 17)
    if frame_len < 4 + side:
        return b""
    spf = 1152 if mpeg1 else 576
    n = max(1, -(-int(ms * sr / 1000) // spf))
    return (header + bytes(frame_len - 4)) * n


class Player:
    """Phát bytes âm thanh (mp3/wav) qua lệnh ngoài (ffplay/mpg123/paplay).

    Dùng process ngoài: không nạp decoder vào Python, đi qua PulseAudio/PipeWire
    nên loa Bluetooth đã ghép đôi hoạt động không cần cấu hình ALSA.
    """

    def __init__(self, cmd: list[str], timeout_s: float = 30.0,
                 lead_silence_ms: int = 0, lead_silence_after_idle_s: float = 3.0):
        self.cmd = list(cmd)
        self.timeout_s = timeout_s
        self.lead_silence_ms = lead_silence_ms
        self.lead_silence_after_idle_s = lead_silence_after_idle_s
        self._last_end = float("-inf")
        self.external = bool(self.cmd) and shutil.which(self.cmd[0]) is not None
        self.available = True
        if not self.external:
            logger.warning("Không tìm thấy '%s' — phát bằng PyAV + sounddevice (dự phòng). "
                           "Trên Pi nên cài: sudo apt install ffmpeg", self.cmd[0] if self.cmd else "")

    @staticmethod
    def _play_python(data: bytes, rate: int = 24000) -> None:
        """Dự phòng không cần ffplay: giải mã bằng PyAV (có sẵn qua faster-whisper)."""
        import io

        import sounddevice as sd
        from faster_whisper.audio import decode_audio

        audio = decode_audio(io.BytesIO(data), sampling_rate=rate)
        # đệm 0.3s im lặng: nhiều driver (USB/Bluetooth) cắt mất đoạn cuối khi đóng stream
        audio = np.concatenate([audio, np.zeros(int(0.3 * rate), dtype=audio.dtype)])
        sd.play(audio, rate)
        sd.wait()

    def with_lead_silence(self, data: bytes) -> bytes:
        """Chèn im lặng đầu câu nếu loa đã im đủ lâu (loa BT/PulseAudio có thể đã ngủ)."""
        if self.lead_silence_ms <= 0 or \
                time.monotonic() - self._last_end < self.lead_silence_after_idle_s:
            return data
        silence = mp3_silence(data, self.lead_silence_ms)
        if not silence:
            return data
        # chèn sau thẻ ID3 (nếu có): khung im lặng thành khung đầu tiên của luồng
        cut = _id3_end(data)
        return data[:cut] + silence + data[cut:]

    def play(self, data: bytes) -> None:
        if not data:
            return
        try:
            self._play(data)
        finally:
            self._last_end = time.monotonic()

    def _play(self, data: bytes) -> None:
        if not self.external:
            try:
                self._play_python(data)
            except Exception as e:
                logger.warning("Lỗi phát âm thanh (dự phòng): %s", e)
            return
        try:
            subprocess.run(self.cmd, input=self.with_lead_silence(data), timeout=self.timeout_s,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except subprocess.TimeoutExpired:
            logger.warning("Phát âm thanh quá %ss — bỏ qua", self.timeout_s)
        except OSError as e:
            logger.warning("Lỗi phát âm thanh: %s", e)


def decode_audio_data(data_uri: str | None) -> bytes:
    """'data:audio/mpeg;base64,....' → bytes."""
    if not data_uri:
        return b""
    _, _, payload = data_uri.partition(",")
    try:
        return base64.b64decode(payload) if payload else b""
    except Exception:
        return b""


# --------------------------------------------------------------------------- #
# Client tới server.py
# --------------------------------------------------------------------------- #

class VoiceServerClient:
    def __init__(self, base_url: str, timeout_s: float, http: Any = None, user_id: str = ""):
        if http is None:
            import httpx
            http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s)
        self._http = http
        self._user_id = user_id
        self._headers = {}
        api_key = os.environ.get("VOICE_API_KEY", "")
        if api_key:
            self._headers["X-API-Key"] = api_key
        if user_id:
            self._headers["X-User-Id"] = user_id

    def process(self, text: str, home_id: str = "", speaker: str = "") -> dict:
        payload: dict[str, Any] = {"text": text, "homeId": home_id, "fuzzySnap": True}
        if self._user_id:
            payload["userId"] = self._user_id
        if speaker:
            payload["speaker"] = speaker   # server áp phân quyền của giọng này
        r = self._http.post("/api/voice/process", json=payload, headers=self._headers)
        r.raise_for_status()
        return r.json()

    def tts(self, text: str) -> bytes:
        r = self._http.get("/api/voice/tts", params={"text": text}, headers=self._headers)
        r.raise_for_status()
        return r.content

    def fetch(self, path: str) -> bytes:
        r = self._http.get(path, headers=self._headers)
        r.raise_for_status()
        return r.content

    def close(self) -> None:
        close = getattr(self._http, "close", None)
        if close:
            close()


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #

class EdgeRunner:
    def __init__(
        self,
        mic: MicStream,
        wake_stt: SpeechToText,
        command_stt: SpeechToText,
        client: VoiceServerClient,
        player: Player,
        edge_cfg: EdgeConfig,
        wake_cfg: WakeWordConfig,
        gate_cfg: AudioGateConfig,
        template_detector: TemplateWakeDetector | None = None,
        verify_cfg: WakeVerifyConfig | None = None,
        speaker: SpeakerVerifier | None = None,
    ):
        self.mic = mic
        # Xác thực giọng chủ nhà: chỉ giọng đã đăng ký mới gọi được wake word và ra lệnh
        self.speaker = speaker if (speaker is not None and speaker.config.enabled) else None
        self._wake_audio: np.ndarray | None = None
        self._wake_verified = False
        self._wake_speaker = ""
        self._learn_pending = None
        self.speaker_stats = {"wake_rejected": 0, "cmd_rejected": 0, "accepted": 0}
        self.template = template_detector if (template_detector and template_detector.ready) else None
        self._last_wake = 0.0
        self.wake_stt = wake_stt
        self.command_stt = command_stt
        self.client = client
        self.player = player
        self.cfg = edge_cfg
        self.spotter = WakeWordSpotter(wake_stt, wake_cfg, sample_rate=gate_cfg.sample_rate)
        self.matcher = WakeWordMatcher(wake_cfg)
        self.verify_cfg = verify_cfg or WakeVerifyConfig()
        self.verifier = build_verify_matcher(self.verify_cfg) if self.verify_cfg.enabled else None
        self.wake_stats = {"dtw_hits": 0, "verified": 0, "rejected": 0}
        self._last_context: np.ndarray | None = None   # audio ngay trước đoạn IDLE vừa thu
        self._verify_stt_obj = None
        self.gate = AudioGate(gate_cfg)
        self.cmd_gate = AudioGate(dataclasses.replace(
            gate_cfg,
            max_silence_ms=edge_cfg.command_max_silence_ms,
            preroll_ms=edge_cfg.command_preroll_ms,
        ))
        self.gate_cfg = gate_cfg
        self._ready_cache: dict[str, bytes] = {}
        self._command_last_used = time.monotonic()
        self._stop = threading.Event()
        self._last_command_audio: np.ndarray | None = None
        # Quản lý giọng chủ nhà từ web (app/speaker_admin.py): bật/tắt + thu mẫu bằng mic này
        self.admin = None
        self._speaker_obj = speaker
        self._pending_job: dict | None = None
        self._admin_next = 0.0
        self._admin_sigs: dict[str, Any] = {}

    def _save_command(self, audio: np.ndarray | None, text: str, resp: dict | None, stt_ms: float) -> None:
        """Lưu câu lệnh vừa nói (chỉ trên máy, thư mục gitignore) để tái hiện lỗi Whisper offline."""
        if not self.cfg.save_command_audio or audio is None or not len(audio):
            return
        try:
            import json
            import wave
            folder = Path(self.cfg.save_command_audio)
            if not folder.is_absolute():
                folder = VOICE_SERVICE_ROOT / folder
            folder.mkdir(parents=True, exist_ok=True)
            stem = time.strftime("%Y%m%d_%H%M%S")
            with wave.open(str(folder / f"{stem}.wav"), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(self.gate_cfg.sample_rate)
                w.writeframes(np.asarray(audio, dtype=np.int16).tobytes())
            info = {"whisper": text, "stt_ms": round(stt_ms),
                    "success": (resp or {}).get("success"), "message": (resp or {}).get("message"),
                    "transcript_after_fix": (resp or {}).get("transcript")}
            (folder / f"{stem}.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as e:
            logger.debug("Không lưu được câu lệnh: %s", e)

    # ---- tiện ích ----
    @property
    def chunk_s(self) -> float:
        return self.gate_cfg.chunk_ms / 1000

    def stop(self) -> None:
        self._stop.set()

    def play(self, data: bytes) -> None:
        """Phát loa với mic tắt (half-duplex) để loa không tự kích hoạt."""
        if not data:
            return
        with self.mic.muted():
            self.player.play(data)
            if self.cfg.playback_tail_ms:
                time.sleep(self.cfg.playback_tail_ms / 1000)

    def ready_audio(self) -> bytes:
        """Âm báo khi nghe wake word: file cố định, hoặc 1 câu ngẫu nhiên (cache theo câu)."""
        if self.cfg.ready_sound:
            p = Path(self.cfg.ready_sound)
            if not p.is_absolute():
                p = VOICE_SERVICE_ROOT / p
            if p.is_file():
                return p.read_bytes()
        texts = self.cfg.ready_texts or ["Dạ"]
        text = random.choice(texts)
        if text not in self._ready_cache:
            try:
                self._ready_cache[text] = self.client.tts(text)
            except Exception as e:
                logger.warning("Chưa lấy được âm báo '%s' từ server: %s", text, e)
                return next(iter(self._ready_cache.values()), b"")
        return self._ready_cache[text]

    def preload_ready_audio(self) -> None:
        for text in self.cfg.ready_texts:
            if text not in self._ready_cache:
                try:
                    self._ready_cache[text] = self.client.tts(text)
                except Exception as e:
                    logger.warning("Chưa lấy được âm báo '%s': %s", text, e)
                    return

    def _ensure_command_model(self) -> None:
        if not self.command_stt.is_loaded:
            with cpu_affinity(self.cfg.command_cpu_cores):
                self.command_stt.load_model()
        self._command_last_used = time.monotonic()

    def _maybe_unload_command_model(self) -> None:
        idle = self.cfg.command_idle_unload_s
        if idle > 0 and self.command_stt.is_loaded and \
                time.monotonic() - self._command_last_used > idle:
            logger.info("Giải phóng Whisper lệnh sau %.0fs không dùng", idle)
            self.command_stt.unload_model()

    # ---- thu đoạn nói ----
    def capture_segment(self, start_timeout_s: float | None, max_len_s: float,
                        keep_context: bool = False) -> np.ndarray | None:
        """Đọc mic qua AudioGate tới khi có 1 đoạn nói hoàn chỉnh.

        start_timeout_s: None = chờ vô hạn (chế độ IDLE).
        Đoạn dài hơn max_len_s bị bỏ (trả None ở chế độ lệnh, reset ở IDLE).
        """
        gate = self.gate if start_timeout_s is None else self.cmd_gate
        gate.reset()
        idle = start_timeout_s is None
        ctx_chunks = (max(0, self.verify_cfg.context_ms) // max(1, self.gate_cfg.chunk_ms)
                      if keep_context or (idle and self.verifier is not None) else 0)
        history: deque | None = deque(maxlen=int(max_len_s / self.chunk_s) + ctx_chunks
                                      + self.gate_cfg.max_silence_chunks
                                      + self.gate_cfg.preroll_chunks + 4) if ctx_chunks else None
        if idle or keep_context:
            self._last_context = None
        waited = 0.0
        recorded = 0.0
        discarding = False      # đang bỏ một đoạn nói quá dài, chờ tới khi im lặng
        quiet_chunks = 0
        while not self._stop.is_set():
            if idle and self.admin is not None and not gate.is_recording() and self.admin_tick():
                return None     # web yêu cầu thu mẫu giọng → step_idle xử lý
            chunk = self.mic.read(timeout=1.0)
            if chunk is None:
                if start_timeout_s is not None and not gate.is_recording():
                    waited += 1.0
                    if waited >= start_timeout_s:
                        return None
                else:
                    self._maybe_unload_command_model()
                continue
            if history is not None:
                history.append(chunk)
            if discarding:
                # Không feed gate (tránh buffer phình khi TV nói hàng giờ); chỉ đếm im lặng
                if compute_rms(chunk) < self.gate_cfg.rms_threshold:
                    quiet_chunks += 1
                    if quiet_chunks >= self.gate_cfg.max_silence_chunks:
                        discarding = False
                else:
                    quiet_chunks = 0
                continue
            gate.feed(chunk)
            if gate.is_recording():
                recorded += self.chunk_s
                if recorded > max_len_s:
                    if start_timeout_s is None:
                        # IDLE: nói dài (TV, trò chuyện) → bỏ, không tốn Whisper
                        gate.reset()
                        recorded = 0.0
                        discarding = True
                        quiet_chunks = 0
                        continue
                    gate.force_complete()  # chế độ lệnh: cắt tại max
            elif gate.state == "waiting":
                recorded = 0.0
                if start_timeout_s is not None:
                    waited += self.chunk_s
                    if waited >= start_timeout_s:
                        return None
            if gate.is_speech_complete():
                if history is not None:
                    start = len(history) - gate.buffered_chunks
                    pre = list(history)[max(0, start - ctx_chunks):max(0, start)]
                    self._last_context = np.concatenate(pre) if pre else None
                audio = gate.get_audio()
                gate.reset()
                return audio
        return None

    # ---- xử lý ----
    def transcribe_command(self, audio: np.ndarray) -> str:
        return self.matcher.strip_wake(self._transcribe_raw(audio))

    def _verify_match(self, text: str, skip: int):
        m = self.verifier.match(text)
        if m is None and skip > 0:
            words = text.split()
            for k in range(1, min(skip, len(words) - 1) + 1):
                m = self.verifier.match(" ".join(words[k:]))
                if m is not None:
                    break
        return m

    def _save_wake(self, audio: np.ndarray, text: str, ok: bool, dtw_score: float) -> None:
        """--save-audio: lưu cả đoạn wake (gồm context) để xem Zipformer nghe gì."""
        if not self.cfg.save_command_audio:
            return
        try:
            import json
            import wave
            folder = Path(self.cfg.save_command_audio)
            if not folder.is_absolute():
                folder = VOICE_SERVICE_ROOT / folder
            folder = folder / "wake"
            folder.mkdir(parents=True, exist_ok=True)
            stem = time.strftime("%Y%m%d_%H%M%S") + ("_ok" if ok else "_rej")
            with wave.open(str(folder / f"{stem}.wav"), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(self.gate_cfg.sample_rate)
                w.writeframes(np.asarray(audio, dtype=np.int16).tobytes())
            (folder / f"{stem}.json").write_text(json.dumps(
                {"stt": text, "dtw": round(float(dtw_score), 2), "verified": ok}, ensure_ascii=False),
                encoding="utf-8")
        except Exception as e:
            logger.debug("Không lưu được đoạn wake: %s", e)

    def verify_wake(self, audio: np.ndarray, dtw_score: float = 0.0,
                    context: np.ndarray | None = None) -> tuple[bool, str | None]:
        """Lớp 2: STT lệnh (Zipformer VI) trên đoạn lớp 1 (DTW) đã khớp.

        Trả (đã xác thực, phần lệnh sau wake). Phần lệnh = None khi lớp 2 tắt
        (khi đó caller tự cắt audio sau wake như cũ).
        """
        if self.verifier is None:
            return True, None
        self.wake_stats["dtw_hits"] += 1
        vc = self.verify_cfg
        ctx = np.asarray(context, dtype=np.int16) if context is not None and len(context) else None
        full = np.concatenate([ctx, audio]) if ctx is not None else audio
        stt = self._verify_stt()
        t0 = time.perf_counter()
        text = self._transcribe_raw(full, stt)
        m = self._verify_match(text, vc.skip_tokens)
        remainder = m.remainder if m is not None else None
        heard = text
        if m is None and 0 < vc.head_ratio < 1:
            # Lần 2: chỉ phần đầu đoạn ("Hes-ta", bỏ "ơi") — Zipformer đọc đúng hơn nhiều
            head = audio[: int(len(audio) * vc.head_ratio)]
            head_text = self._transcribe_raw(np.concatenate([ctx, head]) if ctx is not None else head, stt)
            heard = f"{text} | đầu: {head_text}"
            if self._verify_match(head_text, vc.skip_tokens) is not None:
                remainder = ""      # không biết chắc phần lệnh → đáp "Dạ" rồi nghe lệnh
        ms = (time.perf_counter() - t0) * 1000
        ok = remainder is not None
        self._save_wake(full, heard, ok, dtw_score)
        if not ok:
            self.wake_stats["rejected"] += 1
            logger.info("✋ Bỏ wake giả: DTW=%.2f nhưng STT %.0fms nghe '%s' (không phải 'Hesta')",
                        dtw_score, ms, heard)
            return False, None
        self.wake_stats["verified"] += 1
        logger.info("✔ Xác thực wake: '%s' (STT %.0fms)", heard, ms)
        return True, remainder

    def _verify_stt(self):
        """STT cho lớp 2: cùng model Zipformer đã nạp (không tốn thêm RAM), pad dài hơn."""
        cfg = getattr(self.command_stt, "config", None)
        if cfg is None or str(cfg.engine or "").lower() != "sherpa_zipformer":
            return self.command_stt
        self._ensure_command_model()
        shared = getattr(self.command_stt, "_sherpa", None)
        if self._verify_stt_obj is None or self._verify_stt_obj._sherpa is not shared:
            v = SpeechToText(dataclasses.replace(
                cfg, pad_head_ms=self.verify_cfg.pad_head_ms, pad_tail_ms=self.verify_cfg.pad_tail_ms))
            v._sherpa = shared
            self._verify_stt_obj = v
        return self._verify_stt_obj

    def _transcribe_raw(self, audio: np.ndarray, stt=None) -> str:
        self._ensure_command_model()
        with cpu_affinity(self.cfg.command_cpu_cores):
            stt_res = (stt or self.command_stt).transcribe(audio)
            text = stt_res.text
            # Chỉ thử lại không prompt cho faster_whisper khi decoder dừng sớm (không phải do VAD cắt sạch nhiễu)
            is_whisper = getattr(self.command_stt, "config", None) is not None and (
                (self.command_stt.config.engine or "faster_whisper").lower() == "faster_whisper"
            )
            vad_skipped_all = stt_res.duration_ms < 100 and not stt_res.segments
            if is_whisper and not text.strip() and not vad_skipped_all and voiced_ms(audio, 0.35) >= 200:
                retry = SpeechToText(dataclasses.replace(
                    self.command_stt.config, initial_prompt=None, hotwords=None,
                    temperature=None, vad_filter=False))
                retry._model = self.command_stt._model
                t0 = time.perf_counter()
                text = retry.transcribe(audio).text
                logger.info("STT rỗng → thử lại không prompt (%.0fms): '%s'", (time.perf_counter() - t0) * 1000, text)
        self._command_last_used = time.monotonic()
        if _is_whisper_hallucination(text):
            logger.info("Bỏ câu Whisper tự bịa: '%s'", text)
            return ""
        return text

    # ---- xác thực giọng người nói ----
    def speaker_ok_wake(self, audio: np.ndarray, score_audio: np.ndarray | None = None) -> bool:
        """Sau khi nhận ra wake word: giọng phải gần giọng đã đăng ký (ngưỡng nới vì câu ngắn).
        Sai giọng → im lặng bỏ qua (TV, người lạ không làm hệ thống "thức dậy")."""
        self._wake_audio = None
        self._wake_verified = False
        self._wake_speaker = ""
        self._learn_pending = None
        if self.speaker is None:
            return True
        if not self.speaker.has_speakers():
            if self.speaker.config.allow_when_no_enrollment:
                logger.warning("🔓 Xác thực giọng đang bật nhưng chưa ai đăng ký — tạm cho qua")
                return True
            return False
        # score_audio: đoạn wake kèm ~0,6 s audio ngay trước (giống mẫu wake đăng ký từ log trên Pi)
        sa = audio if score_audio is None else score_audio
        if hasattr(self.speaker, "verify_wake"):
            r = self.speaker.verify_wake(sa)
        else:
            r = self.speaker.verify(audio, threshold=self.speaker.config.wake_threshold)
        if not r.accepted and r.reason.startswith("câu quá ngắn"):
            self._wake_audio = np.asarray(audio)   # quá ngắn để kết luận → để câu lệnh quyết định
            return True
        logger.info("🔐 Giọng lúc wake: %s (điểm %.2f, %.0fms)", r.speaker or "KHÔNG KHỚP", r.score, r.ms)
        if not r.accepted:
            self.speaker_stats["wake_rejected"] += 1
            return False
        self._wake_audio = np.asarray(audio)
        self._wake_verified = True
        self._wake_speaker = r.speaker or ""
        cfg = self.speaker.config
        if (getattr(cfg, "learn_wake", False) and getattr(r, "embedding", None) is not None
                and r.speaker and r.score >= cfg.wake_print_threshold + cfg.learn_margin):
            self._learn_pending = (r.speaker, r.embedding)   # chỉ học khi có lệnh theo sau
        return True

    def _learn_after_command(self) -> None:
        pending, self._learn_pending = self._learn_pending, None
        if pending is None or self.speaker is None or not hasattr(self.speaker, "learn_wake"):
            return
        try:
            n = self.speaker.learn_wake(*pending)
            logger.info("🔐 Tự học thêm câu gọi của %s (đã học %d câu)", pending[0], n)
        except Exception as e:
            logger.warning("Không lưu được câu gọi tự học: %s", e)

    def speaker_ok_command(self, audio: np.ndarray | None) -> bool:
        """Trước khi gửi lệnh lên server: kiểm tra giọng trên (đoạn wake + câu lệnh)."""
        if self.speaker is None or audio is None or not len(audio):
            return True
        if not self.speaker.has_speakers():
            return self.speaker.config.allow_when_no_enrollment
        if getattr(self, "_wake_verified", False) and getattr(self.speaker.config, "trust_verified_wake", False):
            # Câu gọi vừa rồi đã khớp mẫu wake riêng → tin cả lượt lệnh (giọng nói lệnh hay đổi: dẹo, câu ngắn)
            logger.info("🔐 Giọng ra lệnh: tin theo câu gọi đã xác thực")
            self.speaker_stats["accepted"] += 1
            return True
        wake = self._wake_audio
        # Lệnh liền câu ("Hét ta ơi bật đèn"): audio đã chứa sẵn phần wake → không ghép lại
        contains_wake = wake is not None and (wake is audio or (len(wake) == len(audio)) or
                                              np.shares_memory(wake, audio))
        joined = np.asarray(audio) if wake is None or contains_wake else np.concatenate([wake, np.asarray(audio)])
        r = self.speaker.verify(joined)
        logger.info("🔐 Giọng ra lệnh: %s (điểm %.2f, %.0fms)", r.speaker or "KHÔNG KHỚP", r.score, r.ms)
        if r.accepted:
            self.speaker_stats["accepted"] += 1
            self._wake_speaker = r.speaker or ""
            return True
        self.speaker_stats["cmd_rejected"] += 1
        try:
            self.play(self.client.tts(self.speaker.config.reject_text))
        except Exception as e:
            logger.debug("Không phát được câu từ chối: %s", e)
        return False

    def command_speaker(self) -> str:
        """Tên giọng đã xác thực cho lượt lệnh này ("" khi tắt xác thực giọng / chưa ai đăng ký)."""
        if self.speaker is None or not self.speaker.has_speakers():
            return ""
        return getattr(self, "_wake_speaker", "") or ""

    def handle_command(self, text: str, t_speech_end: float | None = None, stt_ms: float = 0.0,
                       audio: np.ndarray | None = None) -> dict | None:
        """t_speech_end: perf_counter lúc người dùng nói xong (để log tổng thời gian phản hồi).
        audio: đoạn âm thanh của lệnh — có thì kiểm tra giọng người nói trước khi gửi."""
        if not text.strip():
            return None
        if not self.speaker_ok_command(audio):
            logger.info("⛔ Bỏ lệnh '%s': giọng không thuộc người đã đăng ký", text)
            return None
        logger.info("📝 Lệnh: '%s' → gửi %s", text, self.cfg.server_url)
        t0 = time.perf_counter()
        try:
            resp = self.client.process(text, self.cfg.home_id, speaker=self.command_speaker())
        except Exception as e:
            logger.error("Gọi voice server lỗi (%s): %s", type(e).__name__, e)
            return None
        server_ms = (time.perf_counter() - t0) * 1000
        logger.info("%s %s (server %.0fms)", "✅" if resp.get("success") else "❌",
                    resp.get("message", ""), server_ms)
        if getattr(self, "_learn_pending", None) is not None:
            self._learn_after_command()
        audio = decode_audio_data(resp.get("audioData"))
        if not audio and resp.get("audioUrl"):
            try:
                audio = self.client.fetch(resp["audioUrl"])
            except Exception as e:
                logger.debug("Không tải được audioUrl: %s", e)
        if not audio and resp.get("message"):
            try:  # server không kèm audio → xin TTS riêng, tránh im lặng
                audio = self.client.tts(resp["message"])
            except Exception as e:
                logger.warning("Server không trả audio và TTS lỗi: %s", e)
        if not audio:
            logger.warning("Không có audio phản hồi để phát")
        if t_speech_end is not None:
            total = (time.perf_counter() - t_speech_end) * 1000
            wait = self.cfg.command_max_silence_ms
            logger.info("⏱ Phản hồi sau %.0fms kể từ lúc nói xong = chờ im lặng %dms + STT %.0fms "
                        "+ server %.0fms + lấy audio %.0fms",
                        total + wait, wait, stt_ms, server_ms, max(0.0, total - stt_ms - server_ms))
        self.play(audio)
        return resp

    def listen_and_handle(self) -> None:
        """Sau wake word: nghe lệnh, gửi server, nghe tiếp nếu server hỏi lại."""
        turns = 1 + max(0, self.cfg.follow_up_turns)
        rewakes = 0
        while turns > 0:
            logger.info("🎧 Đang nghe lệnh (chờ tối đa %.0fs)...", self.cfg.listen_timeout_s)
            audio = self.capture_segment(self.cfg.listen_timeout_s, self.cfg.max_command_s)
            if audio is None:
                logger.info("⌛ Không nghe thấy lệnh — quay lại chờ wake word")
                return
            # Gọi lại "Hesta ơi" khi đang chờ lệnh → đáp lại và nghe tiếp (không gửi lên server)
            if self.template is not None and rewakes < 2:
                m = self.template.check(audio)
                if m is not None and self.verifier is not None:
                    # Lớp 2 trên cả đoạn: dùng luôn văn bản làm lệnh, không chạy STT lần 2
                    t0 = time.perf_counter()
                    text = self._transcribe_raw(audio)
                    stt_ms = (time.perf_counter() - t0) * 1000
                    vm = self.verifier.match(text)
                    if vm is not None and not vm.remainder.strip():
                        if not self._rewake_speaker_ok(audio):
                            return
                        rewakes += 1
                        logger.info("⚡ Gọi lại wake word khi đang chờ lệnh ('%s') — đáp lại", text)
                        self.play(self.ready_audio())
                        continue
                    text = vm.remainder if vm is not None else self.matcher.strip_wake(text)
                    turns -= 1
                    if not text.strip() or _is_noise_only(text):
                        logger.info("Bỏ tiếng ồn/từ đệm khi chưa có lệnh ('%s') — tiếp tục chờ", text)
                        continue
                    resp = self.handle_command(text, t_speech_end=t0, stt_ms=stt_ms, audio=audio)
                    self._save_command(audio, text, resp, stt_ms)
                    if not resp or not resp.get("needsFollowUp"):
                        return
                    continue
                if m is not None:
                    rest = audio[m.end_sample:]
                    if len(rest) / self.gate_cfg.sample_rate < self.cfg.one_shot_min_extra_s:
                        if not self._rewake_speaker_ok(audio):
                            return
                        rewakes += 1
                        logger.info("⚡ Gọi lại wake word khi đang chờ lệnh — đáp lại")
                        self.play(self.ready_audio())
                        continue
                    audio = rest
            # Tiếng gõ phím / va chạm (không có giọng) hoặc tiếng ù nền nhỏ → bỏ, không gửi server
            min_cmd_peak = max(220.0, self.gate_cfg.rms_threshold * 1.15)
            if voiced_ms(audio, 0.35) < 100 or peak_rms(audio) < min_cmd_peak:
                logger.info("Bỏ đoạn nhiễu nền/không có giọng nói — tiếp tục chờ lệnh")
                turns -= 1
                continue
            t0 = time.perf_counter()
            text = self.transcribe_command(audio)
            stt_ms = (time.perf_counter() - t0) * 1000
            logger.info("STT lệnh %.0fms: '%s'", stt_ms, text)
            turns -= 1
            if not text.strip() or _is_noise_only(text):
                logger.info("Bỏ tiếng ồn/từ đệm khi chưa có lệnh ('%s') — tiếp tục chờ", text)
                self._save_command(audio, text, None, stt_ms)
                continue
            resp = self.handle_command(text, t_speech_end=t0, stt_ms=stt_ms, audio=audio)
            self._save_command(audio, text, resp, stt_ms)
            if not resp or not resp.get("needsFollowUp"):
                return

    def _rewake_speaker_ok(self, audio: np.ndarray) -> bool:
        """Gọi lại wake word trong lúc chờ lệnh cũng phải đúng giọng (người khác không chen vào phiên)."""
        if self.speaker is None or self.speaker_ok_wake(audio):
            return True
        logger.info("⛔ Gọi lại bởi giọng không thuộc người đã đăng ký — kết thúc phiên")
        return False

    def _detect_template(self, audio: np.ndarray) -> bool:
        """Engine 'template': MFCC+DTW. Xử lý luôn lệnh liền câu. True nếu đã wake."""
        wcfg = self.spotter.config
        if not self.spotter.segment_ok(audio):
            return False
        now = time.monotonic()
        if now - self._last_wake < wcfg.cooldown_s:
            return False
        match = self.template.check(audio)
        if match is None:
            return False
        logger.info("⚡ Wake lớp 1 (mẫu %s, DTW=%.2f, %.0fms)", match.template, match.score, match.elapsed_ms)
        ok, remainder = self.verify_wake(audio, match.score, self._last_context)
        if not ok:
            return False
        ctx = self._last_context
        with_ctx = np.concatenate([np.asarray(ctx, dtype=np.int16), audio]) if ctx is not None and len(ctx) else None
        if not self.speaker_ok_wake(audio, score_audio=with_ctx):
            logger.info("⛔ Wake bị bỏ qua: giọng không thuộc người đã đăng ký")
            return False
        self._last_wake = now
        if remainder is not None:
            # Lớp 2 đã có văn bản cả đoạn → lệnh liền câu dùng luôn, không chạy STT lần 2
            if len(remainder.split()) >= 2 and not _is_noise_only(remainder):
                resp = self.handle_command(remainder, audio=audio)
                self._save_command(audio, remainder, resp, 0.0)
                if resp and resp.get("needsFollowUp"):
                    self.listen_and_handle()
                return True
            self.play(self.ready_audio())
            self.listen_and_handle()
            return True
        rest = audio[match.end_sample:]
        if len(rest) / self.gate_cfg.sample_rate >= self.cfg.one_shot_min_extra_s \
                and voiced_ms(rest, 0.35) >= 120:
            t0 = time.perf_counter()
            text = self.transcribe_command(rest)
            stt_ms = (time.perf_counter() - t0) * 1000
            if len(text.split()) >= 2:
                resp = self.handle_command(text, t_speech_end=t0, stt_ms=stt_ms, audio=rest)
                self._save_command(rest, text, resp, stt_ms)
                if resp and resp.get("needsFollowUp"):
                    self.listen_and_handle()
                return True
        self.play(self.ready_audio())
        self.listen_and_handle()
        return True

    def step_idle(self) -> None:
        audio = self.capture_segment(None, self.spotter.config.max_segment_s)
        if self._pending_job is not None:
            job, self._pending_job = self._pending_job, None
            self.run_admin_job(job)
            return
        if audio is None:
            return
        if self.admin is not None and self.admin.held():
            logger.info("⏸ Đang thu mẫu giọng trên web — bỏ qua câu gọi")
            return
        if self.template is not None:
            with cpu_affinity(self.cfg.wake_cpu_cores):
                self._detect_template(audio)
            return
        with cpu_affinity(self.cfg.wake_cpu_cores):
            match = self.spotter.check(audio)
        if match is None:
            return
        if not self.speaker_ok_wake(audio):
            logger.info("⛔ Wake bị bỏ qua: giọng không thuộc người đã đăng ký")
            return

        seg_s = len(audio) / self.gate_cfg.sample_rate
        # >= 2 từ sau wake word mới coi là lệnh liền câu (tránh gửi "đi", "nào" lên server)
        one_shot = len(match.remainder.split()) >= 2 or \
            seg_s > self.spotter.config.check_window_s + self.cfg.one_shot_min_extra_s
        if one_shot:
            text = self.transcribe_command(audio)
            if text.strip():
                resp = self.handle_command(text, audio=audio)
                if resp and resp.get("needsFollowUp"):
                    self.listen_and_handle()
                return

        self.play(self.ready_audio())   # mic tắt + xả buffer → bỏ luôn phần "ơi"
        self.listen_and_handle()

    # ---- giọng chủ nhà quản lý từ web ----
    def admin_tick(self, interval_s: float = 0.5) -> bool:
        """Gọi định kỳ khi đang chờ wake: báo còn sống, nạp lại cài đặt/mẫu, nhận yêu cầu thu.
        True = có yêu cầu thu mẫu đang chờ."""
        now = time.monotonic()
        if now < self._admin_next:
            return self._pending_job is not None
        self._admin_next = now + interval_s
        try:
            self.admin.touch_heartbeat()
            self.sync_admin_settings()
            if self._pending_job is None:
                self._pending_job = self.admin.next_job()
        except Exception:
            logger.exception("Lỗi đồng bộ giọng chủ nhà")
        return self._pending_job is not None

    def sync_admin_settings(self) -> None:
        a, obj = self.admin, self._speaker_obj
        if obj is not None:
            sig = Path(obj.config.store_path).stat().st_mtime if Path(obj.config.store_path).exists() else 0.0
            if self._admin_sigs.get("store") not in (None, sig):
                obj.load_store()
                logger.info("🔐 Đã nạp lại mẫu giọng: %s", ", ".join(obj.speakers) or "(chưa có ai)")
            self._admin_sigs["store"] = sig
        want = obj if (obj is not None and a.enabled()) else None
        if (want is None) != (self.speaker is None):
            logger.info("🔐 Xác thực giọng %s (cài đặt từ web)", "BẬT" if want is not None else "TẮT")
        self.speaker = want
        tsig = a.templates_signature()
        if self.template is not None and self._admin_sigs.get("tpl") not in (None, tsig):
            self.template.reload()
        self._admin_sigs["tpl"] = tsig

    def run_admin_job(self, job: dict) -> None:
        kind = job.get("kind", "")
        logger.info("🎙️ Web yêu cầu thu mẫu (%s) — đang nghe...", kind)
        ctx_keep = kind in ("wake", "test")
        audio = self.capture_segment(float(job.get("start_timeout_s", 8.0)), float(job.get("max_len_s", 5.0)),
                                     keep_context=ctx_keep)
        ctx = self._last_context if ctx_keep else None
        self._last_context = None
        if audio is None:
            self.admin.finish_job(job["id"], None, error="timeout")
            logger.info("🎙️ Không nghe thấy giọng trong lúc thu mẫu")
            return
        n_ctx = len(ctx) if ctx is not None else 0
        full = np.concatenate([np.asarray(ctx, dtype=np.int16), audio]) if n_ctx else audio
        self.admin.finish_job(job["id"], full, ctx_samples=n_ctx)
        logger.info("🎙️ Đã thu mẫu %s: %.1f s", kind, len(audio) / self.gate_cfg.sample_rate)

    def run(self) -> None:
        logger.info("🎤 Đang chờ wake word 'Hesta' / 'Hesta ơi'...")
        while not self._stop.is_set():
            try:
                self.step_idle()
            except Exception:
                logger.exception("Lỗi vòng edge — tiếp tục")
                time.sleep(0.5)


# --------------------------------------------------------------------------- #
# Khởi tạo từ config
# --------------------------------------------------------------------------- #

def _dataclass_from(cls, raw: dict | None, **overrides):
    raw = dict(raw or {})
    raw.update(overrides)
    fields = cls.__dataclass_fields__
    kwargs = {}
    for k, v in raw.items():
        if k not in fields:
            continue
        if isinstance(v, list) and isinstance(getattr(cls(), k, None), tuple):
            v = tuple(v)
        kwargs[k] = v
    return cls(**kwargs)


def build_configs(raw: dict) -> dict:
    edge_raw = raw.get("edge", {}) or {}
    stt_raw = raw.get("stt", {}) or {}
    wake_raw = raw.get("wake_word", {}) or {}

    edge_cfg = _dataclass_from(EdgeConfig, edge_raw)
    if not edge_cfg.home_id:
        edge_cfg.home_id = os.environ.get("HESTA_HOME_ID", "")
    if not edge_cfg.home_id:
        logger.warning("⚠️ Chưa đặt HESTA_HOME_ID — lệnh giọng nói sẽ tìm thiết bị của MỌI nhà trong hệ thống. "
                       "Đặt HESTA_HOME_ID trong .env của Pi để chỉ điều khiển nhà này.")
    if not edge_cfg.user_id:
        edge_cfg.user_id = os.environ.get("HESTA_USER_ID", "")
    wake_cfg = _dataclass_from(WakeWordConfig, wake_raw)
    mic_cfg = _dataclass_from(MicConfig, edge_raw.get("mic"))
    gate_raw = {**(raw.get("audio_gate", {}) or {}), **(edge_raw.get("audio_gate", {}) or {})}
    gate_cfg = _dataclass_from(AudioGateConfig, gate_raw,
                               chunk_ms=mic_cfg.chunk_ms, sample_rate=mic_cfg.target_rate)

    # STT lệnh: nếu dùng sherpa_zipformer thì không kế thừa prompt/hotwords của Whisper
    cmd_stt_raw = dict(edge_raw.get("command_stt") or {})
    if str(cmd_stt_raw.get("engine", "")).lower() == "sherpa_zipformer":
        command_stt_cfg = _dataclass_from(STTConfig, cmd_stt_raw)
    else:
        command_stt_cfg = _dataclass_from(STTConfig, {**stt_raw, **cmd_stt_raw})
    # Whisper wake: model nhỏ nhất, greedy, prompt chỉ có "Hesta"
    wake_stt_defaults = {
        "model_size": "tiny", "language": "vi", "compute_type": "int8",
        "vad_filter": False, "temperature": 0.0, "condition_on_previous_text": False,
        "beam_size": 1, "without_timestamps": True, "cpu_threads": 1,
        # KHÔNG dùng initial_prompt/hotwords "Hesta": Whisper tiny bị kéo theo prompt
        # và ảo giác "Hesta Hesta Hesta..." với câu không liên quan (đã gặp khi test thật).
        "max_new_tokens": 12, "no_repeat_ngram_size": 2, "repetition_penalty": 1.0,
    }
    wake_stt_cfg = _dataclass_from(STTConfig, {**wake_stt_defaults, **(wake_raw.get("stt") or {})})
    template_cfg = _dataclass_from(TemplateWakeConfig, wake_raw.get("template"))
    verify_raw = dict(wake_raw.get("verify") or {})
    if "phonetic_patterns" in verify_raw:
        verify_raw["phonetic_patterns"] = tuple(tuple(p) for p in verify_raw["phonetic_patterns"])
    verify_cfg = _dataclass_from(WakeVerifyConfig, verify_raw)
    speaker_cfg = _dataclass_from(SpeakerVerifyConfig, raw.get("speaker_verify"))
    for attr in ("model", "store_path"):   # đường dẫn tương đối tính từ thư mục voice-service
        p = Path(getattr(speaker_cfg, attr))
        if not p.is_absolute():
            setattr(speaker_cfg, attr, str(VOICE_SERVICE_ROOT / p))
    return {"edge": edge_cfg, "wake": wake_cfg, "mic": mic_cfg, "gate": gate_cfg,
            "command_stt": command_stt_cfg, "wake_stt": wake_stt_cfg,
            "template": template_cfg, "verify": verify_cfg, "speaker": speaker_cfg,
            "engine": str(wake_raw.get("engine", "template"))}


def main(config_path: str | Path, save_audio: str = "") -> None:
    import signal

    import yaml
    from dotenv import load_dotenv

    load_dotenv()
    with open(config_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfgs = build_configs(raw)
    edge_cfg: EdgeConfig = cfgs["edge"]
    if save_audio:
        edge_cfg.save_command_audio = save_audio
        logger.info("💾 Lưu từng câu lệnh vào %s (chỉ trên máy này)", save_audio)

    _set_nice(edge_cfg.nice)

    template = None
    if cfgs["engine"] == "template":
        template = TemplateWakeDetector(cfgs["template"], base_dir=VOICE_SERVICE_ROOT)
        if not template.ready:
            logger.warning("Chưa có mẫu giọng trong %s — tạm dùng Whisper tiny. "
                           "Ghi mẫu: python scripts/edge_mic_check.py --enroll 5 --label hesta",
                           template.dir)
            template = None
    wake_stt = SpeechToText(cfgs["wake_stt"])
    if template is None:  # chỉ nạp Whisper tiny khi không có mẫu giọng
        with cpu_affinity(edge_cfg.wake_cpu_cores):
            wake_stt.load_model()
    command_stt = SpeechToText(cfgs["command_stt"])
    if edge_cfg.preload_command_model:
        with cpu_affinity(edge_cfg.command_cpu_cores):
            command_stt.load_model()

    client = VoiceServerClient(edge_cfg.server_url, edge_cfg.request_timeout_s, user_id=edge_cfg.user_id)
    player = Player(edge_cfg.player_cmd, lead_silence_ms=edge_cfg.lead_silence_ms,
                    lead_silence_after_idle_s=edge_cfg.lead_silence_after_idle_s)

    try:
        mic = MicStream(cfgs["mic"])
    except Exception as e:
        logger.error("Không mở được mic: %s", e)
        sys.exit(1)

    from app.speaker_admin import SpeakerAdminStore
    admin = SpeakerAdminStore(VOICE_SERVICE_ROOT / "data", Path(cfgs["template"].templates_dir)
                              if Path(cfgs["template"].templates_dir).is_absolute()
                              else VOICE_SERVICE_ROOT / cfgs["template"].templates_dir,
                              default_enabled=cfgs["speaker"].enabled)
    speaker_on = admin.enabled()          # cài đặt từ web (nếu có) thắng config
    speaker = None
    if Path(cfgs["speaker"].model).exists():
        speaker = SpeakerVerifier(cfgs["speaker"])
        if speaker_on:
            with cpu_affinity(edge_cfg.command_cpu_cores):
                speaker.embed(np.zeros(16000, dtype=np.float32))   # nạp model trước, lần đầu không bị trễ
    logger.info("🔐 Xác thực giọng %s — đã đăng ký: %s", "BẬT" if speaker_on else "TẮT",
                ", ".join(speaker.speakers) if speaker else "(không có model)")

    runner = EdgeRunner(mic, wake_stt, command_stt, client, player, edge_cfg,
                        cfgs["wake"], cfgs["gate"], template_detector=template,
                        verify_cfg=cfgs["verify"], speaker=speaker if speaker_on else None)
    runner._speaker_obj = speaker
    runner.admin = admin

    def _shutdown(signum, frame):
        logger.info("Đang dừng voice edge...")
        runner.stop()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    runner.preload_ready_audio()  # lấy sẵn các câu âm báo (nếu server đã chạy)
    with mic:
        runner.run()
    client.close()
    logger.info("Bye!")
