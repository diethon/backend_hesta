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
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from app.audio_gate import AudioGate, AudioGateConfig, compute_rms
from app.mic_input import MicConfig, MicStream
from app.stt import SpeechToText, STTConfig
from app.wake_template import TemplateWakeConfig, TemplateWakeDetector, peak_rms, voiced_ms
from app.wake_word import WakeWordConfig, WakeWordMatcher, WakeWordSpotter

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

class Player:
    """Phát bytes âm thanh (mp3/wav) qua lệnh ngoài (ffplay/mpg123/paplay).

    Dùng process ngoài: không nạp decoder vào Python, đi qua PulseAudio/PipeWire
    nên loa Bluetooth đã ghép đôi hoạt động không cần cấu hình ALSA.
    """

    def __init__(self, cmd: list[str], timeout_s: float = 30.0):
        self.cmd = list(cmd)
        self.timeout_s = timeout_s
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

    def play(self, data: bytes) -> None:
        if not data:
            return
        if not self.external:
            try:
                self._play_python(data)
            except Exception as e:
                logger.warning("Lỗi phát âm thanh (dự phòng): %s", e)
            return
        try:
            subprocess.run(self.cmd, input=data, timeout=self.timeout_s,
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

    def process(self, text: str, home_id: str = "") -> dict:
        payload: dict[str, Any] = {"text": text, "homeId": home_id, "fuzzySnap": True}
        if self._user_id:
            payload["userId"] = self._user_id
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
    ):
        self.mic = mic
        self.template = template_detector if (template_detector and template_detector.ready) else None
        self._last_wake = 0.0
        self.wake_stt = wake_stt
        self.command_stt = command_stt
        self.client = client
        self.player = player
        self.cfg = edge_cfg
        self.spotter = WakeWordSpotter(wake_stt, wake_cfg, sample_rate=gate_cfg.sample_rate)
        self.matcher = WakeWordMatcher(wake_cfg)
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
    def capture_segment(self, start_timeout_s: float | None, max_len_s: float) -> np.ndarray | None:
        """Đọc mic qua AudioGate tới khi có 1 đoạn nói hoàn chỉnh.

        start_timeout_s: None = chờ vô hạn (chế độ IDLE).
        Đoạn dài hơn max_len_s bị bỏ (trả None ở chế độ lệnh, reset ở IDLE).
        """
        gate = self.gate if start_timeout_s is None else self.cmd_gate
        gate.reset()
        waited = 0.0
        recorded = 0.0
        discarding = False      # đang bỏ một đoạn nói quá dài, chờ tới khi im lặng
        quiet_chunks = 0
        while not self._stop.is_set():
            chunk = self.mic.read(timeout=1.0)
            if chunk is None:
                if start_timeout_s is not None and not gate.is_recording():
                    waited += 1.0
                    if waited >= start_timeout_s:
                        return None
                else:
                    self._maybe_unload_command_model()
                continue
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
                audio = gate.get_audio()
                gate.reset()
                return audio
        return None

    # ---- xử lý ----
    def transcribe_command(self, audio: np.ndarray) -> str:
        self._ensure_command_model()
        with cpu_affinity(self.cfg.command_cpu_cores):
            stt_res = self.command_stt.transcribe(audio)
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
        return self.matcher.strip_wake(text)

    def handle_command(self, text: str, t_speech_end: float | None = None, stt_ms: float = 0.0) -> dict | None:
        """t_speech_end: perf_counter lúc người dùng nói xong (để log tổng thời gian phản hồi)."""
        if not text.strip():
            return None
        logger.info("📝 Lệnh: '%s' → gửi %s", text, self.cfg.server_url)
        t0 = time.perf_counter()
        try:
            resp = self.client.process(text, self.cfg.home_id)
        except Exception as e:
            logger.error("Gọi voice server lỗi (%s): %s", type(e).__name__, e)
            return None
        server_ms = (time.perf_counter() - t0) * 1000
        logger.info("%s %s (server %.0fms)", "✅" if resp.get("success") else "❌",
                    resp.get("message", ""), server_ms)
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
                if m is not None:
                    rest = audio[m.end_sample:]
                    if len(rest) / self.gate_cfg.sample_rate < self.cfg.one_shot_min_extra_s:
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
            resp = self.handle_command(text, t_speech_end=t0, stt_ms=stt_ms)
            self._save_command(audio, text, resp, stt_ms)
            if not resp or not resp.get("needsFollowUp"):
                return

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
        self._last_wake = now
        logger.info("⚡ Wake (mẫu %s, DTW=%.2f, %.0fms)", match.template, match.score, match.elapsed_ms)
        rest = audio[match.end_sample:]
        if len(rest) / self.gate_cfg.sample_rate >= self.cfg.one_shot_min_extra_s \
                and voiced_ms(rest, 0.35) >= 120:
            t0 = time.perf_counter()
            text = self.transcribe_command(rest)
            stt_ms = (time.perf_counter() - t0) * 1000
            if len(text.split()) >= 2:
                resp = self.handle_command(text, t_speech_end=t0, stt_ms=stt_ms)
                self._save_command(rest, text, resp, stt_ms)
                if resp and resp.get("needsFollowUp"):
                    self.listen_and_handle()
                return True
        self.play(self.ready_audio())
        self.listen_and_handle()
        return True

    def step_idle(self) -> None:
        audio = self.capture_segment(None, self.spotter.config.max_segment_s)
        if audio is None:
            return
        if self.template is not None:
            with cpu_affinity(self.cfg.wake_cpu_cores):
                self._detect_template(audio)
            return
        with cpu_affinity(self.cfg.wake_cpu_cores):
            match = self.spotter.check(audio)
        if match is None:
            return

        seg_s = len(audio) / self.gate_cfg.sample_rate
        # >= 2 từ sau wake word mới coi là lệnh liền câu (tránh gửi "đi", "nào" lên server)
        one_shot = len(match.remainder.split()) >= 2 or \
            seg_s > self.spotter.config.check_window_s + self.cfg.one_shot_min_extra_s
        if one_shot:
            text = self.transcribe_command(audio)
            if text.strip():
                resp = self.handle_command(text)
                if resp and resp.get("needsFollowUp"):
                    self.listen_and_handle()
                return

        self.play(self.ready_audio())   # mic tắt + xả buffer → bỏ luôn phần "ơi"
        self.listen_and_handle()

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
    return {"edge": edge_cfg, "wake": wake_cfg, "mic": mic_cfg, "gate": gate_cfg,
            "command_stt": command_stt_cfg, "wake_stt": wake_stt_cfg,
            "template": template_cfg, "engine": str(wake_raw.get("engine", "template"))}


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
    player = Player(edge_cfg.player_cmd)

    try:
        mic = MicStream(cfgs["mic"])
    except Exception as e:
        logger.error("Không mở được mic: %s", e)
        sys.exit(1)

    runner = EdgeRunner(mic, wake_stt, command_stt, client, player, edge_cfg,
                        cfgs["wake"], cfgs["gate"], template_detector=template)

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
