"""
HESTA Voice Service — STT Module (Mục 2.1 bước 2)
Wrapper cho faster-Whisper với vad_filter=True, language="vi".

Tích hợp Silero-VAD sẵn trong faster-whisper (qua onnxruntime),
KHÔNG cần cài torch hay model VAD riêng.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)


@dataclass
class STTConfig:
    """Cấu hình STT, map từ voice_config.yaml mục 'stt' hoặc 'edge.command_stt'."""
    engine: str = "faster_whisper" # "faster_whisper" | "sherpa_zipformer"
    model_size: str = "base"       # tiny/base/small (cho faster_whisper)
    model_dir: str | None = None   # thư mục model ONNX (cho sherpa_zipformer)
    language: str = "vi"           # ép cứng tiếng Việt
    compute_type: str = "int8"     # quantization cho ARM
    vad_filter: bool = True        # dùng Silero-VAD tích hợp (faster_whisper)
    initial_prompt: str | None = None
    temperature: float | None = None
    condition_on_previous_text: bool | None = None
    repetition_penalty: float | None = None
    no_repeat_ngram_size: int | None = None
    hotwords: str | None = None
    # Tuỳ chọn hiệu năng cho edge (None = giữ mặc định của engine)
    cpu_threads: int | None = None     # số luồng CTranslate2 / ONNX Runtime
    beam_size: int | None = None       # 1 = greedy, nhanh nhất (faster_whisper)
    without_timestamps: bool | None = None
    max_new_tokens: int | None = None  # chặn decoder sinh chuỗi dài (ảo giác lặp từ)
    download_root: str | None = None
    # Tuỳ chọn cho sherpa_zipformer (Transducer tiếng Việt INT8)
    decoding_method: str = "modified_beam_search"  # "greedy_search" | "modified_beam_search"
    max_active_paths: int = 4
    hotwords_score: float = 2.0
    pad_head_ms: int = 250             # đệm đầu giúp RNNT không nuốt âm tiết đầu (đã kiểm chứng 50/51 trên regression)
    pad_tail_ms: int = 500             # đệm cuối để RNNT flush hết khung âm tiết cuối
    normalize_peak: float = 0.8        # khuếch đại nhẹ giọng nói nhỏ (0 = tắt)


@dataclass
class STTResult:
    """Kết quả transcribe."""
    text: str                        # transcript đã nối
    language: str = "vi"
    confidence: float = 0.0          # avg log prob (càng gần 0 càng tốt)
    duration_ms: float = 0.0         # thời gian transcribe
    segments: list[dict] = field(default_factory=list)  # chi tiết từng segment


class SpeechToText:
    """
    Wrapper faster-Whisper: load model 1 lần, transcribe nhiều lần.

    Sử dụng:
        stt = SpeechToText(config)
        stt.load_model()
        result = stt.transcribe(audio_array)
    """

    def __init__(self, config: STTConfig | None = None):
        self.config = config or STTConfig()
        self._model: WhisperModel | None = None
        self._sherpa = None
        self._hotwords_tmp: Path | None = None
        self._drop_hotwords = False   # bật khi prompt + hotwords vượt 448 token của Whisper

    @staticmethod
    def _find_onnx(model_dir: Path, prefix: str) -> Path:
        """Tìm file ONNX trong thư mục model, ưu tiên bản int8."""
        int8_matches = sorted(model_dir.glob(f"{prefix}*.int8.onnx"))
        if int8_matches:
            return int8_matches[0]
        matches = sorted(model_dir.glob(f"{prefix}*.onnx"))
        if matches:
            return matches[0]
        raise FileNotFoundError(f"Không tìm thấy {prefix}*.onnx trong {model_dir}")

    @staticmethod
    def _build_bpe_hotwords_file(tokens_path: Path, hotwords_csv: str) -> Path | None:
        """Tạo file hotwords BPE hợp lệ theo tokens.txt (bỏ từ không có trong vocab để tránh lỗi)."""
        if not hotwords_csv or not hotwords_csv.strip():
            return None
        import hashlib
        import tempfile

        vocab = {
            line.split()[0]
            for line in tokens_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
        valid_lines: list[str] = []
        seen: set[str] = set()
        for raw_phrase in re.split(r"[,;\n]+", hotwords_csv):
            words = [w.strip().upper() for w in raw_phrase.strip().split() if w.strip()]
            if not words:
                continue
            bpe_tokens = [f"▁{w}" for w in words]
            if all(tok in vocab for tok in bpe_tokens):
                line = " ".join(bpe_tokens)
                if line not in seen:
                    seen.add(line)
                    valid_lines.append(line)
        if not valid_lines:
            return None
        digest = hashlib.sha1("\n".join(valid_lines).encode("utf-8")).hexdigest()[:12]
        out_path = Path(tempfile.gettempdir()) / f"hesta_sherpa_hw_{digest}.txt"
        out_path.write_text("\n".join(valid_lines) + "\n", encoding="utf-8")
        return out_path

    def _load_sherpa_zipformer(self) -> None:
        import sherpa_onnx

        raw_dir = self.config.model_dir or "models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20"
        model_dir = Path(raw_dir)
        if not model_dir.is_absolute():
            model_dir = Path(__file__).resolve().parent.parent / model_dir
        if not model_dir.is_dir():
            raise FileNotFoundError(f"Không tìm thấy thư mục model Sherpa Zipformer: {model_dir}")

        tokens_path = model_dir / "tokens.txt"
        if not tokens_path.is_file():
            raise FileNotFoundError(f"Thiếu tokens.txt trong {model_dir}")

        encoder = self._find_onnx(model_dir, "encoder")
        decoder = self._find_onnx(model_dir, "decoder")
        joiner = self._find_onnx(model_dir, "joiner")

        hw_path = self._build_bpe_hotwords_file(tokens_path, self.config.hotwords or "")
        self._hotwords_tmp = hw_path
        decoding = self.config.decoding_method or "greedy_search"
        if hw_path is not None and decoding == "greedy_search":
            decoding = "modified_beam_search"

        kwargs: dict = {
            "tokens": str(tokens_path),
            "encoder": str(encoder),
            "decoder": str(decoder),
            "joiner": str(joiner),
            "num_threads": self.config.cpu_threads or 2,
            "sample_rate": 16000,
            "feature_dim": 80,
            "decoding_method": decoding,
            "provider": "cpu",
        }
        if decoding == "modified_beam_search":
            kwargs["max_active_paths"] = self.config.max_active_paths
            if hw_path is not None:
                kwargs["hotwords_file"] = str(hw_path)
                kwargs["hotwords_score"] = self.config.hotwords_score

        logger.info(
            "Loading Sherpa-ONNX Zipformer VI from '%s' (threads=%d, decoding=%s, hotwords=%s)...",
            model_dir.name,
            kwargs["num_threads"],
            decoding,
            "yes" if hw_path else "no",
        )
        t0 = time.perf_counter()
        self._sherpa = sherpa_onnx.OfflineRecognizer.from_transducer(**kwargs)
        load_ms = (time.perf_counter() - t0) * 1000
        logger.info("Sherpa-ONNX Zipformer loaded in %.0fms", load_ms)

    def load_model(self) -> None:
        """Load model STT theo engine đã cấu hình (faster_whisper hoặc sherpa_zipformer)."""
        if (self.config.engine or "faster_whisper").lower() == "sherpa_zipformer":
            self._load_sherpa_zipformer()
            return

        from faster_whisper import WhisperModel

        logger.info(
            "Loading faster-Whisper model '%s' (compute_type=%s)...",
            self.config.model_size,
            self.config.compute_type,
        )
        t0 = time.perf_counter()
        model_kwargs = {}
        if self.config.cpu_threads is not None:
            model_kwargs["cpu_threads"] = self.config.cpu_threads
        if self.config.download_root is not None:
            model_kwargs["download_root"] = self.config.download_root
        self._model = WhisperModel(
            self.config.model_size,
            device="cpu",
            compute_type=self.config.compute_type,
            **model_kwargs,
        )
        load_ms = (time.perf_counter() - t0) * 1000
        logger.info("Model loaded in %.0fms", load_ms)

    @property
    def is_loaded(self) -> bool:
        return self._model is not None or self._sherpa is not None

    def _run(self, audio_input, kwargs: dict) -> list:
        """Chạy transcribe và tiêu thụ hết generator (lỗi decoder nổ ra ở đây)."""
        segments_iter, _info = self._model.transcribe(audio_input, **kwargs)
        return list(segments_iter)

    def unload_model(self) -> None:
        """Giải phóng model khỏi RAM (dùng cho chế độ nạp lười trên edge)."""
        self._model = None
        self._sherpa = None

    def _transcribe_sherpa(self, audio: np.ndarray | str | Path) -> STTResult:
        import wave

        sr = 16000
        if isinstance(audio, (str, Path)):
            with wave.open(str(audio), "rb") as w:
                sr = w.getframerate()
                samples = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        elif isinstance(audio, np.ndarray):
            if audio.dtype == np.int16:
                samples = audio.astype(np.float32) / 32768.0
            else:
                samples = np.asarray(audio, dtype=np.float32)
        else:
            raise TypeError(f"Loại audio không hỗ trợ: {type(audio)}")

        t0 = time.perf_counter()
        if samples.size == 0:
            return STTResult(text="", language=self.config.language, confidence=0.0, duration_ms=0.0)

        peak = float(np.max(np.abs(samples)))
        if peak < 1e-4:
            return STTResult(text="", language=self.config.language, confidence=0.0, duration_ms=0.0)

        # Khuếch đại nhẹ giọng nói nhỏ (chỉ khi vượt sàn nhiễu 0.012 để không phóng đại tiếng ồn im lặng)
        if self.config.normalize_peak and 0.012 <= peak < self.config.normalize_peak:
            samples = np.clip(samples * (self.config.normalize_peak / peak), -1.0, 1.0)

        # Đệm im lặng đầu/cuối để RNNT không nuốt âm tiết biên
        head_n = int(sr * max(0, self.config.pad_head_ms) / 1000)
        tail_n = int(sr * max(0, self.config.pad_tail_ms) / 1000)
        if head_n or tail_n:
            samples = np.concatenate([
                np.zeros(head_n, dtype=np.float32),
                samples,
                np.zeros(tail_n, dtype=np.float32),
            ])

        stream = self._sherpa.create_stream()
        stream.accept_waveform(sr, samples)
        self._sherpa.decode_stream(stream)
        raw_text = (stream.result.text or "").strip()
        duration_ms = (time.perf_counter() - t0) * 1000

        # Zipformer tiếng Việt trả CHỮ HOA → đưa về chữ thường tự nhiên cho NLU
        full_text = raw_text.lower()
        result = STTResult(
            text=full_text,
            language=self.config.language,
            confidence=0.0,
            duration_ms=round(duration_ms, 1),
            segments=[{"start": 0.0, "end": round(samples.size / sr, 2), "text": full_text}] if full_text else [],
        )
        logger.info("Transcribed (sherpa) in %.0fms: '%s'", result.duration_ms, result.text[:80])
        return result

    def transcribe(self, audio: np.ndarray | str | Path) -> STTResult:
        """Transcribe audio thành text tiếng Việt.

        Args:
            audio: numpy array (float32/int16, 16kHz mono) hoặc path tới file WAV.

        Returns:
            STTResult với text, confidence, duration_ms, segments.

        Raises:
            RuntimeError: nếu model chưa được load.
        """
        if self._sherpa is not None:
            return self._transcribe_sherpa(audio)
        if self._model is None:
            raise RuntimeError("Model chưa được load. Gọi load_model() trước.")

        # Chuyển đổi audio nếu cần
        if isinstance(audio, (str, Path)):
            audio_input = str(audio)
        elif isinstance(audio, np.ndarray):
            # faster-whisper cần float32 [-1, 1]
            if audio.dtype == np.int16:
                audio_input = audio.astype(np.float32) / 32768.0
            elif audio.dtype == np.float32:
                audio_input = audio
            else:
                audio_input = audio.astype(np.float32)
        else:
            raise TypeError(f"Loại audio không hỗ trợ: {type(audio)}")

        t0 = time.perf_counter()
        kwargs = {
            "language": self.config.language,
            "vad_filter": self.config.vad_filter,
        }
        if self.config.initial_prompt is not None:
            kwargs["initial_prompt"] = self.config.initial_prompt
        if self.config.temperature is not None:
            kwargs["temperature"] = self.config.temperature
        if self.config.condition_on_previous_text is not None:
            kwargs["condition_on_previous_text"] = self.config.condition_on_previous_text
        if self.config.repetition_penalty is not None:
            kwargs["repetition_penalty"] = self.config.repetition_penalty
        if self.config.no_repeat_ngram_size is not None:
            kwargs["no_repeat_ngram_size"] = self.config.no_repeat_ngram_size
        if self.config.hotwords is not None and not self._drop_hotwords:
            kwargs["hotwords"] = self.config.hotwords
        if self.config.beam_size is not None:
            kwargs["beam_size"] = self.config.beam_size
        if self.config.without_timestamps is not None:
            kwargs["without_timestamps"] = self.config.without_timestamps
        if self.config.max_new_tokens is not None:
            kwargs["max_new_tokens"] = self.config.max_new_tokens

        try:
            raw_segments = self._run(audio_input, kwargs)
        except (RuntimeError, ValueError) as e:
            # initial_prompt + hotwords dài vượt giới hạn 448 vị trí của decoder Whisper
            # → faster-whisper ném lỗi. Bỏ hotwords (giữ initial_prompt) và thử lại.
            msg = str(e)
            if "hotwords" not in kwargs or ("position" not in msg and "prompt" not in msg):
                raise
            logger.warning("Prompt + hotwords quá dài cho Whisper (%s) — bỏ hotwords từ giờ", msg[:60])
            self._drop_hotwords = True
            kwargs.pop("hotwords", None)
            raw_segments = self._run(audio_input, kwargs)

        # Collect segments
        segments = []
        texts = []
        total_log_prob = 0.0
        segment_count = 0

        for seg in raw_segments:
            segments.append({
                "start": seg.start,
                "end": seg.end,
                "text": seg.text.strip(),
                "avg_logprob": seg.avg_logprob,
                "no_speech_prob": seg.no_speech_prob,
            })
            if seg.text.strip():
                texts.append(seg.text.strip())
                total_log_prob += seg.avg_logprob
                segment_count += 1

        duration_ms = (time.perf_counter() - t0) * 1000
        avg_confidence = total_log_prob / segment_count if segment_count > 0 else 0.0

        full_text = " ".join(texts).strip()
        # Loại bỏ lặp từ bất thường (VD: '90, 90, 90, 90') do ảo giác decoder
        full_text = re.sub(r'(\b\w+\b)(?:\s*,\s*\1)+', r'\1', full_text)
        full_text = re.sub(r',\s*,+', ',', full_text).strip(' ,')

        result = STTResult(
            text=full_text,
            language=self.config.language,
            confidence=avg_confidence,
            duration_ms=round(duration_ms, 1),
            segments=segments,
        )

        logger.info(
            "Transcribed in %.0fms: '%s' (confidence=%.3f)",
            result.duration_ms,
            result.text[:80],
            result.confidence,
        )

        return result
