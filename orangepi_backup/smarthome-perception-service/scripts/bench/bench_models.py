"""Đo baseline tốc độ + % CPU của các model ONNX đang chạy trên CPU (chạy trên Orange Pi 5 Plus hoặc PC).

    python scripts/bench/bench_models.py                          # tất cả model, warmup 10, chạy 100
    python scripts/bench/bench_models.py --models plate_det,plate_ocr --runs 200
    python scripts/bench/bench_models.py --face-size 640x480 --csv bench_pi_cpu.csv

Mỗi model đo 2 mức (cột ``stage``):
- ``infer``: chỉ lời gọi model (session.run / net forward) trên input đã chuẩn bị sẵn
  -> đây là phần sẽ chuyển sang NPU, dùng để so trực tiếp với RKNN.
- ``e2e``: hàm thật của app (tiền xử lý + model + hậu xử lý), giống hệt lúc service chạy.
  Riêng YuNet chỉ có ``e2e`` vì ``cv2.FaceDetectorYN`` gói luôn tiền/hậu xử lý bên trong.

% CPU = thời gian CPU của tiến trình (user+sys, mọi luồng) / thời gian thực trong lúc đo.
``cpu_1core_%`` có thể > 100% khi model dùng nhiều luồng; ``cpu_all_%`` chia cho số core logic
(RK3588: 8 = 4xA76 + 4xA55). Đo trên máy rảnh (tắt service: sudo systemctl stop hesta-perception)
để số liệu không bị nhiễu.

Không phụ thuộc thư viện ngoài requirements-pi.txt (không cần psutil / matplotlib).
"""

from __future__ import annotations

import argparse
import csv
import os
import platform
import sys
import time
from pathlib import Path
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
for _s in (sys.stdout, sys.stderr):  # console Windows (cp1252) không in được tiếng Việt
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import cv2  # noqa: E402
import numpy as np  # noqa: E402

MODELS = PROJECT_ROOT / "models"
YUNET = MODELS / "face_detection_yunet_2023mar.onnx"
SFACE = MODELS / "face_recognition_sface_2021dec.onnx"
PLATE_DET = MODELS / "plate_detector_yolov9t_384.onnx"
PLATE_OCR = MODELS / "plate_ocr_cct_s_v2_global.onnx"
PLATE_OCR_CFG = MODELS / "plate_ocr_cct_s_v2_global.yaml"
TV_DET = MODELS / "tv_detector_rfdetr_nano_384.onnx"

ALL = ("plate_det", "plate_ocr", "yunet", "sface", "tv")


# ====================================================================== đo

def measure(fn: Callable[[], object], warmup: int, runs: int) -> dict[str, float]:
    for _ in range(warmup):
        fn()
    times = np.empty(runs, dtype=np.float64)
    cpu0, wall0 = time.process_time(), time.perf_counter()
    for i in range(runs):
        t = time.perf_counter()
        fn()
        times[i] = time.perf_counter() - t
    cpu, wall = time.process_time() - cpu0, time.perf_counter() - wall0
    ms = times * 1000.0
    cpu_1core = 100.0 * cpu / wall if wall > 0 else 0.0
    return {
        "mean_ms": float(ms.mean()),
        "p50_ms": float(np.percentile(ms, 50)),
        "p95_ms": float(np.percentile(ms, 95)),
        "min_ms": float(ms.min()),
        "max_ms": float(ms.max()),
        "fps": float(1000.0 / ms.mean()) if ms.mean() > 0 else 0.0,
        "cpu_1core_%": cpu_1core,
        "cpu_all_%": cpu_1core / (os.cpu_count() or 1),
    }


# ====================================================================== ảnh đầu vào

def _load(path: Path | None, fallback_hw: tuple[int, int], seed: int = 0) -> np.ndarray:
    if path is not None and Path(path).exists():
        img = cv2.imread(str(path))
        if img is not None:
            return img
    print(f"  [!] không đọc được ảnh {path}, dùng ảnh nhiễu {fallback_hw[1]}x{fallback_hw[0]}")
    return np.random.default_rng(seed).integers(0, 255, (*fallback_hw, 3), dtype=np.uint8)


def _first_image(*candidates: Path) -> Path | None:
    for c in candidates:
        if c.is_file():
            return c
        if c.is_dir():
            for p in sorted(c.iterdir()):
                if p.suffix.lower() in (".jpg", ".jpeg", ".png"):
                    return p
    return None


def _fit(img: np.ndarray, w: int, h: int) -> np.ndarray:
    """Đưa ảnh về đúng kích thước khung hình camera (giữ tỉ lệ, viền đen) để YuNet chạy ở đúng shape thật."""
    ih, iw = img.shape[:2]
    r = min(w / iw, h / ih)
    nw, nh = max(1, int(iw * r)), max(1, int(ih * r))
    out = np.zeros((h, w, 3), np.uint8)
    y0, x0 = (h - nh) // 2, (w - nw) // 2
    out[y0:y0 + nh, x0:x0 + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
    return out


# ====================================================================== từng model

def bench_plate_det(args, rows: list[dict]) -> None:
    from app.perception.plate.models import PlateDetector, letterbox

    frame = _load(args.plate_image or _first_image(PROJECT_ROOT / "images/Bien-so-xe",
                                                   PROJECT_ROOT / "data/live/garage.jpg"), (1080, 1920))
    det = PlateDetector(PLATE_DET, conf=0.4)
    img, _, _ = letterbox(frame, det.size)
    x = np.ascontiguousarray(img[:, :, ::-1].transpose(2, 0, 1))[None].astype(np.float32) / 255.0
    sess, name, out = det._sess, det._input, det._output
    note = f"frame {frame.shape[1]}x{frame.shape[0]} -> 1x3x{det.size}x{det.size} f32"
    rows.append(_row("plate_det", "infer", note, measure(lambda: sess.run([out], {name: x}), args.warmup, args.runs)))
    rows.append(_row("plate_det", "e2e", note, measure(lambda: det.detect(frame), args.warmup, args.runs)))
    print(f"  plate_det: {len(det.detect(frame))} biển trên ảnh mẫu")


def bench_plate_ocr(args, rows: list[dict]) -> None:
    from app.perception.plate.models import PlateDetector, PlateOCR

    frame = _load(args.plate_image or _first_image(PROJECT_ROOT / "images/Bien-so-xe",
                                                   PROJECT_ROOT / "data/live/garage.jpg"), (1080, 1920))
    boxes = PlateDetector(PLATE_DET, conf=0.4).detect(frame)
    if boxes:
        b = boxes[0]
        crop = frame[b.y1:b.y2, b.x1:b.x2]
    else:  # không thấy biển -> dùng 1 vùng giữa ảnh, tốc độ OCR không phụ thuộc nội dung
        h, w = frame.shape[:2]
        crop = frame[h // 2 - 40:h // 2 + 40, w // 2 - 120:w // 2 + 120]
    ocr = PlateOCR(PLATE_OCR, PLATE_OCR_CFG)
    sess, name = ocr._sess, ocr._input
    outs = [ocr._plate] + ([ocr._region] if ocr._region else [])
    for batch in sorted(set(args.ocr_batch)):
        x = np.stack([ocr._prepare(crop)] * batch)
        note = f"batch {batch} x 64x128x3 u8"
        rows.append(_row("plate_ocr", "infer", note, measure(lambda: sess.run(outs, {name: x}), args.warmup, args.runs)))
        crops = [crop] * batch
        rows.append(_row("plate_ocr", "e2e", note, measure(lambda: ocr.read(crops), args.warmup, args.runs)))
    print(f"  plate_ocr: đọc được '{ocr.read([crop])[0].text}'")


def _face_frame(args) -> np.ndarray:
    w, h = args.face_size
    return _fit(_load(args.face_image or PROJECT_ROOT / "tests/data/face.jpg", (h, w)), w, h)


def bench_yunet(args, rows: list[dict]) -> None:
    from app.perception.face.engine import FaceEngine

    frame = _face_frame(args)
    eng = FaceEngine(YUNET, SFACE, score_threshold=0.85)
    note = f"frame {frame.shape[1]}x{frame.shape[0]} (OpenCV DNN, shape động theo khung hình)"
    rows.append(_row("yunet", "e2e", note, measure(lambda: eng.detect(frame), args.warmup, args.runs)))
    print(f"  yunet: {len(eng.detect(frame))} mặt trên ảnh mẫu")


def bench_sface(args, rows: list[dict]) -> None:
    from app.perception.face.engine import FaceEngine

    frame = _face_frame(args)
    eng = FaceEngine(YUNET, SFACE, score_threshold=0.85)
    faces = eng.detect(frame)
    rec = eng._recognizer
    if faces:
        aligned = rec.alignCrop(frame, faces[0].raw)
    else:
        print("  [!] sface: không thấy mặt trên ảnh mẫu, dùng ảnh 112x112 cắt giữa (chỉ đo tốc độ)")
        aligned = cv2.resize(frame, (112, 112))
    rows.append(_row("sface", "infer", "aligned 112x112 BGR -> 1x3x112x112 f32",
                     measure(lambda: rec.feature(aligned), args.warmup, args.runs)))
    if faces:
        face = faces[0]
        rows.append(_row("sface", "e2e", "alignCrop + feature + Laplacian (FaceEngine.observe)",
                         measure(lambda: eng.observe(frame, face), args.warmup, args.runs)))


def bench_tv(args, rows: list[dict]) -> None:
    from app.tv.scene import IMAGENET_MEAN, IMAGENET_STD, TvDetector

    frame = _load(args.tv_image or PROJECT_ROOT / "tests/data/living_room_tv.jpg", (720, 1280))
    det = TvDetector(TV_DET)
    rgb = cv2.cvtColor(cv2.resize(frame, (det.size[1], det.size[0])), cv2.COLOR_BGR2RGB)
    x = np.ascontiguousarray(((rgb.astype(np.float32) / 255.0 - IMAGENET_MEAN) / IMAGENET_STD)
                             .transpose(2, 0, 1)[None], dtype=np.float32)
    sess, name = det._sess, det._input
    note = f"1x3x{det.size[0]}x{det.size[1]} f32, intra_op_threads=2 (giữ CPU)"
    rows.append(_row("tv_rfdetr", "infer", note, measure(lambda: sess.run(None, {name: x}), args.warmup, args.runs)))
    rows.append(_row("tv_rfdetr", "e2e", note, measure(lambda: det.detect(frame), args.warmup, args.runs)))


BENCH = {"plate_det": bench_plate_det, "plate_ocr": bench_plate_ocr, "yunet": bench_yunet,
         "sface": bench_sface, "tv": bench_tv}


# ====================================================================== in / lưu

def _row(model: str, stage: str, note: str, stats: dict[str, float]) -> dict:
    row = {"model": model, "backend": "cpu", "stage": stage, **stats, "input": note}
    print(f"  {model:<10} {stage:<5} mean {stats['mean_ms']:8.2f} ms  p95 {stats['p95_ms']:8.2f} ms  "
          f"{stats['fps']:7.1f} fps  CPU {stats['cpu_1core_%']:6.1f}% (1 core) / {stats['cpu_all_%']:5.1f}% (máy)")
    return row


def _size(text: str) -> tuple[int, int]:
    w, h = text.lower().split("x")
    return int(w), int(h)


def system_info() -> str:
    import onnxruntime as ort

    parts = [platform.node(), platform.machine(), platform.platform(terse=True), f"py {platform.python_version()}",
             f"cpu {os.cpu_count()}", f"onnxruntime {ort.__version__}", f"opencv {cv2.__version__}",
             f"cv2 threads {cv2.getNumThreads()}"]
    try:  # chỉ có trên Rockchip, cần root
        parts.append("rknpu " + Path("/sys/kernel/debug/rknpu/version").read_text().strip())
    except Exception:
        pass
    return " | ".join(parts)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--models", default=",".join(ALL), help=f"danh sách, mặc định: {','.join(ALL)}")
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--runs", type=int, default=100)
    ap.add_argument("--face-size", type=_size, default=(848, 480),
                    help="kích thước khung hình đưa vào YuNet, WxH (D455 = 848x480, webcam = 640x480)")
    ap.add_argument("--ocr-batch", type=lambda s: [int(v) for v in s.split(",")], default=[1, 3],
                    help="số crop biển số mỗi lần đọc (garage đọc tối đa 3 biển / khung)")
    ap.add_argument("--plate-image", type=Path)
    ap.add_argument("--face-image", type=Path)
    ap.add_argument("--tv-image", type=Path)
    ap.add_argument("--csv", type=Path, help="lưu kết quả ra file CSV")
    args = ap.parse_args()

    names = [m.strip() for m in args.models.split(",") if m.strip()]
    unknown = [m for m in names if m not in BENCH]
    if unknown:
        ap.error(f"model không hợp lệ: {unknown}; chọn trong {ALL}")

    info = system_info()
    print(info)
    print(f"warmup {args.warmup}, runs {args.runs}\n")
    rows: list[dict] = []
    for name in names:
        print(f"[{name}]")
        try:
            BENCH[name](args, rows)
        except FileNotFoundError as e:
            print(f"  [bỏ qua] {e}")
        print()

    if args.csv and rows:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) + ["system"])
            w.writeheader()
            for r in rows:
                w.writerow({**{k: (f"{v:.3f}" if isinstance(v, float) else v) for k, v in r.items()}, "system": info})
        print(f"Đã lưu {args.csv}")


if __name__ == "__main__":
    main()
