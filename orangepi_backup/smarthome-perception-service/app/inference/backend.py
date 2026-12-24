"""Chọn nơi chạy model: CPU (onnxruntime, như trước giờ) hoặc NPU RK3588 (rknnlite, file .rknn).

Cấu hình (config/config.yaml, mục ``inference``; thiếu mục này = mặc định bên dưới):

    inference:
      backend: auto            # auto | cpu | npu  (biến môi trường INFERENCE_BACKEND ghi đè)
      rknn_dir: models/rknn
      models:                  # từng model: file .rknn, core NPU, và backend riêng nếu muốn
        plate_det: {rknn: plate_det.rknn, core: 0}
        plate_ocr: {rknn: plate_ocr_fp16.rknn, core: 1, backend: cpu}
        yunet:     {rknn: yunet.rknn, core: 2}
        yunet_ir:  {rknn: yunet_ir.rknn, core: 1}     # ảnh IR chống giả mạo, input 256x448
        sface:     {rknn: sface_fp16.rknn, core: 2}

- ``auto``: import được ``rknnlite`` VÀ có file .rknn -> NPU; ngược lại CPU (ghi log lý do). Đây là mặc định,
  nên trên Windows / PC (không cài rknn-toolkit-lite2) mọi thứ chạy CPU như cũ.
- ``npu``: bắt buộc NPU; nếu không được thì ghi log ERROR rồi vẫn quay về CPU (không làm sập camera cửa).
- ``cpu``: luôn onnxruntime / OpenCV.
- ``core``: 0 | 1 | 2 | auto | 0_1 | 0_1_2 (RKNNLite.NPU_CORE_*). Cho mỗi model 1 core riêng để chạy song song.
- Biến môi trường INFERENCE_BACKEND_<MODEL> (vd INFERENCE_BACKEND_PLATE_OCR=cpu) ghi đè backend của 1 model.

``rknnlite`` chỉ được import khi thật sự dùng NPU (không có trong requirements.txt, chỉ requirements-pi.txt).
"""

from __future__ import annotations

import logging
import os
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

import numpy as np

log = logging.getLogger("perception.inference")

PROJECT_ROOT = Path(__file__).resolve().parents[2]

CPU, NPU, AUTO = "cpu", "npu", "auto"
# Mặc định khi config.yaml không có mục `inference` (kết quả GĐ4 đo trên board, 2026-12-08, 300 mẫu/model):
# - plate_det INT8: 97.7% ảnh cùng số hộp với CPU, IoU 0.968; detect 59 -> 15 ms, CPU 99% -> 18%.
# - yunet INT8: 99% ảnh cùng số mặt, IoU 0.969, lệch điểm mốc 0.86 px; 24 -> 12.5 ms.
# - sface FP16: cosine với CPU >= 0.99998 (INT8: TB 0.995, min 0.982, lệch điểm cặp ~0.01) -> FP16 để
#   quyết định mở cửa (unlock_threshold) không đổi; 16 -> 6 ms.
# - plate_ocr: transformer. INT8 tụt (đúng cả biển 33.7% vs 40.3%); FP16 bằng CPU về độ chính xác nhưng
#   "đọc sai mà vẫn được chấp nhận" 12.0% vs 9.7%, chỉ nhanh 1.2x -> giữ CPU. Bật thử: INFERENCE_BACKEND_PLATE_OCR=npu
DEFAULT_MODELS: dict[str, dict[str, Any]] = {
    "plate_det": {"rknn": "plate_det.rknn", "core": 0},
    "plate_ocr": {"rknn": "plate_ocr_fp16.rknn", "core": 1, "backend": CPU},
    "yunet": {"rknn": "yunet.rknn", "core": 2},
    "yunet_ir": {"rknn": "yunet_ir.rknn", "core": 1},  # ảnh IR chống giả mạo, 256x448 (core 1 rảnh vì OCR ở CPU)
    "sface": {"rknn": "sface_fp16.rknn", "core": 2},
}


# ====================================================================== giao diện chung

class InferenceBackend(ABC):
    """1 model đã nạp. ``run`` nhận list input numpy, trả list output numpy theo thứ tự của model."""

    kind: str = ""

    @abstractmethod
    def run(self, inputs: Sequence[np.ndarray]) -> list[np.ndarray]:
        ...

    def close(self) -> None:  # noqa: B027 - mặc định không cần giải phóng gì
        pass


class OnnxBackend(InferenceBackend):
    """onnxruntime CPU, cùng tuỳ chọn như code cũ (``_session`` trong plate/models.py)."""

    kind = CPU

    def __init__(self, model_path: Path, intra_op_threads: int | None = None):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        if intra_op_threads:
            opts.intra_op_num_threads = intra_op_threads
        self.session = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.input_names = [i.name for i in self.session.get_inputs()]
        self.output_names = [o.name for o in self.session.get_outputs()]

    def run(self, inputs: Sequence[np.ndarray], output_names: Sequence[str] | None = None) -> list[np.ndarray]:
        return self.session.run(list(output_names) if output_names else None, dict(zip(self.input_names, inputs)))


class RknnBackend(InferenceBackend):
    """File .rknn trên NPU RK3588 qua ``rknnlite.api.RKNNLite``. Input: uint8 NHWC (1, H, W, C)."""

    kind = NPU

    def __init__(self, rknn_path: Path, core: str | int = "auto"):
        from rknnlite.api import RKNNLite  # chỉ có trên board

        self.path = Path(rknn_path)
        self.core = str(core)
        self._lock = threading.Lock()  # 1 instance RKNNLite không gọi song song được
        self._rt = RKNNLite(verbose=False)
        if self._rt.load_rknn(str(self.path)) != 0:
            raise RuntimeError(f"load_rknn lỗi: {self.path}")
        if self._rt.init_runtime(core_mask=core_mask(self.core, RKNNLite)) != 0:
            self._rt.release()
            raise RuntimeError(f"init_runtime lỗi: {self.path} (core {self.core}); "
                               "librknnrt.so trên board phải cùng phiên bản rknn-toolkit2 đã convert")

    def run(self, inputs: Sequence[np.ndarray]) -> list[np.ndarray]:
        with self._lock:
            outs = self._rt.inference(inputs=[np.ascontiguousarray(x) for x in inputs], data_format="nhwc")
        if outs is None:
            raise RuntimeError(f"NPU inference lỗi: {self.path.name}")
        return outs

    def close(self) -> None:
        try:
            self._rt.release()
        except Exception:
            pass


def core_mask(core: str, rknnlite_cls: Any) -> int:
    names = {"auto": "NPU_CORE_AUTO", "0": "NPU_CORE_0", "1": "NPU_CORE_1", "2": "NPU_CORE_2",
             "0_1": "NPU_CORE_0_1", "0_1_2": "NPU_CORE_0_1_2", "all": "NPU_CORE_0_1_2"}
    key = str(core).strip().lower().replace("npu_core_", "")
    if key not in names:
        raise ValueError(f"core NPU không hợp lệ: {core!r} (chọn: {', '.join(names)})")
    return getattr(rknnlite_cls, names[key])


# ====================================================================== cấu hình + chọn backend

@dataclass(frozen=True)
class ModelChoice:
    model: str
    backend: str  # CPU | NPU (đã quyết định)
    rknn_path: Path | None
    core: str
    reason: str


@lru_cache(maxsize=1)
def inference_config() -> dict[str, Any]:
    """Mục ``inference`` của config.yaml (cùng file với app.config.load_settings: biến CONFIG_FILE)."""
    import yaml

    path = PROJECT_ROOT / os.getenv("CONFIG_FILE", "config/config.yaml")
    try:
        with open(path, encoding="utf-8") as f:
            return dict((yaml.safe_load(f) or {}).get("inference") or {})
    except (OSError, yaml.YAMLError):
        return {}


@lru_cache(maxsize=1)
def rknnlite_available() -> tuple[bool, str]:
    try:
        from rknnlite.api import RKNNLite  # noqa: F401
    except Exception as e:  # ImportError, hoặc thiếu librknnrt.so
        return False, f"không import được rknnlite ({type(e).__name__}: {e})"
    return True, ""


def choose(model: str, cfg: dict[str, Any] | None = None, override: str | None = None) -> ModelChoice:
    """``override`` (tham số ``backend=`` của lớp model, dùng cho script so sánh) > INFERENCE_BACKEND_<MODEL>
    > inference.models.<model>.backend > INFERENCE_BACKEND > inference.backend > auto."""
    cfg = inference_config() if cfg is None else cfg
    mcfg = {**DEFAULT_MODELS.get(model, {}), **dict((cfg.get("models") or {}).get(model) or {})}
    wanted = (override or os.getenv(f"INFERENCE_BACKEND_{model.upper()}") or mcfg.get("backend")
              or os.getenv("INFERENCE_BACKEND") or cfg.get("backend") or AUTO)
    wanted = str(wanted).strip().lower()
    rknn_dir = PROJECT_ROOT / str(cfg.get("rknn_dir", "models/rknn"))
    rknn_path = rknn_dir / str(mcfg.get("rknn", f"{model}.rknn"))
    core = str(mcfg.get("core", "auto"))
    if wanted == CPU:
        return ModelChoice(model, CPU, None, core, "cấu hình backend=cpu")
    if wanted not in (AUTO, NPU):
        log.error("inference.backend=%r không hợp lệ (auto | cpu | npu) -> dùng CPU cho %s", wanted, model)
        return ModelChoice(model, CPU, None, core, f"backend {wanted!r} không hợp lệ")
    ok, why = rknnlite_available()
    if ok and not rknn_path.exists():
        ok, why = False, f"thiếu file {rknn_path}"
    if ok:
        return ModelChoice(model, NPU, rknn_path, core, f"backend={wanted}")
    return ModelChoice(model, CPU, None, core, why if wanted == AUTO else f"backend=npu nhưng {why}")


class NpuModel:
    """Phần NPU của 1 model (có thể không có). ``run`` trả None khi không dùng NPU -> lớp model chạy đường CPU
    cũ. Nếu NPU lỗi lúc đang chạy: ghi log ERROR, giải phóng NPU và từ đó chạy CPU (không làm sập camera)."""

    def __init__(self, model: str, backend: InferenceBackend | None):
        self.model = model
        self.backend = backend

    @property
    def active(self) -> bool:
        return self.backend is not None

    def run(self, inputs: Sequence[np.ndarray]) -> list[np.ndarray] | None:
        if self.backend is None:
            return None
        try:
            return self.backend.run(inputs)
        except Exception as e:
            log.error("%s: NPU lỗi lúc chạy (%s) -> chuyển sang CPU", self.model, e)
            self.close()
            return None

    def close(self) -> None:
        if self.backend is not None:
            self.backend.close()
            self.backend = None


def open_npu(model: str, override: str | None = None, cfg: dict[str, Any] | None = None) -> NpuModel:
    """Nạp NPU cho ``model`` nếu cấu hình cho phép; nếu không (hoặc nạp lỗi) trả NpuModel rỗng và ghi log rõ
    lý do (ERROR khi đã đặt backend=npu, INFO/WARNING khi auto)."""
    choice = choose(model, cfg, override)
    forced = choice.reason.startswith("backend=npu")
    if choice.backend == NPU:
        try:
            backend = RknnBackend(choice.rknn_path, choice.core)
        except Exception as e:
            (log.error if forced else log.warning)("%s: CPU (onnxruntime / OpenCV) - nạp NPU lỗi: %s", model, e)
            return NpuModel(model, None)
        log.info("%s: NPU (%s, core %s)", model, choice.rknn_path.name, choice.core)
        return NpuModel(model, backend)
    (log.error if forced else log.info)("%s: CPU (onnxruntime / OpenCV) - %s", model, choice.reason)
    return NpuModel(model, None)
