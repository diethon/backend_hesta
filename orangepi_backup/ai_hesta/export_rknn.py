#!/usr/bin/env python3
"""
HESTA Smart Home - RKNN Model Exporter for Orange Pi 5 Plus (RK3588)
===================================================================
Standalone script to be executed on an x86_64 Linux workstation / container
with `rknn-toolkit2` installed.

Conversion Pipeline:
--------------------
1. yolov8n-pose.pt  --(Ultralytics Export)-->  yolov8n-pose.onnx (Opset 12, Simplified)
2. yolov8n-pose.onnx  --(RKNN-Toolkit2 INT8)-->  yolov8n-pose.rknn (Target: RK3588, Tri-Core NPU)

Usage:
------
# Full pipeline with INT8 quantization (recommended for max FPS):
python export_rknn.py --weights yolov8n-pose.pt --target rk3588 --quantize

# FP16 without quantization (higher precision, no dataset calibration required):
python export_rknn.py --weights yolov8n-pose.pt --target rk3588 --no-quantize
"""

import os
import sys
import glob
import argparse
from typing import Optional

import cv2
import numpy as np

# Crop ONNX at the 9 spatial head Conv outputs (80x80, 40x40, 20x20) before
# DFL/Reshape/Concat_5 (width 8400 > RK3588 13-bit register limit 8191 / 0x1fff).
YOLOV8_POSE_RKNN_HEAD_OUTPUTS = [
    "/model.22/cv2.0/cv2.0.2/Conv_output_0",
    "/model.22/cv3.0/cv3.0.2/Conv_output_0",
    "/model.22/cv4.0/cv4.0.2/Conv_output_0",
    "/model.22/cv2.1/cv2.1.2/Conv_output_0",
    "/model.22/cv3.1/cv3.1.2/Conv_output_0",
    "/model.22/cv4.1/cv4.1.2/Conv_output_0",
    "/model.22/cv2.2/cv2.2.2/Conv_output_0",
    "/model.22/cv3.2/cv3.2.2/Conv_output_0",
    "/model.22/cv4.2/cv4.2.2/Conv_output_0",
]


def export_pt_to_onnx(pt_path: str, onnx_path: str, imgsz: int = 640) -> str:
    """Exports PyTorch .pt model to ONNX with opset 12 and onnxsim simplification."""
    print(f"\n[STEP 1/3] Exporting PyTorch model ({pt_path}) to ONNX (Opset 12)...")
    if not os.path.isfile(pt_path):
        raise FileNotFoundError(f"PyTorch weights not found at: {pt_path}")

    try:
        from ultralytics import YOLO
    except ImportError:
        raise ImportError("Ultralytics is required for ONNX export. Install via: pip install ultralytics onnx onnxsim")

    model = YOLO(pt_path)
    # Export to onnx with explicit opset 12 and graph simplification
    exported_path = model.export(
        format="onnx",
        imgsz=imgsz,
        opset=12,
        simplify=True,
        dynamic=False
    )

    if not os.path.isfile(onnx_path):
        if os.path.isfile(exported_path):
            import shutil
            shutil.move(exported_path, onnx_path)

    print(f"[STEP 1/3 SUCCESS] Exported ONNX model to: {onnx_path}")
    return onnx_path


def prepare_calibration_dataset(dataset_dir: Optional[str], calib_txt_path: str, count: int = 30) -> str:
    """Creates calibration dataset.txt containing sample images for INT8 quantization."""
    print(f"\n[STEP 2/3] Preparing INT8 calibration dataset for Post-Training Quantization (PTQ)...")
    images = []

    # 1. Search in custom dataset directory if provided
    if dataset_dir and os.path.isdir(dataset_dir):
        for ext in ("*.jpg", "*.jpeg", "*.png"):
            images.extend(glob.glob(os.path.join(dataset_dir, "**", ext), recursive=True))

    # 2. Extract representative frames from local evaluation videos if no images exist
    if len(images) < 10:
        print("[INFO] No external calibration images provided. Extracting sample frames from local video datasets...")
        calib_img_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calib_images")
        os.makedirs(calib_img_dir, exist_ok=True)

        video_sources = glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval", "data", "urfd_rgb", "*.mp4"))
        if not video_sources:
            video_sources = glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "**", "*.mp4"), recursive=True)

        extracted = 0
        for v_path in video_sources[:15]:
            cap = cv2.VideoCapture(v_path)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            step = max(total // 3, 1)
            for idx in range(0, total, step):
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ret, frame = cap.read()
                if ret and frame is not None:
                    # Letterbox to 640x640
                    h, w = frame.shape[:2]
                    r = min(640 / h, 640 / w)
                    unpad = (int(round(w * r)), int(round(h * r)))
                    resized = cv2.resize(frame, unpad, interpolation=cv2.INTER_LINEAR)
                    dw, dh = (640 - unpad[0]) // 2, (640 - unpad[1]) // 2
                    padded = cv2.copyMakeBorder(resized, dh, 640 - unpad[1] - dh, dw, 640 - unpad[0] - dw, cv2.BORDER_CONSTANT, value=(114, 114, 114))
                    img_file = os.path.join(calib_img_dir, f"calib_{extracted:03d}.jpg")
                    cv2.imwrite(img_file, padded)
                    images.append(img_file)
                    extracted += 1
                    if extracted >= count:
                        break
            cap.release()
            if extracted >= count:
                break

    # 3. Fallback dummy synthetic calibration images if no videos available
    if len(images) == 0:
        print("[INFO] Generating synthetic calibration frames for RKNN quantizer...")
        calib_img_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calib_images")
        os.makedirs(calib_img_dir, exist_ok=True)
        for i in range(count):
            synthetic = np.random.randint(0, 256, (640, 640, 3), dtype=np.uint8)
            img_file = os.path.join(calib_img_dir, f"synthetic_{i:02d}.jpg")
            cv2.imwrite(img_file, synthetic)
            images.append(img_file)

    # Write calibration file paths to dataset.txt
    with open(calib_txt_path, "w", encoding="utf-8") as f:
        for p in images[:count]:
            f.write(os.path.abspath(p) + "\n")

    print(f"[STEP 2/3 SUCCESS] Created calibration dataset file with {len(images[:count])} samples at: {calib_txt_path}")
    return calib_txt_path


def convert_onnx_to_rknn(
    onnx_path: str,
    rknn_path: str,
    target_platform: str = "rk3588",
    do_quantization: bool = True,
    dataset_txt: Optional[str] = None
) -> str:
    """Converts ONNX model to RKNN targeting Rockchip RK3588 NPU."""
    print(f"\n[STEP 3/3] Converting ONNX to RKNN for target: {target_platform}...")

    try:
        from rknn.api import RKNN
    except ImportError:
        print("\n" + "!"*75)
        print("[CRITICAL NOTICE] 'rknn-toolkit2' is not installed in this environment.")
        print("To complete the RKNN conversion, run this script inside an x86_64 Linux container/machine:")
        print("  1. Clone: git clone https://github.com/airockchip/rknn-toolkit2.git")
        print("  2. Install wheel: pip install rknn_toolkit2-*.whl")
        print("  3. Run: python export_rknn.py --weights yolov8n-pose.pt --target rk3588")
        print("!"*75 + "\n")
        return ""

    rknn = RKNN(verbose=True)

    # 1. Configure RKNN NPU settings
    print(f"[RKNN] Configuring normalizer, target platform ({target_platform}) & optimization...")
    config_kwargs = {
        "mean_values": [[0, 0, 0]],
        "std_values": [[255, 255, 255]],
        "target_platform": target_platform,
        "optimization_level": 3,
    }
    if do_quantization:
        config_kwargs["quantized_dtype"] = "w8a8"
    rknn.config(**config_kwargs)

    # 2. Load ONNX graph cropped at the 9 raw spatial head Conv outputs
    print(f"[RKNN] Loading ONNX graph (9-head crop) from: {onnx_path}")
    ret = rknn.load_onnx(model=onnx_path, outputs=YOLOV8_POSE_RKNN_HEAD_OUTPUTS)
    if ret != 0:
        raise RuntimeError(f"Failed to load ONNX model into RKNN Toolkit (Error code: {ret})")

    # 3. Build model (with INT8 quantization if enabled)
    print(f"[RKNN] Building model (Quantization: {do_quantization})...")
    ret = rknn.build(do_quantization=do_quantization, dataset=dataset_txt if do_quantization else None)
    if ret != 0:
        raise RuntimeError(f"Failed to build RKNN model (Error code: {ret})")

    # 4. Export .rknn file
    print(f"[RKNN] Exporting binary to: {rknn_path}")
    ret = rknn.export_rknn(rknn_path)
    if ret != 0:
        raise RuntimeError(f"Failed to export RKNN model (Error code: {ret})")

    rknn.release()
    print(f"\n" + "="*75)
    print(f" [RKNN EXPORT SUCCESSFUL]")
    print(f" Model binary: {rknn_path}")
    print(f" Target SoC  : {target_platform.upper()} (Orange Pi 5 Plus NPU)")
    print(f" Ready to deploy directly to Orange Pi 5 Plus via PoseDetector wrapper!")
    print(f"="*75 + "\n")
    return rknn_path


def main():
    parser = argparse.ArgumentParser(description="HESTA Fall Detection - PyTorch to RKNN Exporter (RK3588)")
    parser.add_argument("--weights", type=str, default="yolov8n-pose.pt", help="Path to input PyTorch weights (.pt)")
    parser.add_argument("--target", type=str, default="rk3588", help="Target Rockchip SoC (e.g. rk3588, rk3566, rk3568)")
    parser.add_argument("--quantize", dest="quantize", action="store_true", default=True, help="Enable INT8 quantization")
    parser.add_argument("--no-quantize", dest="quantize", action="store_false", help="Disable INT8 quantization (build FP16)")
    parser.add_argument("--dataset-dir", type=str, default=None, help="Directory containing calibration images")
    parser.add_argument("--output", type=str, default="yolov8n-pose.rknn", help="Path to exported RKNN model file")
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    pt_path = args.weights if os.path.isabs(args.weights) else os.path.join(base_dir, args.weights)
    rknn_path = args.output if os.path.isabs(args.output) else os.path.join(base_dir, args.output)
    calib_txt_path = os.path.join(base_dir, "calibration_dataset.txt")

    # Step 1: Export .pt -> .onnx (skip when caller passes a pre-exported .onnx file)
    if pt_path.lower().endswith(".onnx"):
        onnx_path = pt_path
        if not os.path.isfile(onnx_path):
            raise FileNotFoundError(f"ONNX model not found at: {onnx_path}")
        print(f"\n[STEP 1/3] Using existing ONNX model directly: {onnx_path}")
    else:
        onnx_path = os.path.splitext(pt_path)[0] + ".onnx"
        export_pt_to_onnx(pt_path, onnx_path)

    # Step 2: Prepare Calibration Dataset for INT8
    dataset_file = None
    if args.quantize:
        dataset_file = prepare_calibration_dataset(args.dataset_dir, calib_txt_path, count=30)

    # Step 3: Convert .onnx -> .rknn
    convert_onnx_to_rknn(
        onnx_path=onnx_path,
        rknn_path=rknn_path,
        target_platform=args.target,
        do_quantization=args.quantize,
        dataset_txt=dataset_file
    )


if __name__ == "__main__":
    main()
