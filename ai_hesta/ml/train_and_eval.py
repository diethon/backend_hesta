#!/usr/bin/env python3
"""
HESTA Fall Detection - Zero-Leakage Training, Ablation & ONNX Export
====================================================================
Trains and compares 3 temporal skeleton architectures (FallMLP, FallTCN1D, FallBiGRU)
using strict video-level stratified splitting, causal feature extraction, and
skeleton-domain data augmentation (training only).

Outputs in `ml/artifacts/`:
- `train_val_split.json`
- `fall_mlp.onnx`, `fall_tcn1d.onnx`, `fall_bigru.onnx`
- `fall_classifier.onnx` (winning model) & `fall_classifier_meta.json`
- `ablation_val_results.json`
- `plots/training_curves.png`, `plots/pr_roc_curves.png`, `plots/confusion_matrices.png`
"""

import os
import sys
import csv
import json
import math
import copy
import time
import shutil
import argparse
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ML_DIR = os.path.abspath(os.path.dirname(__file__))
AI_HESTA_DIR = os.path.abspath(os.path.join(ML_DIR, ".."))
EVAL_DIR = os.path.abspath(os.path.join(AI_HESTA_DIR, "eval"))

for p in (AI_HESTA_DIR, ML_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from feature_extractor import (
    WINDOW_LEN,
    FEATURE_DIM,
    resample_window_to_features,
    augment_sequence,
)
from extract_dataset import (
    DEFAULT_LABELS_CSV,
    CACHE_VIDEOS_DIR,
    FORBIDDEN_ROLES,
    load_label_rows,
    safe_cache_name,
)
from models import build_model, count_parameters, export_to_onnx

ARTIFACTS_DIR = os.path.join(ML_DIR, "artifacts")
PLOTS_DIR = os.path.join(ARTIFACTS_DIR, "plots")


def set_seed(seed: int = 42):
    np.random.seed(seed)
    torch.manual_seed(seed)


def compute_roc_pr_auc(y_true: np.ndarray, y_score: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float, np.ndarray, np.ndarray, float]:
    """Computes exact ROC curve/AUC and PR curve/AUC in pure NumPy."""
    y_true = np.asarray(y_true, dtype=np.int32)
    y_score = np.asarray(y_score, dtype=np.float64)
    n_pos = int(np.sum(y_true == 1))
    n_neg = int(np.sum(y_true == 0))
    if n_pos == 0 or n_neg == 0:
        return np.array([0.0, 1.0]), np.array([0.0, 1.0]), 0.0, np.array([0.0, 1.0]), np.array([1.0, 0.0]), 0.0

    order = np.argsort(-y_score, kind="mergesort")
    y_sorted = y_true[order]
    s_sorted = y_score[order]

    # Group ties cleanly
    distinct_idx = np.where(np.diff(s_sorted) != 0)[0]
    thresh_idxs = np.r_[distinct_idx, y_sorted.size - 1]
    tps = np.cumsum(y_sorted)[thresh_idxs].astype(np.float64)
    fps = (1 + thresh_idxs - tps).astype(np.float64)

    fpr = np.r_[0.0, fps / n_neg, 1.0]
    tpr = np.r_[0.0, tps / n_pos, 1.0]
    roc_auc = float(np.trapezoid(tpr, fpr) if hasattr(np, "trapezoid") else np.trapz(tpr, fpr))

    precisions = tps / np.maximum(tps + fps, 1.0)
    recalls = tps / n_pos
    pr_rec = np.r_[0.0, recalls]
    pr_prec = np.r_[1.0, precisions]
    pr_auc = float(np.trapezoid(pr_prec, pr_rec) if hasattr(np, "trapezoid") else np.trapz(pr_prec, pr_rec))
    return fpr, tpr, roc_auc, pr_rec, pr_prec, pr_auc


def activity_group(row: Dict[str, str]) -> str:
    ds = row.get("dataset", "")
    act = row.get("activity", "").lower()
    if ds == "fallvision":
        for ctx in ("bed", "chair", "standing"):
            if ctx in act:
                return ctx
    elif ds == "urfd":
        if "lying" in act:
            return "lying"
        if "bending" in act:
            return "bending"
        if "chair" in act:
            return "chair"
        return "general"
    elif "own" in ds:
        return act if act else "own_general"
    return "general"


def stratified_video_split(
    rows: List[Dict[str, str]],
    val_ratio: float = 0.20,
    seed: int = 42,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], List[Dict[str, str]]]:
    """
    Splits videos 80/20 at the VIDEO level (zero clip overlap).
    Any REVIEW_NEEDED rows are excluded from training windows and logged separately.
    """
    rng = np.random.default_rng(seed)
    review_rows = [r for r in rows if r.get("auto_label_conf", "") == "REVIEW_NEEDED"]
    clean_rows = [r for r in rows if r.get("auto_label_conf", "") != "REVIEW_NEEDED"]

    strata: Dict[Tuple[str, str, str], List[Dict[str, str]]] = {}
    for r in clean_rows:
        key = (r["dataset"], r["label"], activity_group(r))
        strata.setdefault(key, []).append(r)

    train_rows: List[Dict[str, str]] = []
    val_rows: List[Dict[str, str]] = []

    for key in sorted(strata.keys()):
        grp = list(strata[key])
        idx = np.arange(len(grp))
        rng.shuffle(idx)
        grp = [grp[i] for i in idx]
        n_val = max(1, int(round(len(grp) * val_ratio))) if len(grp) >= 3 else 0
        val_rows.extend(grp[:n_val])
        train_rows.extend(grp[n_val:])

    return train_rows, val_rows, review_rows


def _load_npz(cache_dir: str, video_id: str) -> Dict[str, Any]:
    path = os.path.join(cache_dir, safe_cache_name(video_id))
    if not os.path.exists(path):
        raise FileNotFoundError(f"Missing pose cache .npz for {video_id}: {path}")
    with np.load(path) as data:
        return {k: data[k] for k in data.files}


def _causal_h_baseline(times: np.ndarray, h_baselines: np.ndarray, t_end: float) -> Optional[float]:
    if len(times) == 0 or len(h_baselines) == 0:
        return None
    pos = int(np.searchsorted(times, t_end, side="right")) - 1
    pos = max(0, min(pos, len(h_baselines) - 1))
    val = float(h_baselines[pos])
    return val if val >= 50.0 else None


def window_weight_for_row(row: Dict[str, str]) -> float:
    """Assigns higher sample weight to controlled lying/bed/chair ADLs and user-recorded clips."""
    ds = row.get("dataset", "").strip().lower()
    lbl = row.get("label", "").strip().lower()
    act = row.get("activity", "").strip().lower()
    w = 1.0
    if lbl != "fall":
        if any(k in act for k in ("bed", "lying", "sofa", "couch")):
            w = 2.5
        elif any(k in act for k in ("chair", "sit", "bending", "squat")):
            w = 1.5
    if "own" in ds:
        w = max(w, 2.5 if lbl == "fall" else 2.0)
    return w


def _cap_train_negatives(
    seqs: List[np.ndarray],
    ys: List[int],
    max_neg: int = 28,
) -> Tuple[List[np.ndarray], List[int]]:
    """Caps negative windows per training video evenly so long 20-36s clips don't flood 3s clips."""
    neg_idxs = [i for i, y in enumerate(ys) if y == 0]
    if len(neg_idxs) <= max_neg:
        return seqs, ys
    chosen_pos = np.linspace(0, len(neg_idxs) - 1, max_neg).round().astype(int)
    keep_neg = {neg_idxs[j] for j in chosen_pos}
    out_s = [s for i, s in enumerate(seqs) if ys[i] != 0 or i in keep_neg]
    out_y = [y for i, y in enumerate(ys) if y != 0 or i in keep_neg]
    return out_s, out_y


def build_windows_for_video(
    row: Dict[str, str],
    npz_data: Dict[str, Any],
    stride_sec: float,
    is_train: bool,
) -> Tuple[List[np.ndarray], List[int]]:
    times = npz_data["times"]
    kpts_xy = npz_data["kpts_xy"]
    kpts_conf = npz_data["kpts_conf"]
    com_xy = npz_data["com_xy"]
    spine_angles = npz_data["spine_angles"]
    box_hs = npz_data["box_hs"]
    box_ars = npz_data["box_ars"]
    valid_mask = npz_data["valid_mask"]
    h_baselines = npz_data["h_baselines"]
    dur = float(npz_data["duration_sec"][0]) if "duration_sec" in npz_data else float(row.get("duration_sec") or 0.0)
    if dur <= 0.0 and len(times) > 0:
        dur = float(times[-1])

    label = row["label"].strip().lower()
    t_start_grid = min(dur, 0.55)
    if dur < 0.6:
        t_ends = [dur]
    else:
        n_steps = int(math.floor((dur - t_start_grid) / stride_sec)) + 1
        t_ends = [min(dur, t_start_grid + i * stride_sec) for i in range(max(1, n_steps))]
        if abs(t_ends[-1] - dur) > 0.05:
            t_ends.append(dur)

    seqs: List[np.ndarray] = []
    ys: List[int] = []

    if label != "fall":
        for te in t_ends:
            hb = _causal_h_baseline(times, h_baselines, te)
            seq, vr = resample_window_to_features(
                times, kpts_xy, kpts_conf, com_xy, spine_angles, box_hs, box_ars, valid_mask, te, hb
            )
            if vr >= 0.40:
                seqs.append(seq)
                ys.append(0)
        valid_idxs = np.where(valid_mask)[0]
        if len(valid_idxs) > 0:
            tail_idxs = valid_idxs[-5:]
            tail_ang = float(np.median(spine_angles[tail_idxs]))
            tail_ar = float(np.median(box_ars[tail_idxs]))
            if tail_ang <= 60.0 or tail_ar >= 1.05:
                last_vi = int(valid_idxs[-1])
                n_pad = 32
                t_base = max(dur, float(times[-1])) if len(times) > 0 else dur
                t_pad = np.array([t_base + (k + 1) / 15.0 for k in range(n_pad)], dtype=np.float64)
                times_ext = np.concatenate([times, t_pad])
                kpts_xy_ext = np.concatenate(
                    [kpts_xy, np.repeat(kpts_xy[last_vi:last_vi + 1], n_pad, axis=0)], axis=0
                )
                kpts_conf_ext = np.concatenate(
                    [kpts_conf, np.repeat(kpts_conf[last_vi:last_vi + 1], n_pad, axis=0)], axis=0
                )
                com_xy_ext = np.concatenate(
                    [com_xy, np.repeat(com_xy[last_vi:last_vi + 1], n_pad, axis=0)], axis=0
                )
                spine_angles_ext = np.concatenate(
                    [spine_angles, np.full((n_pad,), float(spine_angles[last_vi]), dtype=spine_angles.dtype)]
                )
                box_hs_ext = np.concatenate(
                    [box_hs, np.full((n_pad,), float(box_hs[last_vi]), dtype=box_hs.dtype)]
                )
                box_ars_ext = np.concatenate(
                    [box_ars, np.full((n_pad,), float(box_ars[last_vi]), dtype=box_ars.dtype)]
                )
                valid_mask_ext = np.concatenate([valid_mask, np.ones((n_pad,), dtype=bool)])
                hb_last = float(h_baselines[-1]) if len(h_baselines) > 0 else -1.0
                h_baselines_ext = np.concatenate(
                    [h_baselines, np.full((n_pad,), hb_last, dtype=h_baselines.dtype)]
                )
                tail_offsets = (
                    (0.40, 0.80, 1.20, 1.60, 2.00)
                    if is_train
                    else (0.27, 0.53, 0.80, 1.07, 1.33, 1.60, 1.87)
                )
                for off in tail_offsets:
                    te = t_base + off
                    hb = _causal_h_baseline(times_ext, h_baselines_ext, te)
                    seq, vr = resample_window_to_features(
                        times_ext,
                        kpts_xy_ext,
                        kpts_conf_ext,
                        com_xy_ext,
                        spine_angles_ext,
                        box_hs_ext,
                        box_ars_ext,
                        valid_mask_ext,
                        te,
                        hb,
                    )
                    if vr >= 0.40:
                        seqs.append(seq)
                        ys.append(0)
        if is_train:
            return _cap_train_negatives(seqs, ys, max_neg=28)
        return seqs, ys

    # Fall video
    fs_raw = row.get("fall_start_sec", "")
    fe_raw = row.get("fall_end_sec", "")
    fs = float(fs_raw) if fs_raw not in ("", None) else 0.15 * dur
    fe = float(fe_raw) if fe_raw not in ("", None) else 0.75 * dur
    if fe <= fs:
        fe = min(dur, fs + 0.5)

    if not is_train:
        # For Val video-level evaluation, keep all valid windows across the clip chronologically
        for te in t_ends:
            hb = _causal_h_baseline(times, h_baselines, te)
            seq, vr = resample_window_to_features(
                times, kpts_xy, kpts_conf, com_xy, spine_angles, box_hs, box_ars, valid_mask, te, hb
            )
            if vr >= 0.40:
                win_start = max(0.0, te - 2.0)
                overlap = max(0.0, min(te, fe) - max(win_start, fs))
                min_ov = min(0.35, 0.5 * max(fe - fs, 0.1))
                if (fs + 0.25 <= te <= fe + 1.25) and overlap >= min_ov:
                    seqs.append(seq)
                    ys.append(1)
                elif te <= fs - 0.15:
                    seqs.append(seq)
                    ys.append(0)
                else:
                    # Include in validation sequence stream with -1 (ignored for window AUC, used for video score)
                    seqs.append(seq)
                    ys.append(-1)
        return seqs, ys

    # Training windows for Fall video
    pos_count = 0
    for te in t_ends:
        win_start = max(0.0, te - 2.0)
        overlap = max(0.0, min(te, fe) - max(win_start, fs))
        min_ov = min(0.35, 0.5 * max(fe - fs, 0.1))

        target: Optional[int] = None
        if (fs + 0.25 <= te <= fe + 1.25) and overlap >= min_ov:
            target = 1
        elif te <= fs - 0.15:
            target = 0

        if target is None:
            continue

        hb = _causal_h_baseline(times, h_baselines, te)
        seq, vr = resample_window_to_features(
            times, kpts_xy, kpts_conf, com_xy, spine_angles, box_hs, box_ars, valid_mask, te, hb
        )
        if vr >= 0.40:
            seqs.append(seq)
            ys.append(target)
            if target == 1:
                pos_count += 1

    # Fallback if a short clip missed strict overlap
    if pos_count == 0:
        te = min(dur, fe + 0.40)
        hb = _causal_h_baseline(times, h_baselines, te)
        seq, vr = resample_window_to_features(
            times, kpts_xy, kpts_conf, com_xy, spine_angles, box_hs, box_ars, valid_mask, te, hb
        )
        if vr >= 0.25:
            seqs.append(seq)
            ys.append(1)

    if is_train:
        return _cap_train_negatives(seqs, ys, max_neg=28)
    return seqs, ys


class PoseWindowDataset(Dataset):
    def __init__(
        self,
        X: np.ndarray,
        y: np.ndarray,
        weights: Optional[np.ndarray] = None,
        augment: bool = False,
        seed: int = 42,
    ):
        self.X = X.astype(np.float32)
        self.y = y.astype(np.float32)
        self.w = np.ones(len(X), dtype=np.float32) if weights is None else weights.astype(np.float32)
        self.augment = augment
        self.rng = np.random.default_rng(seed)

    def __len__(self) -> int:
        return len(self.X)

    def __getitem__(self, idx: int):
        seq = self.X[idx]
        if self.augment:
            seq = augment_sequence(seq, self.rng)
        return (
            torch.from_numpy(seq),
            torch.tensor(self.y[idx], dtype=torch.float32),
            torch.tensor(self.w[idx], dtype=torch.float32),
        )


def video_score_from_probs(probs: np.ndarray, ema_alpha: float = 0.45) -> float:
    """
    Computes video-level fall score using the exact Hybrid decision criterion:
    EMA-smoothed probability must sustain `>= tau` for 2 consecutive windows
    (equivalent to max over adjacent pairs of min(ema[i-1], ema[i])).
    """
    if len(probs) == 0:
        return 0.0
    if len(probs) == 1:
        return float(probs[0])
    ema = np.empty_like(probs, dtype=np.float64)
    ema[0] = float(probs[0])
    for i in range(1, len(probs)):
        ema[i] = ema_alpha * float(probs[i]) + (1.0 - ema_alpha) * ema[i - 1]
    pair_mins = np.minimum(ema[:-1], ema[1:])
    return float(np.max(pair_mins))


def evaluate_val_videos(
    model: nn.Module,
    val_videos: List[Dict[str, Any]],
    threshold: Optional[float] = None,
) -> Dict[str, Any]:
    model.eval()
    video_labels: List[int] = []
    video_scores: List[float] = []
    win_labels: List[int] = []
    win_scores: List[float] = []

    with torch.no_grad():
        for v in val_videos:
            X_v = v["X"]
            y_v = v["y"]
            if len(X_v) == 0:
                probs = np.zeros((0,), dtype=np.float64)
            else:
                logits = model(torch.from_numpy(X_v)).squeeze(-1).numpy()
                probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -30.0, 30.0)))

            v_score = video_score_from_probs(probs)
            video_labels.append(1 if v["label"] == "fall" else 0)
            video_scores.append(v_score)

            for p_i, y_i in zip(probs, y_v):
                if y_i in (0, 1):
                    win_labels.append(int(y_i))
                    win_scores.append(float(p_i))

    vl_arr = np.asarray(video_labels, dtype=np.int32)
    vs_arr = np.asarray(video_scores, dtype=np.float64)

    # Sweep tau if threshold is None
    if threshold is None:
        best_tau = 0.50
        best_key = (-1.0, -1.0, -1.0)
        for tau in np.arange(0.30, 0.86, 0.02):
            preds = (vs_arr >= tau).astype(np.int32)
            tp = int(np.sum((preds == 1) & (vl_arr == 1)))
            fp = int(np.sum((preds == 1) & (vl_arr == 0)))
            fn = int(np.sum((preds == 0) & (vl_arr == 1)))
            prec = tp / (tp + fp) if (tp + fp) else 0.0
            rec = tp / (tp + fn) if (tp + fn) else 0.0
            f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
            key = (round(f1, 6), round(prec, 6), -abs(float(tau) - 0.55))
            if key > best_key:
                best_key = key
                best_tau = round(float(tau), 2)
        tau_used = best_tau
    else:
        tau_used = float(threshold)

    preds = (vs_arr >= tau_used).astype(np.int32)
    tp = int(np.sum((preds == 1) & (vl_arr == 1)))
    fp = int(np.sum((preds == 1) & (vl_arr == 0)))
    tn = int(np.sum((preds == 0) & (vl_arr == 0)))
    fn = int(np.sum((preds == 0) & (vl_arr == 1)))
    tot = tp + fp + tn + fn
    acc = (tp + tn) / tot if tot else 0.0
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0

    v_fpr, v_tpr, v_roc_auc, v_prec_c, v_rec_c, v_pr_auc = compute_roc_pr_auc(vl_arr, vs_arr)
    _, _, w_roc_auc, _, _, w_pr_auc = compute_roc_pr_auc(
        np.asarray(win_labels, dtype=np.int32), np.asarray(win_scores, dtype=np.float64)
    )

    return {
        "threshold": tau_used,
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "accuracy": round(acc, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "video_roc_auc": round(v_roc_auc, 4),
        "video_pr_auc": round(v_pr_auc, 4),
        "window_roc_auc": round(w_roc_auc, 4),
        "window_pr_auc": round(w_pr_auc, 4),
        "_curve_data": {
            "fpr": v_fpr.tolist(),
            "tpr": v_tpr.tolist(),
            "pr_rec": v_prec_c.tolist(),
            "pr_prec": v_rec_c.tolist(),
            "video_labels": vl_arr.tolist(),
            "video_scores": vs_arr.tolist(),
        },
    }


def train_single_arch(
    arch: str,
    X_train: np.ndarray,
    y_train: np.ndarray,
    val_videos: List[Dict[str, Any]],
    w_train: Optional[np.ndarray] = None,
    epochs: int = 35,
    batch_size: int = 64,
    patience: int = 8,
    seed: int = 42,
) -> Tuple[nn.Module, Dict[str, Any]]:
    set_seed(seed)
    model = build_model(arch)
    n_pos = max(1, int(np.sum(y_train == 1)))
    n_neg = max(1, int(np.sum(y_train == 0)))
    pos_weight_val = min(6.0, max(1.0, n_neg / float(n_pos)))

    criterion = nn.BCEWithLogitsLoss(
        pos_weight=torch.tensor([pos_weight_val], dtype=torch.float32),
        reduction="none",
    )
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs)

    train_ds = PoseWindowDataset(X_train, y_train, weights=w_train, augment=True, seed=seed)
    train_loader = DataLoader(train_ds, batch_size=batch_size, shuffle=True, drop_last=False)

    best_state = copy.deepcopy(model.state_dict())
    best_score = (-1.0, -1.0, -1.0)
    best_epoch = 0
    wait = 0
    history = {"train_loss": [], "val_f1_05": [], "val_pr_auc": []}

    for ep in range(1, epochs + 1):
        model.train()
        tot_loss = 0.0
        n_items = 0
        for xb, yb, wb in train_loader:
            optimizer.zero_grad()
            logits = model(xb).squeeze(-1)
            loss = (criterion(logits, yb) * wb).mean()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            optimizer.step()
            tot_loss += float(loss.item()) * len(xb)
            n_items += len(xb)
        scheduler.step()

        avg_loss = tot_loss / max(1, n_items)
        val_ep = evaluate_val_videos(model, val_videos, threshold=0.50)
        history["train_loss"].append(round(avg_loss, 4))
        history["val_f1_05"].append(val_ep["f1"])
        history["val_pr_auc"].append(val_ep["video_pr_auc"])

        score_key = (val_ep["f1"], val_ep["video_pr_auc"], -val_ep["fp"])
        if score_key > best_score:
            best_score = score_key
            best_state = copy.deepcopy(model.state_dict())
            best_epoch = ep
            wait = 0
        else:
            wait += 1
            if wait >= patience:
                break

    model.load_state_dict(best_state)
    final_val = evaluate_val_videos(model, val_videos, threshold=None)
    final_val["best_epoch"] = best_epoch
    final_val["pos_weight"] = round(pos_weight_val, 3)
    final_val["history"] = history
    return model, final_val


def generate_plots(results_by_arch: Dict[str, Dict[str, Any]], out_dir: str):
    os.makedirs(out_dir, exist_ok=True)
    colors = {"mlp": "#64748b", "tcn1d": "#2563eb", "bigru": "#10b981"}
    labels = {"mlp": "FallMLP", "tcn1d": "FallTCN1D", "bigru": "FallBiGRU"}

    # 1. Training curves
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2))
    for arch, res in results_by_arch.items():
        hist = res["history"]
        eps = range(1, len(hist["train_loss"]) + 1)
        axes[0].plot(eps, hist["train_loss"], label=labels[arch], color=colors[arch], linewidth=2)
        axes[1].plot(eps, hist["val_f1_05"], label=labels[arch], color=colors[arch], linewidth=2)
    axes[0].set_title("Training Loss (BCEWithLogits)")
    axes[0].set_xlabel("Epoch")
    axes[0].set_ylabel("Loss")
    axes[0].grid(alpha=0.3)
    axes[0].legend()
    axes[1].set_title("Validation Video-Level F1 (@ tau=0.50)")
    axes[1].set_xlabel("Epoch")
    axes[1].set_ylabel("F1 Score")
    axes[1].set_ylim(0.0, 1.05)
    axes[1].grid(alpha=0.3)
    axes[1].legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "training_curves.png"), dpi=160)
    plt.close(fig)

    # 2. PR & ROC Curves
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.5))
    for arch, res in results_by_arch.items():
        cd = res["_curve_data"]
        axes[0].plot(cd["fpr"], cd["tpr"], label=f"{labels[arch]} (AUC={res['video_roc_auc']:.3f})", color=colors[arch], linewidth=2)
        axes[1].plot(cd["pr_rec"], cd["pr_prec"], label=f"{labels[arch]} (AUC={res['video_pr_auc']:.3f})", color=colors[arch], linewidth=2)
    axes[0].plot([0, 1], [0, 1], "k--", alpha=0.4)
    axes[0].set_title("Validation Video-Level ROC Curve")
    axes[0].set_xlabel("False Positive Rate")
    axes[0].set_ylabel("True Positive Rate")
    axes[0].grid(alpha=0.3)
    axes[0].legend(loc="lower right")
    axes[1].set_title("Validation Video-Level Precision-Recall Curve")
    axes[1].set_xlabel("Recall")
    axes[1].set_ylabel("Precision")
    axes[1].set_xlim(0.0, 1.02)
    axes[1].set_ylim(0.0, 1.05)
    axes[1].grid(alpha=0.3)
    axes[1].legend(loc="lower left")
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "pr_roc_curves.png"), dpi=160)
    plt.close(fig)

    # 3. Confusion matrices
    n_arch = len(results_by_arch)
    fig, axes = plt.subplots(1, n_arch, figsize=(4.0 * n_arch, 3.8))
    if n_arch == 1:
        axes = [axes]
    for ax, (arch, res) in zip(axes, results_by_arch.items()):
        cm = np.array([[res["tn"], res["fp"]], [res["fn"], res["tp"]]])
        ax.imshow(cm, cmap="Blues")
        ax.set_xticks([0, 1])
        ax.set_yticks([0, 1])
        ax.set_xticklabels(["Pred ADL", "Pred Fall"])
        ax.set_yticklabels(["True ADL", "True Fall"])
        ax.set_title(f"{labels[arch]}\nF1={res['f1']*100:.1f}% (tau={res['threshold']})")
        for i in range(2):
            for j in range(2):
                ax.text(j, i, str(cm[i, j]), ha="center", va="center", fontsize=14,
                        color="white" if cm[i, j] > cm.max() * 0.55 else "black")
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "confusion_matrices.png"), dpi=160)
    plt.close(fig)


def run_training_pipeline(
    csv_paths: List[str],
    cache_dir: str = CACHE_VIDEOS_DIR,
    artifacts_dir: str = ARTIFACTS_DIR,
    archs: Optional[List[str]] = None,
    epochs: int = 35,
    seed: int = 42,
) -> Dict[str, Any]:
    os.makedirs(artifacts_dir, exist_ok=True)
    os.makedirs(os.path.join(artifacts_dir, "plots"), exist_ok=True)
    if archs is None:
        archs = ["mlp", "tcn1d", "bigru"]

    rows = load_label_rows(csv_paths)
    train_rows, val_rows, review_rows = stratified_video_split(rows, val_ratio=0.20, seed=seed)

    # Verify 0 overlap
    train_ids = {r["video_id"] for r in train_rows}
    val_ids = {r["video_id"] for r in val_rows}
    assert len(train_ids & val_ids) == 0, "Data leakage detected between Train and Val!"

    split_info = {
        "seed": seed,
        "train_count": len(train_rows),
        "val_count": len(val_rows),
        "excluded_review_needed": [r["video_id"] for r in review_rows],
        "train_videos": [{"video_id": r["video_id"], "dataset": r["dataset"], "role": r["role"], "label": r["label"], "path": r["path"]} for r in train_rows],
        "val_videos": [{"video_id": r["video_id"], "dataset": r["dataset"], "role": r["role"], "label": r["label"], "path": r["path"]} for r in val_rows],
    }
    with open(os.path.join(artifacts_dir, "train_val_split.json"), "w", encoding="utf-8") as f:
        json.dump(split_info, f, indent=2)

    print(
        f"[TrainPipeline] Video split (seed={seed}): Train={len(train_rows)} "
        f"(Fall={sum(1 for r in train_rows if r['label']=='fall')}, ADL={sum(1 for r in train_rows if r['label']!='fall')}) | "
        f"Val={len(val_rows)} (Fall={sum(1 for r in val_rows if r['label']=='fall')}, ADL={sum(1 for r in val_rows if r['label']!='fall')}) | "
        f"Excluded REVIEW_NEEDED={len(review_rows)}",
        flush=True,
    )

    # Build windows
    X_tr_list: List[np.ndarray] = []
    y_tr_list: List[int] = []
    w_tr_list: List[float] = []
    for r in train_rows:
        npz = _load_npz(cache_dir, r["video_id"])
        seqs, ys = build_windows_for_video(r, npz, stride_sec=0.20, is_train=True)
        w_row = window_weight_for_row(r)
        X_tr_list.extend(seqs)
        y_tr_list.extend(ys)
        w_tr_list.extend([w_row] * len(ys))

    X_train = np.asarray(X_tr_list, dtype=np.float32)
    y_train = np.asarray(y_tr_list, dtype=np.int32)
    w_train = np.asarray(w_tr_list, dtype=np.float32)

    val_videos_data: List[Dict[str, Any]] = []
    for r in val_rows:
        npz = _load_npz(cache_dir, r["video_id"])
        seqs, ys = build_windows_for_video(r, npz, stride_sec=0.133, is_train=False)
        X_v = np.asarray(seqs, dtype=np.float32) if seqs else np.zeros((0, WINDOW_LEN, FEATURE_DIM), dtype=np.float32)
        y_v = np.asarray(ys, dtype=np.int32)
        val_videos_data.append({
            "video_id": r["video_id"],
            "label": r["label"],
            "X": X_v,
            "y": y_v,
        })

    print(
        f"[TrainPipeline] Windows -> Train={len(X_train)} (Pos={int(np.sum(y_train==1))}, Neg={int(np.sum(y_train==0))}) | "
        f"Val videos={len(val_videos_data)}",
        flush=True,
    )

    results_by_arch: Dict[str, Dict[str, Any]] = {}
    trained_models: Dict[str, nn.Module] = {}

    for arch in archs:
        t0 = time.time()
        print(f"\n--- Training {arch.upper()} ---", flush=True)
        model, val_res = train_single_arch(
            arch, X_train, y_train, val_videos_data, w_train=w_train, epochs=epochs, seed=seed
        )
        onnx_path = os.path.join(artifacts_dir, f"fall_{arch}.onnx")
        onnx_info = export_to_onnx(model, onnx_path)
        val_res["onnx"] = onnx_info
        val_res["train_time_sec"] = round(time.time() - t0, 1)
        results_by_arch[arch] = val_res
        trained_models[arch] = model
        print(
            f"  [{arch.upper()}] BestEpoch={val_res['best_epoch']} | tau={val_res['threshold']} | "
            f"TP={val_res['tp']} FN={val_res['fn']} FP={val_res['fp']} TN={val_res['tn']} | "
            f"Acc={val_res['accuracy']*100:.1f}% Prec={val_res['precision']*100:.1f}% "
            f"Rec={val_res['recall']*100:.1f}% F1={val_res['f1']*100:.1f}% | "
            f"PR-AUC={val_res['video_pr_auc']:.3f} | ONNX={onnx_info['size_kb']}KB ({onnx_info['cpu_latency_ms']}ms)",
            flush=True,
        )

    # Select winning model: combined (Val F1 + PR-AUC), tie-break F1, lower FP, then faster CPU latency
    best_arch = max(
        results_by_arch.keys(),
        key=lambda a: (
            round(0.5 * results_by_arch[a]["f1"] + 0.5 * results_by_arch[a]["video_pr_auc"], 4),
            results_by_arch[a]["f1"],
            -results_by_arch[a]["fp"],
            -results_by_arch[a]["onnx"]["cpu_latency_ms"],
        ),
    )
    winner_src = os.path.join(artifacts_dir, f"fall_{best_arch}.onnx")
    winner_dst = os.path.join(artifacts_dir, "fall_classifier.onnx")
    shutil.copyfile(winner_src, winner_dst)

    best_res = results_by_arch[best_arch]
    meta = {
        "arch": best_arch,
        "threshold": best_res["threshold"],
        "window_len": WINDOW_LEN,
        "feature_dim": FEATURE_DIM,
        "target_fps": 15.0,
        "ema_alpha": 0.45,
        "consecutive_required": 2,
        "val_metrics": {k: best_res[k] for k in ("tp", "fn", "fp", "tn", "accuracy", "precision", "recall", "f1", "video_roc_auc", "video_pr_auc")},
        "onnx": {**best_res["onnx"], "onnx_path": os.path.basename(winner_dst)},
        "train_videos": len(train_rows),
        "val_videos": len(val_rows),
    }
    with open(os.path.join(artifacts_dir, "fall_classifier_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    clean_ablation = {}
    for arch, res in results_by_arch.items():
        clean_ablation[arch] = {k: v for k, v in res.items() if k != "_curve_data"}
    with open(os.path.join(artifacts_dir, "ablation_val_results.json"), "w", encoding="utf-8") as f:
        json.dump({"best_arch": best_arch, "models": clean_ablation}, f, indent=2)

    generate_plots(results_by_arch, os.path.join(artifacts_dir, "plots"))
    print(f"\n[TrainPipeline Done] Winner: {best_arch.upper()} -> {winner_dst} (tau={best_res['threshold']}, Val F1={best_res['f1']*100:.1f}%)", flush=True)
    return {"best_arch": best_arch, "results": clean_ablation, "meta": meta}


def main():
    parser = argparse.ArgumentParser(description="Train and evaluate HESTA Temporal Fall Classifiers")
    parser.add_argument("--labels-csv", type=str, default=DEFAULT_LABELS_CSV)
    parser.add_argument("--extra-csv", type=str, action="append", default=[])
    parser.add_argument("--cache-dir", type=str, default=CACHE_VIDEOS_DIR)
    parser.add_argument("--artifacts-dir", type=str, default=ARTIFACTS_DIR)
    parser.add_argument("--archs", type=str, default="mlp,tcn1d,bigru")
    parser.add_argument("--epochs", type=int, default=35)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    csvs = [args.labels_csv] + list(args.extra_csv)
    archs = [a.strip().lower() for a in args.archs.split(",") if a.strip()]
    run_training_pipeline(csvs, cache_dir=args.cache_dir, artifacts_dir=args.artifacts_dir, archs=archs, epochs=args.epochs, seed=args.seed)


if __name__ == "__main__":
    main()
