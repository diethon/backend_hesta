"""
HESTA Voice Service — Xác thực giọng người nói (speaker verification), chạy 100% trên thiết bị.

Mỗi người dùng đăng ký 3–6 câu → lưu "dấu vân giọng" (embedding trung bình, đã chuẩn hoá L2)
vào file JSON trên máy. Khi có câu nói mới: tính embedding, so cosine với từng người đã đăng ký,
điểm cao nhất ≥ ngưỡng → chấp nhận người đó, ngược lại từ chối (không chạy lệnh).

Hai kiểu model ONNX:
  - "sherpa":   model 3D-Speaker / WeSpeaker có metadata cho sherpa-onnx (CAM++, ERes2NetV2…)
  - "fbank_onnx": model nhận fbank 80 chiều trên mẫu thang int16 + CMN (VD hynt ResNet34 tiếng Việt)

So sánh trên ViMD (206 người, 66k lượt thử, câu thử 2,5 s; laptop CPU):
  CAM++ EER 1,88% / 35 ms · ERes2NetV2 EER 1,24% / 235 ms · ResNet34-VN EER 1,29% / 90 ms.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

logger = logging.getLogger(__name__)

SR = 16000


@dataclass
class SpeakerVerifyConfig:
    enabled: bool = False
    engine: str = "sherpa"               # sherpa | fbank_onnx
    model: str = "models/speaker/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
    store_path: str = "data/voiceprints.json"
    threshold: float = 0.60              # cosine cho câu lệnh; chỉnh theo bộ test thu bằng mic thật
    # "Hét ta ơi" chỉ ~0,8 s → embedding kém chắc hơn: ngưỡng wake nới hơn, câu lệnh (gộp cả
    # đoạn wake + lệnh) mới dùng ngưỡng chính.
    wake_threshold: float = 0.40
    # Có mẫu "Hét ta ơi" riêng (voice_enroll.py --add TÊN --wake): so câu gọi với mẫu đó, chắc hơn
    # nhiều so với mẫu câu dài (mic Pi 2026-12-11: chủ nhà 0,77–0,89, người lạ ≤0,45).
    wake_print_threshold: float = 0.60
    min_speech_s: float = 0.5            # ngắn hơn → không đủ tin cậy, coi như từ chối
    reject_text: str = "Xin lỗi, tôi không nhận ra giọng của bạn."
    # Bật xác thực nhưng chưa ai đăng ký: True = vẫn cho chạy (cảnh báo log) để không khoá nhà
    allow_when_no_enrollment: bool = True
    num_threads: int = 1
    max_enroll_clips: int = 10
    max_wake_clips: int = 20
    # True: câu gọi đã khớp giọng → câu lệnh cùng lượt không kiểm tra lại (ổn định hơn khi demo)
    trust_verified_wake: bool = False
    # Tự học khi dùng: câu gọi khớp chắc (điểm ≥ wake_print_threshold + learn_margin) và có lệnh theo sau
    # → thêm vào mẫu wake ("learned_wake", tối đa max_learned_wake, câu đăng ký gốc luôn giữ).
    # Đo trên 80 lần gọi thật (bench_enroll_live.py): đăng ký 5 câu, nửa sau 86% → 89%; 3 câu 74% → 89%.
    learn_wake: bool = False
    learn_margin: float = 0.10
    max_learned_wake: int = 30


@dataclass
class VerifyResult:
    accepted: bool
    speaker: str | None
    score: float
    scores: dict[str, float] = field(default_factory=dict)
    reason: str = ""
    ms: float = 0.0
    embedding: np.ndarray | None = None


def _to_float(audio: np.ndarray) -> np.ndarray:
    a = np.asarray(audio)
    if a.dtype == np.int16:
        return a.astype(np.float32) / 32768.0
    return a.astype(np.float32)


def _l2(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32).reshape(-1)
    return v / (float(np.linalg.norm(v)) + 1e-9)


def _sherpa_embedder(cfg: SpeakerVerifyConfig) -> Callable[[np.ndarray], np.ndarray]:
    import sherpa_onnx

    ext = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=cfg.model, num_threads=cfg.num_threads))

    def embed(x: np.ndarray) -> np.ndarray:
        s = ext.create_stream()
        s.accept_waveform(SR, x)
        s.input_finished()
        return np.array(ext.compute(s), dtype=np.float32)

    return embed


def _fbank_onnx_embedder(cfg: SpeakerVerifyConfig) -> Callable[[np.ndarray], np.ndarray]:
    import kaldi_native_fbank as knf
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = cfg.num_threads
    sess = ort.InferenceSession(cfg.model, opts, providers=["CPUExecutionProvider"])
    in_name = sess.get_inputs()[0].name

    def embed(x: np.ndarray) -> np.ndarray:
        fo = knf.FbankOptions()
        fo.frame_opts.dither = 0.0
        fo.frame_opts.samp_freq = SR
        fo.mel_opts.num_bins = 80
        fb = knf.OnlineFbank(fo)
        fb.accept_waveform(SR, (x * 32768.0).tolist())   # model cần thang int16
        fb.input_finished()
        feats = np.stack([fb.get_frame(i) for i in range(fb.num_frames_ready)])
        feats = feats - feats.mean(0, keepdims=True)    # CMN
        return sess.run(None, {in_name: feats[None].astype(np.float32)})[0][0]

    return embed


class SpeakerVerifier:
    """Đăng ký / xác thực giọng. `embedder` cho phép test không cần model thật."""

    def __init__(self, config: SpeakerVerifyConfig,
                 embedder: Callable[[np.ndarray], np.ndarray] | None = None):
        self.config = config
        self._embed_fn = embedder
        self._lock = threading.Lock()
        self._store: dict[str, dict] = {}
        self.load_store()

    # ---- model ----
    def _embedder(self) -> Callable[[np.ndarray], np.ndarray]:
        if self._embed_fn is None:
            eng = (self.config.engine or "sherpa").lower()
            self._embed_fn = _fbank_onnx_embedder(self.config) if eng == "fbank_onnx" else _sherpa_embedder(self.config)
            logger.info("Speaker model loaded: %s (%s)", self.config.model, eng)
        return self._embed_fn

    def embed(self, audio: np.ndarray) -> np.ndarray:
        return _l2(self._embedder()(_to_float(audio)))

    # ---- store ----
    def load_store(self) -> None:
        p = Path(self.config.store_path)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            self._store = {k: v for k, v in data.get("speakers", {}).items() if v.get("embeddings")}

    def _save(self) -> None:
        p = Path(self.config.store_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"model": Path(self.config.model).name, "speakers": self._store},
                                  ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)

    @property
    def speakers(self) -> list[str]:
        return sorted(self._store)

    def has_speakers(self) -> bool:
        return bool(self._store)

    def enroll(self, name: str, clips: list[np.ndarray], wake: bool = False) -> int:
        """Thêm câu đăng ký cho `name` (tạo mới nếu chưa có). Trả về số câu đang lưu.

        wake=True: các câu "Hét ta ơi" → lưu riêng làm mẫu so khi gọi wake word."""
        name = name.strip()
        if not name:
            raise ValueError("Tên người dùng trống")
        good = [c for c in clips if len(c) >= self.config.min_speech_s * SR]
        if not good:
            raise ValueError("Câu đăng ký quá ngắn")
        embs = [self.embed(c).tolist() for c in good]
        with self._lock:
            if wake and name not in self._store:
                raise ValueError(f"Đăng ký câu thường cho «{name}» trước khi thêm mẫu wake")
            entry = self._store.setdefault(name, {"embeddings": [], "created": time.strftime("%Y-%m-%d %H:%M:%S")})
            key, cap = ("wake_embeddings", self.config.max_wake_clips) if wake else ("embeddings", self.config.max_enroll_clips)
            entry[key] = (entry.get(key, []) + embs)[-cap:]
            entry["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save()
            return len(entry[key])

    def remove(self, name: str) -> bool:
        with self._lock:
            if self._store.pop(name, None) is None:
                return False
            self._save()
            return True

    def _profile(self, name: str, key: str = "embeddings") -> np.ndarray:
        vecs = list(self._store[name][key])
        if key == "wake_embeddings":
            vecs += self._store[name].get("learned_wake", [])
        return _l2(np.mean(np.array(vecs, dtype=np.float32), axis=0))

    def learn_wake(self, name: str, embedding: np.ndarray) -> int:
        """Thêm 1 câu gọi đã xác thực chắc chắn vào mẫu wake của `name`. Trả về số câu đã học."""
        with self._lock:
            self.load_store()           # tiến trình khác (web) có thể vừa sửa file
            entry = self._store.get(name)
            if entry is None or not entry.get("wake_embeddings"):
                return 0
            learned = entry.get("learned_wake", []) + [np.asarray(embedding, dtype=np.float32).tolist()]
            entry["learned_wake"] = learned[-max(0, self.config.max_learned_wake):]
            self._save()
            return len(entry["learned_wake"])

    def has_wake_prints(self) -> bool:
        return any(v.get("wake_embeddings") for v in self._store.values())

    def verify_wake(self, audio: np.ndarray) -> VerifyResult:
        """Kiểm tra câu gọi "Hét ta ơi": dùng mẫu wake riêng nếu có, không thì mẫu câu thường + ngưỡng nới."""
        if not self.has_wake_prints():
            return self.verify(audio, threshold=self.config.wake_threshold)
        t0 = time.perf_counter()
        if len(audio) < self.config.min_speech_s * SR:
            return VerifyResult(False, None, 0.0, reason="câu quá ngắn để xác thực",
                                ms=(time.perf_counter() - t0) * 1000)
        e = self.embed(audio)
        scores = {}
        for n, v in self._store.items():
            if v.get("wake_embeddings"):
                scores[n] = float(self._profile(n, "wake_embeddings") @ e)
            else:   # người chưa có mẫu wake: so mẫu câu thường với ngưỡng wake cũ (quy đổi cùng thang)
                scores[n] = float(self._profile(n) @ e) - self.config.wake_threshold + self.config.wake_print_threshold
        best = max(scores, key=scores.get)
        ok = scores[best] >= self.config.wake_print_threshold
        return VerifyResult(ok, best if ok else None, scores[best], scores,
                            reason="" if ok else "giọng không khớp người đã đăng ký",
                            ms=(time.perf_counter() - t0) * 1000, embedding=e)

    # ---- verify ----
    def verify(self, audio: np.ndarray, threshold: float | None = None) -> VerifyResult:
        t0 = time.perf_counter()
        thr = self.config.threshold if threshold is None else threshold
        if not self._store:
            return VerifyResult(False, None, 0.0, reason="chưa có giọng nào được đăng ký")
        if len(audio) < self.config.min_speech_s * SR:
            return VerifyResult(False, None, 0.0, reason="câu quá ngắn để xác thực",
                                ms=(time.perf_counter() - t0) * 1000)
        e = self.embed(audio)
        scores = {n: float(self._profile(n) @ e) for n in self._store}
        best = max(scores, key=scores.get)
        ok = scores[best] >= thr
        return VerifyResult(ok, best if ok else None, scores[best], scores,
                            reason="" if ok else "giọng không khớp người đã đăng ký",
                            ms=(time.perf_counter() - t0) * 1000)
