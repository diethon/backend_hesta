#!/usr/bin/env python3
"""
HESTA Fall Detection - Shared Temporal Pose Feature Extractor
=============================================================
Used identically by offline dataset extraction/training AND live Orange Pi 5 Plus
streaming inference (100% train-serve parity).

Produces fixed-shape (WINDOW_LEN=30, FEATURE_DIM=55) float32 tensors representing
2.0 seconds at TARGET_FPS=15.0 Hz, normalized relative to subject Center-of-Mass
and baseline standing height so predictions are scale-invariant across camera
distances and frame rates.
"""

import math
from collections import deque
from typing import Any, Dict, Optional, Tuple

import numpy as np

TARGET_FPS: float = 15.0
WINDOW_LEN: int = 30  # 2.0 seconds @ 15 FPS
FEATURE_DIM: int = 55  # 34 rel kpts + 17 kpt confs + 4 kinematic/geometry features
FLIP_PAIRS = [
    (1, 2),
    (3, 4),
    (5, 6),
    (7, 8),
    (9, 10),
    (11, 12),
    (13, 14),
    (15, 16),
]


def extract_pose_observation(
    kpts_17x3: np.ndarray,
    box_xyxy: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """
    Extracts standardized spatial & geometric observation from one person's
    (17, 3) keypoints [x, y, conf] and optional [x1, y1, x2, y2] box.
    """
    if kpts_17x3 is None or kpts_17x3.shape != (17, 3):
        return {
            "com_x": 0.0,
            "com_y": 0.0,
            "sh_x": 0.0,
            "sh_y": 0.0,
            "spine_angle": 90.0,
            "box_h": 100.0,
            "box_ar": 0.5,
            "kpts_xy": np.zeros((17, 2), dtype=np.float32),
            "kpts_conf": np.zeros((17,), dtype=np.float32),
            "valid": False,
        }

    xy = kpts_17x3[:, :2].astype(np.float32)
    confs = np.clip(kpts_17x3[:, 2].astype(np.float32), 0.0, 1.0)

    # Hip Center-of-Mass (11: L_Hip, 12: R_Hip)
    hip_ok = bool(confs[11] > 0.25 or confs[12] > 0.25)
    if confs[11] > 0.25 and confs[12] > 0.25:
        com_x = float((xy[11, 0] + xy[12, 0]) * 0.5)
        com_y = float((xy[11, 1] + xy[12, 1]) * 0.5)
    elif confs[11] > 0.25:
        com_x, com_y = float(xy[11, 0]), float(xy[11, 1])
    elif confs[12] > 0.25:
        com_x, com_y = float(xy[12, 0]), float(xy[12, 1])
    else:
        com_x, com_y = None, None

    # Shoulder center (5: L_Shoulder, 6: R_Shoulder)
    sh_ok = bool(confs[5] > 0.25 or confs[6] > 0.25)
    if confs[5] > 0.25 and confs[6] > 0.25:
        sh_x = float((xy[5, 0] + xy[6, 0]) * 0.5)
        sh_y = float((xy[5, 1] + xy[6, 1]) * 0.5)
    elif confs[5] > 0.25:
        sh_x, sh_y = float(xy[5, 0]), float(xy[5, 1])
    elif confs[6] > 0.25:
        sh_x, sh_y = float(xy[6, 0]), float(xy[6, 1])
    else:
        sh_x, sh_y = None, None

    valid_pts = xy[confs > 0.25]
    if com_x is None:
        if sh_x is not None:
            com_x, com_y = sh_x, sh_y
        elif len(valid_pts) > 0:
            com_x = float(np.mean(valid_pts[:, 0]))
            com_y = float(np.mean(valid_pts[:, 1]))
        elif box_xyxy is not None:
            com_x = float((box_xyxy[0] + box_xyxy[2]) * 0.5)
            com_y = float((box_xyxy[1] + box_xyxy[3]) * 0.5)
        else:
            com_x, com_y = 0.0, 0.0

    if sh_x is None:
        sh_x, sh_y = com_x, com_y

    if hip_ok and sh_ok:
        dx = sh_x - com_x
        dy = com_y - sh_y
        spine_angle = float(math.degrees(math.atan2(dy, abs(dx) + 1e-5))) if dy > 0 else 0.0
    else:
        spine_angle = 90.0

    if box_xyxy is not None:
        bw = max(float(box_xyxy[2] - box_xyxy[0]), 1.0)
        bh = max(float(box_xyxy[3] - box_xyxy[1]), 10.0)
        box_h = bh
        box_ar = float(bw / bh)
    elif len(valid_pts) >= 2:
        bw = max(float(np.max(valid_pts[:, 0]) - np.min(valid_pts[:, 0])), 1.0)
        bh = max(float(np.max(valid_pts[:, 1]) - np.min(valid_pts[:, 1])), 10.0)
        box_h = bh
        box_ar = float(bw / bh)
    else:
        box_h = 100.0
        box_ar = 0.5

    is_valid = bool(len(valid_pts) >= 4 or (hip_ok and sh_ok))
    return {
        "com_x": float(com_x),
        "com_y": float(com_y),
        "sh_x": float(sh_x),
        "sh_y": float(sh_y),
        "spine_angle": float(spine_angle),
        "box_h": float(box_h),
        "box_ar": float(box_ar),
        "kpts_xy": xy,
        "kpts_conf": confs,
        "valid": is_valid,
    }


def _interp_grid_gaps(
    grid_kpts: np.ndarray,
    grid_conf: np.ndarray,
    grid_com: np.ndarray,
    grid_ang: np.ndarray,
    grid_h: np.ndarray,
    grid_ar: np.ndarray,
    grid_valid: np.ndarray,
    max_gap: int = 5,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Linearly interpolates missing grid slots of length <= max_gap."""
    n = len(grid_valid)
    i = 0
    while i < n:
        if grid_valid[i]:
            i += 1
            continue
        start = i
        while i < n and not grid_valid[i]:
            i += 1
        end = i
        gap = end - start
        if start > 0 and end < n and gap <= max_gap:
            for k in range(gap):
                alpha = (k + 1) / float(gap + 1)
                idx = start + k
                grid_kpts[idx] = (1.0 - alpha) * grid_kpts[start - 1] + alpha * grid_kpts[end]
                grid_conf[idx] = 0.5 * ((1.0 - alpha) * grid_conf[start - 1] + alpha * grid_conf[end])
                grid_com[idx] = (1.0 - alpha) * grid_com[start - 1] + alpha * grid_com[end]
                grid_ang[idx] = (1.0 - alpha) * grid_ang[start - 1] + alpha * grid_ang[end]
                grid_h[idx] = (1.0 - alpha) * grid_h[start - 1] + alpha * grid_h[end]
                grid_ar[idx] = (1.0 - alpha) * grid_ar[start - 1] + alpha * grid_ar[end]
                grid_valid[idx] = True
    return grid_kpts, grid_conf, grid_com, grid_ang, grid_h, grid_ar, grid_valid


def resample_window_to_features(
    times: np.ndarray,
    kpts_xy: np.ndarray,
    kpts_conf: np.ndarray,
    com_xy: np.ndarray,
    spine_angles: np.ndarray,
    box_hs: np.ndarray,
    box_ars: np.ndarray,
    valid_mask: np.ndarray,
    t_end: float,
    h_baseline: Optional[float] = None,
) -> Tuple[np.ndarray, float]:
    """
    Resamples an observation stream onto 30 uniform timestamps ending at `t_end`
    at TARGET_FPS=15.0 Hz and returns `(seq_30x55, valid_ratio)`.
    """
    feats = np.zeros((WINDOW_LEN, FEATURE_DIM), dtype=np.float32)
    if len(times) == 0:
        return feats, 0.0

    valid_indices = np.where(valid_mask)[0]
    if len(valid_indices) == 0:
        return feats, 0.0

    valid_times = times[valid_indices]
    grid = np.array([t_end - (WINDOW_LEN - 1 - k) / TARGET_FPS for k in range(WINDOW_LEN)], dtype=np.float64)

    grid_kpts = np.zeros((WINDOW_LEN, 17, 2), dtype=np.float32)
    grid_conf = np.zeros((WINDOW_LEN, 17), dtype=np.float32)
    grid_com = np.zeros((WINDOW_LEN, 2), dtype=np.float32)
    grid_ang = np.full((WINDOW_LEN,), 90.0, dtype=np.float32)
    grid_h = np.full((WINDOW_LEN,), 100.0, dtype=np.float32)
    grid_ar = np.full((WINDOW_LEN,), 0.5, dtype=np.float32)
    grid_valid = np.zeros((WINDOW_LEN,), dtype=bool)

    for k, tg in enumerate(grid):
        pos = int(np.searchsorted(valid_times, tg))
        best_j = -1
        best_dt = 0.120001
        for cand_pos in (pos - 1, pos):
            if 0 <= cand_pos < len(valid_times):
                dt = abs(float(valid_times[cand_pos]) - float(tg))
                if dt <= best_dt:
                    best_dt = dt
                    best_j = int(valid_indices[cand_pos])
        if best_j >= 0:
            grid_kpts[k] = kpts_xy[best_j]
            grid_conf[k] = kpts_conf[best_j]
            grid_com[k] = com_xy[best_j]
            grid_ang[k] = spine_angles[best_j]
            grid_h[k] = box_hs[best_j]
            grid_ar[k] = box_ars[best_j]
            grid_valid[k] = True

    grid_kpts, grid_conf, grid_com, grid_ang, grid_h, grid_ar, grid_valid = _interp_grid_gaps(
        grid_kpts, grid_conf, grid_com, grid_ang, grid_h, grid_ar, grid_valid, max_gap=5
    )

    valid_ratio = float(np.mean(grid_valid))
    if not np.any(grid_valid):
        return feats, 0.0

    # Fill leading/trailing missing slots by nearest-edge replication so velocities stay smooth (0)
    v_slots = np.where(grid_valid)[0]
    first_v, last_v = int(v_slots[0]), int(v_slots[-1])
    for k in range(WINDOW_LEN):
        if not grid_valid[k]:
            ref = first_v if k < first_v else last_v
            if k > first_v and k < last_v:
                ref = int(v_slots[np.argmin(np.abs(v_slots - k))])
            grid_kpts[k] = grid_kpts[ref]
            grid_conf[k] = 0.0  # signal missing frame via zero conf
            grid_com[k] = grid_com[ref]
            grid_ang[k] = grid_ang[ref]
            grid_h[k] = grid_h[ref]
            grid_ar[k] = grid_ar[ref]

    if h_baseline is not None and h_baseline >= 50.0:
        scale_ref = float(h_baseline)
    else:
        scale_ref = float(max(np.percentile(grid_h[grid_valid], 90), 50.0))

    # Relative keypoint coordinates normalized by scale_ref
    rel_xy = (grid_kpts - grid_com[:, None, :]) / scale_ref
    rel_xy = np.clip(rel_xy, -3.0, 3.0)
    confs_clipped = np.clip(grid_conf, 0.0, 1.0)
    low_mask = confs_clipped < 0.20
    rel_xy[low_mask] = 0.0

    feats[:, 0:34] = rel_xy.reshape(WINDOW_LEN, 34)
    feats[:, 34:51] = confs_clipped

    # Step-to-step normalized CoM displacement
    dy = np.zeros((WINDOW_LEN,), dtype=np.float32)
    dx = np.zeros((WINDOW_LEN,), dtype=np.float32)
    dy[1:] = np.clip((grid_com[1:, 1] - grid_com[:-1, 1]) / scale_ref, -2.0, 2.0)
    dx[1:] = np.clip((grid_com[1:, 0] - grid_com[:-1, 0]) / scale_ref, -2.0, 2.0)

    feats[:, 51] = dy
    feats[:, 52] = dx
    feats[:, 53] = np.clip(grid_ang / 90.0, 0.0, 1.0)
    feats[:, 54] = np.log1p(np.clip(grid_ar, 0.0, 10.0))

    return feats.astype(np.float32), valid_ratio


def augment_sequence(seq: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """
    Applies physically plausible skeleton-domain augmentations on a (30, 55) window:
    1. Horizontal flip (p=0.5)
    2. Temporal speed warping 0.65x..1.45x (p=0.5)
    3. Gaussian coordinate jitter (p=0.5)
    4. Random contiguous keypoint occlusion dropout (p=0.35)
    5. Scale jitter 0.90..1.10 (p=0.4)
    """
    out = seq.copy().astype(np.float32)

    # 1. Horizontal flip
    if rng.random() < 0.5:
        rel_xy = out[:, 0:34].reshape(WINDOW_LEN, 17, 2)
        confs = out[:, 34:51].copy()
        rel_xy[:, :, 0] = -rel_xy[:, :, 0]
        for a, b in FLIP_PAIRS:
            rel_xy[:, [a, b], :] = rel_xy[:, [b, a], :]
            confs[:, [a, b]] = confs[:, [b, a]]
        out[:, 0:34] = rel_xy.reshape(WINDOW_LEN, 34)
        out[:, 34:51] = confs
        out[:, 52] = -out[:, 52]

    # 2. Time-warping (simulates slower falls and faster sits)
    if rng.random() < 0.5:
        speed = float(rng.uniform(0.65, 1.45))
        t_old = np.arange(WINDOW_LEN, dtype=np.float32)
        # Anchor at the final frame (index 29) and stretch/compress backwards
        t_src = (WINDOW_LEN - 1) - (WINDOW_LEN - 1 - t_old) * speed
        t_src = np.clip(t_src, 0.0, float(WINDOW_LEN - 1))
        warped = np.empty_like(out)
        for col in range(FEATURE_DIM):
            warped[:, col] = np.interp(t_src, t_old, out[:, col])
        warped[:, 51] = np.clip(warped[:, 51] * speed, -2.0, 2.0)
        warped[:, 52] = np.clip(warped[:, 52] * speed, -2.0, 2.0)
        out = warped

    # 3. Gaussian coordinate jitter on visible keypoints
    if rng.random() < 0.5:
        rel_xy = out[:, 0:34].reshape(WINDOW_LEN, 17, 2)
        vis = out[:, 34:51] >= 0.20
        noise = rng.normal(0.0, 0.015, size=rel_xy.shape).astype(np.float32)
        rel_xy[vis] = np.clip(rel_xy[vis] + noise[vis], -3.0, 3.0)
        out[:, 0:34] = rel_xy.reshape(WINDOW_LEN, 34)

    # 4. Random occlusion dropout
    if rng.random() < 0.35:
        n_drop_kpts = int(rng.integers(1, 4))
        drop_kpts = rng.choice(17, size=n_drop_kpts, replace=False)
        dur = int(rng.integers(3, 11))
        t0 = int(rng.integers(0, WINDOW_LEN - dur + 1))
        rel_xy = out[:, 0:34].reshape(WINDOW_LEN, 17, 2)
        confs = out[:, 34:51]
        rel_xy[t0:t0 + dur, drop_kpts, :] = 0.0
        confs[t0:t0 + dur, drop_kpts] = 0.0
        out[:, 0:34] = rel_xy.reshape(WINDOW_LEN, 34)
        out[:, 34:51] = confs

    # 5. Scale jitter
    if rng.random() < 0.4:
        s_jit = float(rng.uniform(0.90, 1.10))
        out[:, 0:34] = np.clip(out[:, 0:34] * s_jit, -3.0, 3.0)
        out[:, 51] = np.clip(out[:, 51] * s_jit, -2.0, 2.0)
        out[:, 52] = np.clip(out[:, 52] * s_jit, -2.0, 2.0)

    return out


class RollingPoseFeatureBuffer:
    """
    Lightweight per-track streaming buffer for real-time inference.
    Maintains causal standing-height baseline and produces (30, 55) feature
    tensors via the exact same `resample_window_to_features` routine.
    """

    def __init__(self, max_len: int = 180):
        self.times = deque(maxlen=max_len)
        self.kpts_xy = deque(maxlen=max_len)
        self.kpts_conf = deque(maxlen=max_len)
        self.com_xy = deque(maxlen=max_len)
        self.spine_angles = deque(maxlen=max_len)
        self.box_hs = deque(maxlen=max_len)
        self.box_ars = deque(maxlen=max_len)
        self.valid_mask = deque(maxlen=max_len)
        self.standing_heights = deque(maxlen=30)

    def copy_from(self, other: "RollingPoseFeatureBuffer") -> None:
        """Copies all rolling pose state from another buffer (e.g., on track ID handoff)."""
        for field in (
            "times",
            "kpts_xy",
            "kpts_conf",
            "com_xy",
            "spine_angles",
            "box_hs",
            "box_ars",
            "valid_mask",
            "standing_heights",
        ):
            dst = getattr(self, field)
            dst.clear()
            dst.extend(list(getattr(other, field)))

    def __len__(self) -> int:
        return len(self.times)

    def push(
        self,
        ts: float,
        kpts_17x3: Optional[np.ndarray],
        box_xyxy: Optional[np.ndarray] = None,
    ):
        obs = extract_pose_observation(kpts_17x3, box_xyxy)
        self.times.append(float(ts))
        self.kpts_xy.append(obs["kpts_xy"])
        self.kpts_conf.append(obs["kpts_conf"])
        self.com_xy.append(np.array([obs["com_x"], obs["com_y"]], dtype=np.float32))
        self.spine_angles.append(obs["spine_angle"])
        self.box_hs.append(obs["box_h"])
        self.box_ars.append(obs["box_ar"])
        self.valid_mask.append(obs["valid"])

        if obs["valid"] and obs["spine_angle"] > 60.0 and obs["box_ar"] < 1.0 and obs["box_h"] > 45.0:
            self.standing_heights.append(obs["box_h"])

    def get_h_baseline(self) -> Optional[float]:
        if len(self.standing_heights) >= 3:
            return float(np.median(self.standing_heights))
        return None

    def get_feature_window(self, t_end: Optional[float] = None) -> Tuple[np.ndarray, float]:
        if not self.times:
            return np.zeros((WINDOW_LEN, FEATURE_DIM), dtype=np.float32), 0.0
        end_ts = float(self.times[-1]) if t_end is None else float(t_end)
        return resample_window_to_features(
            times=np.asarray(self.times, dtype=np.float64),
            kpts_xy=np.asarray(self.kpts_xy, dtype=np.float32),
            kpts_conf=np.asarray(self.kpts_conf, dtype=np.float32),
            com_xy=np.asarray(self.com_xy, dtype=np.float32),
            spine_angles=np.asarray(self.spine_angles, dtype=np.float32),
            box_hs=np.asarray(self.box_hs, dtype=np.float32),
            box_ars=np.asarray(self.box_ars, dtype=np.float32),
            valid_mask=np.asarray(self.valid_mask, dtype=bool),
            t_end=end_ts,
            h_baseline=self.get_h_baseline(),
        )
