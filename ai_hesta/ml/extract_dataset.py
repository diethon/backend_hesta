#!/usr/bin/env python3
"""
HESTA Fall Detection - Incremental Pose Sequence Extractor
==========================================================
Reads `eval/data/labels_train_extended.csv` (and optional `--extra-csv`),
runs `yolov8n-pose.pt` (conf=0.25) sampled at ~15 FPS, and caches per-video
pose arrays to `ml/cache/videos/<safe_video_id>.npz`.

Safety guarantees:
- Strictly refuses any row tagged `TEST_PUBLIC_LOCKED` or `TEST_LOCKED` or
  referencing `gmdcsa24_other_subjects`.
- Incremental: skips videos whose `.npz` cache already exists (unless `--force`).
- Causal baseline height: computes running median standing `h_baseline[t]`
  using only frames <= t (zero future leakage).
"""

import os
import sys
import csv
import math
import time
import argparse
from collections import deque
from typing import Dict, List, Optional

import cv2
import numpy as np

ML_DIR = os.path.abspath(os.path.dirname(__file__))
AI_HESTA_DIR = os.path.abspath(os.path.join(ML_DIR, ".."))
EVAL_DIR = os.path.abspath(os.path.join(AI_HESTA_DIR, "eval"))
REPO_ROOT = os.path.abspath(os.path.join(AI_HESTA_DIR, "..", ".."))

for p in (AI_HESTA_DIR, ML_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import config
from pose_detector import PoseDetector
from feature_extractor import TARGET_FPS, extract_pose_observation

DEFAULT_LABELS_CSV = os.path.join(EVAL_DIR, "data", "labels_train_extended.csv")
CACHE_VIDEOS_DIR = os.path.join(ML_DIR, "cache", "videos")
FORBIDDEN_ROLES = {"TEST_PUBLIC_LOCKED", "TEST_LOCKED"}


def safe_cache_name(video_id: str) -> str:
    cleaned = "".join(c if (c.isalnum() or c in ("-", "_", ".")) else "_" for c in video_id)
    return cleaned + ".npz"


def resolve_video_path(raw_path: str) -> str:
    if os.path.isabs(raw_path) and os.path.exists(raw_path):
        return raw_path
    for base in (REPO_ROOT, EVAL_DIR, AI_HESTA_DIR):
        cand = os.path.abspath(os.path.join(base, raw_path))
        if os.path.exists(cand):
            return cand
    return os.path.abspath(raw_path)


def extract_video_to_npz(pose_model: PoseDetector, video_path: str, out_npz: str) -> Dict[str, float]:
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        cap.release()
        raise RuntimeError(f"Could not open video: {video_path}")

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    if fps <= 0.0 or math.isnan(fps):
        fps = 30.0
    stride = max(1, int(round(fps / TARGET_FPS)))

    times: List[float] = []
    kpts_xy: List[np.ndarray] = []
    kpts_conf: List[np.ndarray] = []
    com_xy: List[np.ndarray] = []
    spine_angles: List[float] = []
    box_hs: List[float] = []
    box_ars: List[float] = []
    valid_mask: List[bool] = []
    h_baselines: List[float] = []

    standing_heights = deque(maxlen=30)
    frame_idx = 0

    while True:
        ret, frame = cap.read()
        if not ret or frame is None:
            break

        if frame_idx % stride == 0:
            t_sec = float(frame_idx) / fps
            res = pose_model(frame, verbose=False, conf=config.CONFIDENCE_THRESHOLD)
            n_det = len(res[0].keypoints) if (res and len(res[0].keypoints) > 0) else 0

            chosen_idx = -1
            if n_det > 0:
                boxes = res[0].boxes.raw_boxes
                best_score = -1.0
                for b_i in range(n_det):
                    bx1, by1, bx2, by2, bconf = boxes[b_i]
                    area = max(1.0, float((bx2 - bx1) * (by2 - by1)))
                    sc = area * float(bconf)
                    if sc > best_score:
                        best_score = sc
                        chosen_idx = b_i

            if chosen_idx >= 0:
                box_xyxy = res[0].boxes.raw_boxes[chosen_idx, :4]
                kpts_17x3 = res[0].keypoints.raw_kpts[chosen_idx]
                obs = extract_pose_observation(kpts_17x3, box_xyxy)
            else:
                obs = extract_pose_observation(None, None)

            if obs["valid"] and obs["spine_angle"] > 60.0 and obs["box_ar"] < 1.0 and obs["box_h"] > 45.0:
                standing_heights.append(obs["box_h"])

            h_base = float(np.median(standing_heights)) if len(standing_heights) >= 3 else -1.0

            times.append(t_sec)
            kpts_xy.append(obs["kpts_xy"])
            kpts_conf.append(obs["kpts_conf"])
            com_xy.append(np.array([obs["com_x"], obs["com_y"]], dtype=np.float32))
            spine_angles.append(obs["spine_angle"])
            box_hs.append(obs["box_h"])
            box_ars.append(obs["box_ar"])
            valid_mask.append(obs["valid"])
            h_baselines.append(h_base)

        frame_idx += 1

    cap.release()
    dur = float(frame_idx) / fps if frame_idx > 0 else 0.0
    final_h_base = float(np.median(standing_heights)) if len(standing_heights) >= 3 else -1.0

    os.makedirs(os.path.dirname(out_npz), exist_ok=True)
    np.savez_compressed(
        out_npz,
        times=np.asarray(times, dtype=np.float64),
        kpts_xy=np.asarray(kpts_xy, dtype=np.float32),
        kpts_conf=np.asarray(kpts_conf, dtype=np.float32),
        com_xy=np.asarray(com_xy, dtype=np.float32),
        spine_angles=np.asarray(spine_angles, dtype=np.float32),
        box_hs=np.asarray(box_hs, dtype=np.float32),
        box_ars=np.asarray(box_ars, dtype=np.float32),
        valid_mask=np.asarray(valid_mask, dtype=bool),
        h_baselines=np.asarray(h_baselines, dtype=np.float32),
        h_baseline=np.asarray([final_h_base], dtype=np.float32),
        fps=np.asarray([fps], dtype=np.float32),
        duration_sec=np.asarray([dur], dtype=np.float32),
    )

    valid_rate = float(np.mean(valid_mask)) if valid_mask else 0.0
    return {
        "n_samples": len(times),
        "duration_sec": dur,
        "valid_rate": valid_rate,
    }


def load_label_rows(csv_paths: List[str]) -> List[Dict[str, str]]:
    seen_ids = set()
    rows: List[Dict[str, str]] = []
    for cp in csv_paths:
        if not os.path.exists(cp):
            raise FileNotFoundError(f"Label CSV not found: {cp}")
        with open(cp, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                role = r.get("role", "").strip().upper()
                rel_path = r.get("path", "").replace("\\", "/")
                if role in FORBIDDEN_ROLES or "gmdcsa24_other_subjects" in rel_path:
                    raise PermissionError(
                        f"[SECURITY VIOLATION] Refusing to extract locked test video: {r.get('video_id')} (role={role})"
                    )
                vid = r["video_id"].strip()
                if vid not in seen_ids:
                    seen_ids.add(vid)
                    rows.append(r)
    return rows


def run_extraction(
    csv_paths: List[str],
    cache_dir: str = CACHE_VIDEOS_DIR,
    force: bool = False,
) -> Dict[str, int]:
    os.makedirs(cache_dir, exist_ok=True)
    rows = load_label_rows(csv_paths)

    pending: List[Dict[str, str]] = []
    skipped = 0
    for r in rows:
        npz_path = os.path.join(cache_dir, safe_cache_name(r["video_id"]))
        if os.path.exists(npz_path) and not force:
            skipped += 1
        else:
            pending.append(r)

    print(f"[Extractor] Total rows: {len(rows)} | Cached: {skipped} | To extract: {len(pending)}", flush=True)
    if not pending:
        return {"total": len(rows), "skipped": skipped, "extracted": 0, "errors": 0}

    pose_model = PoseDetector(model_path=config.YOLO_MODEL_PATH, conf=config.CONFIDENCE_THRESHOLD)
    extracted = 0
    errors = 0
    t0 = time.time()

    for idx, r in enumerate(pending, 1):
        vid = r["video_id"]
        vpath = resolve_video_path(r["path"])
        npz_path = os.path.join(cache_dir, safe_cache_name(vid))
        try:
            info = extract_video_to_npz(pose_model, vpath, npz_path)
            extracted += 1
        except Exception as e:
            errors += 1
            print(f"  [ERROR] {vid}: {e}", flush=True)
            continue

        if idx % 20 == 0 or idx == len(pending):
            elapsed = time.time() - t0
            eta = (elapsed / idx) * (len(pending) - idx)
            print(
                f"  [Extractor] {idx}/{len(pending)} ({vid}) | n={info['n_samples']} "
                f"valid={info['valid_rate']*100:.0f}% | elapsed={elapsed:.1f}s ETA={eta:.1f}s",
                flush=True,
            )

    return {"total": len(rows), "skipped": skipped, "extracted": extracted, "errors": errors}


def main():
    parser = argparse.ArgumentParser(description="Incremental Pose Sequence Extractor for HESTA ML")
    parser.add_argument("--labels-csv", type=str, default=DEFAULT_LABELS_CSV, help="Primary labels CSV")
    parser.add_argument("--extra-csv", type=str, action="append", default=[], help="Optional extra labels CSV(s)")
    parser.add_argument("--cache-dir", type=str, default=CACHE_VIDEOS_DIR, help="Output cache directory")
    parser.add_argument("--force", action="store_true", help="Re-extract even if .npz cache exists")
    args = parser.parse_args()

    csvs = [args.labels_csv] + list(args.extra_csv)
    summary = run_extraction(csvs, cache_dir=args.cache_dir, force=args.force)
    print(f"[Extractor Done] {summary}", flush=True)


if __name__ == "__main__":
    main()
