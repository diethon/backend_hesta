#!/usr/bin/env python3
"""
HESTA Smart Home - Hybrid ML Fall Detection Engine (YOLOv8-Pose + ONNX Classifier)
==================================================================================
Standalone hybrid engine combining:
1. Pretrained PoseDetector (yolov8n-pose.pt / yolov8n-pose.rknn on RK3588 NPU)
2. Per-person CentroidTracker + Anti-Phantom gate (from fall_detector.py)
3. Self-trained ONNX Temporal Classifier (`ml/artifacts/fall_classifier.onnx`)
   operating on scale- & FPS-normalized (30, 55) pose windows
4. Safety FSM (3.5s/6.0s stillness confirmation, upright recovery debounce,
   occlusion retention, 10s cooldown, MQTT QoS 1 + ESP32 siren alerts)

Leaves `fall_detector.py` (Pose + Rule) 100% untouched for side-by-side A/B evaluation.
"""

import os
import sys
import math
import time
import argparse
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np

AI_HESTA_DIR = os.path.abspath(os.path.dirname(__file__))
ML_DIR = os.path.join(AI_HESTA_DIR, "ml")
for p in (AI_HESTA_DIR, ML_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import config
from rtsp_stream_manager import RTSPStreamManager
from fall_detector import (
    FallDetectorEngine,
    KinematicTracker,
    STATE_IDLE,
    STATE_STANDING,
    STATE_SITTING,
    STATE_BENDING,
    STATE_CONTROLLED_REST,
    STATE_UNRESPONSIVE,
    STATE_CONFIRMED_FALL,
    STATE_SEVERITY,
)
from ml.feature_extractor import RollingPoseFeatureBuffer
from ml.classifier_inference import (
    OnnxFallClassifier,
    DEFAULT_ONNX_PATH,
    DEFAULT_META_PATH,
)


ML_EVAL_INTERVAL_SEC = 0.133


def _has_descent(buf: RollingPoseFeatureBuffer, track_start: float) -> bool:
    """Check actual body movement before arming either fall confirmation path."""
    end = buf.times[-1]
    # The classifier may reuse a previous track's pose window after an ID
    # change. Do not treat that handoff as a sudden physical displacement.
    start = max(track_start, end - 4.0)
    times = np.asarray(buf.times)
    conf = np.asarray(buf.kpts_conf)
    reliable = (conf[:, 11:13].max(axis=1) > 0.35) & (conf[:, 5:7].max(axis=1) > 0.35)
    valid = reliable & (times >= start)
    recent = valid & (times >= end - 2.0)
    count = int(recent.sum())
    if count < 2:
        return False

    xy = np.asarray(buf.com_xy)
    if count < 5:
        # With sparse detections require a large drop. After a handoff, only
        # use a descent completed within the old track before the ID changed.
        if valid.sum() < 6:
            valid = reliable & (times < track_start) & (times >= end - 2.0)
        if valid.sum() < 6:
            return False
        recent = valid

    scale = max(60.0, float(np.percentile(np.asarray(buf.box_hs)[valid], 90)))
    hip_xy = xy[recent]
    # Use the start and end of the trajectory as well as its percentiles:
    # at high FPS the initial posture can be a small fraction of the window.
    delta = (np.median(hip_xy[-3:], axis=0) - np.median(hip_xy[:3], axis=0)) / scale
    if delta[1] >= 0.2:
        return True
    if count < 5:
        return False

    points = np.asarray(buf.kpts_xy)[recent]
    visible = conf[recent] > 0.35
    shoulders = np.sum(points[:, 5:7, 1] * visible[:, 5:7], axis=1) / visible[:, 5:7].sum(axis=1)
    # A short median filters isolated keypoint jumps. Shoulders can drop
    # significantly during a slow fall even when the hips are foreshortened.
    torso = np.column_stack((hip_xy[:, 1], shoulders))
    hip_drop, shoulder_drop = (
        np.median(torso[-3:], axis=0) - np.percentile(torso[:-3], 15, axis=0)
    ) / scale
    if hip_drop >= 0.12 or (hip_drop >= 0.03 and shoulder_drop >= 0.4):
        return True

    # A fall from a chair can move mostly sideways in the camera plane.
    if abs(delta[0]) >= 0.2 and shoulder_drop >= 0.15:
        return True

    # Distinguish a forward slump with legs below the hips from reclining.
    knees = np.where(visible[-3:, 13:15], points[-3:, 13:15, 1], -np.inf)
    leg_depth = np.median(knees.max(axis=1) - hip_xy[-3:, 1]) / scale
    was_upright = np.percentile(hip_xy[:, 1] - shoulders, 90) >= 0.2 * scale
    # Disregard small shifts of the pelvis due to keypoint jitter.
    return bool(
        was_upright and shoulder_drop >= 0.03
        and (leg_depth >= 0.25 or (leg_depth >= 0.10 and hip_drop >= 0.03))
    )


def _depth_fall_baseline(buf: RollingPoseFeatureBuffer, track_start: float) -> Optional[float]:
    """Return prior box height for a collapse along the viewing axis.

    These are relative changes in the image plane, not metric depth.
    A person moving away also gets smaller, but their shoulders and knees
    do not converge while the shoulders descend and the hips stay level.
    """
    end = buf.times[-1]
    times = np.asarray(buf.times)
    conf = np.asarray(buf.kpts_conf)
    valid = (
        (times >= max(track_start, end - 4.5))
        & (conf[:, 5:7].max(axis=1) > 0.35)
        & (conf[:, 11:13].max(axis=1) > 0.35)
    )
    # Ignore inherited poses and never infer motion across a tracking gap.
    indices = np.flatnonzero(valid)
    gaps = np.flatnonzero(np.diff(times[indices]) > 0.35)
    if len(gaps):
        valid[:indices[gaps[-1] + 1]] = False
    angles = np.asarray(buf.spine_angles)
    upright = valid & (times <= end - 0.65) & (angles >= 60)
    low = valid & (times >= end - 0.45) & (conf[:, 13:15].max(axis=1) > 0.35)
    if (upright.sum() < 3 or low.sum() < 3 or not low[-1]
            or np.ptp(times[upright]) < 0.3 or np.ptp(times[low]) < 0.25):
        return None

    heights = np.asarray(buf.box_hs)
    scale = float(np.median(heights[upright]))
    if scale < 60 or np.median(heights[low]) > 0.60 * scale:
        return None
    if np.median(angles[low]) > 52 or np.ptp(heights[low]) > 0.10 * scale:
        return None

    points = np.asarray(buf.kpts_xy)
    hips = np.asarray(buf.com_xy)[:, 1]

    def joint_y(first, mask):
        visible = conf[mask, first:first + 2] > 0.35
        return (points[mask, first:first + 2, 1] * visible).sum(axis=1) / visible.sum(axis=1)

    shoulders = joint_y(5, low)
    knee_gap = np.median(joint_y(13, low) - hips[low]) / scale
    if not 0.06 <= knee_gap <= 0.23:
        return None
    if abs(np.median(hips[low]) - np.median(hips[upright])) > 0.20 * scale:
        return None
    shoulder_drop = np.median(shoulders) - np.median(joint_y(5, upright))
    if shoulder_drop < 0.20 * scale or np.median(hips[low] - shoulders) > 0.21 * scale:
        return None
    return scale


class HybridFallDetectorEngine(FallDetectorEngine):
    """
    Hybrid Pose + Self-Trained Temporal Classifier + Safety FSM engine.
    Falls back gracefully to base rule-based logic if ONNX artifacts are absent.
    """

    def __init__(
        self,
        model_path: str = config.YOLO_MODEL_PATH,
        classifier_onnx_path: str = DEFAULT_ONNX_PATH,
        classifier_meta_path: str = DEFAULT_META_PATH,
        mqtt_host: str = config.MQTT_HOST,
        mqtt_port: int = config.MQTT_PORT,
        device_id: str = config.DEVICE_ID,
        enable_mqtt: bool = True,
        threshold_override: Optional[float] = None,
    ):
        super().__init__(
            model_path=model_path,
            mqtt_host=mqtt_host,
            mqtt_port=mqtt_port,
            device_id=device_id,
            enable_mqtt=enable_mqtt,
        )
        self.pose_buffers: Dict[int, RollingPoseFeatureBuffer] = {}
        self.ml_ema_map: Dict[int, float] = {}
        self.ml_consec_map: Dict[int, int] = {}
        self.ml_last_prob_map: Dict[int, float] = {}
        self.ml_last_eval_ts: Dict[int, float] = {}
        self.ml_has_transition_map: Dict[int, bool] = {}
        self._recently_pruned_buffers: list = []
        self.ema_alpha = 0.45

        self.ml_classifier: Optional[OnnxFallClassifier] = None
        self.use_ml = False
        self.tau_enter = 0.50

        if os.path.isfile(classifier_onnx_path):
            try:
                self.ml_classifier = OnnxFallClassifier(
                    onnx_path=classifier_onnx_path,
                    meta_path=classifier_meta_path,
                    # The small TCN runs intermittently. Avoid a spinning ONNX worker between windows.
                    num_threads=1,
                )
                self.use_ml = True
                self.ema_alpha = float(self.ml_classifier.meta.get("ema_alpha", 0.45))
                meta_tau = self.ml_classifier.meta.get("fsm_threshold", self.ml_classifier.threshold)
                self.tau_enter = float(
                    threshold_override if threshold_override is not None else meta_tau
                )
                print(
                    f"[HESTA Hybrid] Loaded ONNX classifier ({self.ml_classifier.arch}, "
                    f"tau={self.tau_enter:.2f}) from {os.path.basename(classifier_onnx_path)}"
                )
            except Exception as e:
                print(f"[HESTA Hybrid] Warning: Could not load ONNX classifier ({e}). Falling back to rule-based.")
        else:
            print(f"[HESTA Hybrid] Warning: ONNX model not found at {classifier_onnx_path}. Using rule-based fallback.")

    def reset(self, now_ts: Optional[float] = None):
        super().reset(now_ts=now_ts)
        self.pose_buffers.clear()
        self.ml_ema_map.clear()
        self.ml_consec_map.clear()
        self.ml_last_prob_map.clear()
        self.ml_last_eval_ts.clear()
        self.ml_has_transition_map.clear()
        self._recently_pruned_buffers.clear()

    def dismiss(self):
        super().dismiss()
        self.pose_buffers.clear()
        self.ml_ema_map.clear()
        self.ml_consec_map.clear()
        self.ml_last_prob_map.clear()
        self.ml_last_eval_ts.clear()
        self.ml_has_transition_map.clear()
        self._recently_pruned_buffers.clear()

    def _prune_stale_ml_state(self):
        stale = [pid for pid in self.pose_buffers.keys() if pid not in self.trackers]
        for pid in stale:
            old_buf = self.pose_buffers.pop(pid, None)
            if old_buf is not None and len(old_buf) >= 3:
                self._recently_pruned_buffers.append((
                    float(old_buf.times[-1]),
                    float(old_buf.com_xy[-1][0]),
                    float(old_buf.com_xy[-1][1]),
                    old_buf,
                ))
            self.ml_ema_map.pop(pid, None)
            self.ml_consec_map.pop(pid, None)
            self.ml_last_prob_map.pop(pid, None)
            self.ml_last_eval_ts.pop(pid, None)
            self.ml_has_transition_map.pop(pid, None)
        if len(self._recently_pruned_buffers) > 8:
            self._recently_pruned_buffers = self._recently_pruned_buffers[-8:]

    def _evaluate_track(
        self,
        p_id: int,
        trk: KinematicTracker,
        parsed: Dict[str, Any],
        metrics: Dict[str, Any],
        now_ts: float,
        zone_name: str,
    ):
        # Prune expired recently-pruned buffers
        self._recently_pruned_buffers = [
            item for item in self._recently_pruned_buffers if (now_ts - item[0]) <= 1.0
        ]

        # Update rolling pose buffer regardless of ML availability
        buf = self.pose_buffers.get(p_id)
        if buf is None:
            buf = RollingPoseFeatureBuffer(max_len=180)
            cx_cur = float(parsed["com_x"])
            cy_cur = float(parsed["com_y"])
            best_dist = 200.0
            best_old_buf = None
            for old_pid, old_buf in self.pose_buffers.items():
                if old_pid < p_id and len(old_buf) >= 3:
                    old_trk = self.trackers.get(old_pid)
                    if old_trk is None or old_trk.last_update_ts < now_ts - 1e-4:
                        dt = now_ts - float(old_buf.times[-1])
                        if 0.005 < dt <= 0.85:
                            dist = math.hypot(
                                cx_cur - float(old_buf.com_xy[-1][0]),
                                cy_cur - float(old_buf.com_xy[-1][1]),
                            )
                            if dist < best_dist:
                                best_dist = dist
                                best_old_buf = old_buf
            for old_ts, ox, oy, old_buf in self._recently_pruned_buffers:
                dt = now_ts - old_ts
                if 0.005 < dt <= 0.85:
                    dist = math.hypot(cx_cur - ox, cy_cur - oy)
                    if dist < best_dist:
                        best_dist = dist
                        best_old_buf = old_buf
            if best_old_buf is not None:
                buf.copy_from(best_old_buf)
            self.pose_buffers[p_id] = buf

        raw_kpts = parsed.get("raw_kpts")
        raw_confs = parsed.get("raw_confs")
        if raw_kpts is not None and raw_confs is not None:
            kpts_17x3 = np.column_stack([raw_kpts, raw_confs]).astype(np.float32)
        else:
            kpts_17x3 = None
        box_xyxy = np.asarray(parsed["box_xyxy"], dtype=np.float32) if parsed.get("box_xyxy") is not None else None
        buf.push(now_ts, kpts_17x3, box_xyxy)

        if not self.use_ml or self.ml_classifier is None:
            metrics["ml_prob"] = 0.0
            return super()._evaluate_track(p_id, trk, parsed, metrics, now_ts, zone_name)

        # Rate-limit ONNX temporal evaluation to match validation cadence (~7.5 Hz / 0.133s)
        raw_prob = self.ml_last_prob_map.get(p_id, 0.0)
        ema_prob = self.ml_ema_map.get(p_id, 0.0)
        consec = self.ml_consec_map.get(p_id, 0)
        has_transition = self.ml_has_transition_map.get(p_id, False)

        last_eval = self.ml_last_eval_ts.get(p_id)
        should_eval = (len(buf) >= 5) and (last_eval is None or (now_ts - last_eval) >= 0.130)

        if should_eval:
            self.ml_last_eval_ts[p_id] = now_ts
            seq_30x55, valid_ratio = buf.get_feature_window(t_end=now_ts)
            if valid_ratio >= 0.40:
                raw_prob = self.ml_classifier.predict_proba(seq_30x55)
                if p_id not in self.ml_ema_map:
                    ema_prob = raw_prob
                else:
                    ema_prob = self.ema_alpha * raw_prob + (1.0 - self.ema_alpha) * ema_prob
                consec = (consec + 1) if (ema_prob >= self.tau_enter) else 0

                win_max_dy = float(np.max(seq_30x55[:, 51]))
                win_net_dy = float(np.sum(seq_30x55[:, 51]))
                win_ang_drop = float((np.max(seq_30x55[:20, 53]) - np.min(seq_30x55[10:, 53])) * 90.0)
                has_transition = (win_max_dy >= 0.025) or (win_net_dy >= 0.06) or (win_ang_drop >= 10.0)
            else:
                ema_prob = 0.85 * ema_prob
                consec = 0
                has_transition = False

            self.ml_ema_map[p_id] = float(ema_prob)
            self.ml_consec_map[p_id] = int(consec)
            self.ml_last_prob_map[p_id] = float(raw_prob)
            self.ml_has_transition_map[p_id] = bool(has_transition)

        metrics["ml_prob"] = round(float(ema_prob), 3)

        # Geometric / baseline posture signals (for recovery & safety FSM)
        com_y = parsed["com_y"]
        ankle_y = parsed["ankle_y"]
        knee_y = parsed.get("knee_y")
        spine_angle = parsed["spine_angle"]
        height_px = parsed["height_px"]
        aspect_ratio = parsed.get("aspect_ratio", 0.5)
        box_ar = parsed.get("box_ar", aspect_ratio)
        h_baseline = trk.get_baseline_height(height_px)
        v_norm = metrics["v_norm"]
        motion_energy = metrics["motion_energy"]

        if parsed.get("box_xyxy") is not None:
            trk.last_bbox = parsed["box_xyxy"]

        if spine_angle > 58.0 and height_px > 0.52 * h_baseline and aspect_ratio < 1.05:
            trk.up_frames += 1
            if trk.up_frames >= 3:
                trk.ever_upright = True

        if spine_angle > 65.0 and aspect_ratio < 1.05 and abs(v_norm) < 0.45 and parsed.get("frame_reliable", True):
            trk.stable_upright_frames += 1
            if trk.stable_upright_frames >= 3:
                trk.upright_anchor_ts = now_ts
        else:
            trk.stable_upright_frames = 0

        is_bending_posture = False
        if ankle_y is not None:
            if (ankle_y - com_y) > (0.28 * h_baseline):
                is_bending_posture = True
        elif knee_y is not None:
            if (knee_y - com_y) > (0.14 * h_baseline):
                is_bending_posture = True
        elif box_ar < 1.15 and (parsed.get("max_y", com_y) - com_y) > (0.28 * h_baseline):
            is_bending_posture = True

        is_floor_lying = (
            (aspect_ratio >= 1.20 and height_px < 0.50 * h_baseline)
            or (aspect_ratio >= 1.32 and box_ar >= 1.22)
        )
        is_horizontal = (
            (spine_angle <= 35.0)
            or (spine_angle <= 58.0 and is_floor_lying)
            or (aspect_ratio >= 1.40 and box_ar >= 1.30)
        )
        trk.last_seen_upright = (spine_angle > 65.0 and aspect_ratio < 1.05 and len(trk.history) >= 3)

        # Hybrid ML Fall Trigger + Non-Upright Posture + Dynamic Transition Safety Check
        is_not_upright = (
            (spine_angle <= 65.0)
            or (aspect_ratio >= 1.10)
            or (box_ar >= 1.10)
            or (height_px < 0.65 * h_baseline)
        )
        ml_trigger = (consec >= 2) or (
            raw_prob >= 0.95
            and ema_prob >= max(0.45, self.tau_enter - 0.15)
            and is_horizontal
        )
        # Gate entry before setting impact_ts. Both the visible and occluded
        # confirmation paths use that timestamp, even after the ML score decays.
        ml_fall_trigger = bool(
            trk.impact_ts is None and ml_trigger and is_not_upright and has_transition
            and _has_descent(buf, trk.created_ts)
        )
        # A depth-only hypothesis requires continued visible evidence. Keep
        # the original TCN score separate from the geometric decision.
        depth_height = trk.last_metrics.get("depth_baseline_px") if trk.impact_ts is not None else None
        if depth_height is not None and not trk.fall_confirmed:
            if (len(buf) < 2 or now_ts - buf.times[-2] > 0.35
                    or buf.box_hs[-1] > 0.75 * depth_height or spine_angle > 60
                    or now_ts - trk.impact_ts > 6.0 or not parsed.get("pose_conf_high", False)):
                trk.impact_ts = trk.impact_com_y = None
                trk.upright_recovery_frames = 0
                depth_height = None
        elif (trk.impact_ts is None and not ml_fall_trigger and should_eval
              and parsed.get("pose_conf_high", False)
              and 35 < spine_angle <= 52 and motion_energy < 0.06):
            depth_height = _depth_fall_baseline(buf, trk.created_ts)
        hybrid_fall_trigger = ml_fall_trigger or (trk.impact_ts is None and depth_height is not None)
        if depth_height is not None:
            metrics["depth_baseline_px"] = depth_height

        # Upright recovery check (identical safety guarantees to base engine)
        has_standing_baseline = len(trk.standing_height_samples) >= 3
        com_rose_ok = True
        if trk.impact_com_y is not None:
            standing_com = float(np.median(trk.standing_com_ys)) if len(trk.standing_com_ys) >= 3 else None
            rose_from_imp = com_y < (trk.impact_com_y - 0.12 * h_baseline)
            back_near_stand = (standing_com is not None and com_y < standing_com + 0.28 * h_baseline)
            com_rose_ok = rose_from_imp or back_near_stand

        height_upright_ok = (height_px > 0.50 * h_baseline) if has_standing_baseline else (spine_angle > 68.0 and aspect_ratio < 0.80)
        is_truly_upright = (
            (spine_angle > 55.0)
            and (aspect_ratio < 1.05)
            and (box_ar < 1.05)
            and height_upright_ok
            and com_rose_ok
        )

        if trk.impact_ts is not None:
            if is_truly_upright and parsed.get("pose_conf_high", False):
                trk.upright_recovery_frames += 1
            else:
                trk.upright_recovery_frames = 0

            if trk.upright_recovery_frames >= 6:
                trk.impact_ts = None
                trk.impact_com_y = None
                trk.impact_from_squat = False
                trk.fall_confirmed = False
                trk.incident_type = "NONE"
                trk.upright_recovery_frames = 0
                self.ml_consec_map[p_id] = 0

        is_bending = (
            trk.impact_ts is None
            and is_horizontal
            and is_bending_posture
            and v_norm < 1.3
            and not metrics["has_impact"]
            and not hybrid_fall_trigger
        )

        # Per-track Safety FSM transitions
        if trk.impact_ts is not None:
            trk.bending_start_ts = None
            self.bending_start_map.pop(p_id, None)
            time_since_impact = now_ts - trk.impact_ts

            is_mature_tracker = len(trk.history) >= 6 and (has_standing_baseline or trk.ever_upright)
            if is_mature_tracker and is_truly_upright and motion_energy > 0.45 and time_since_impact > 1.5:
                trk.impact_ts = None
                trk.impact_com_y = None
                trk.fall_confirmed = False
                trk.incident_type = "NONE"
                trk.upright_recovery_frames = 0
                trk.state = STATE_CONTROLLED_REST
            else:
                actively_rising = (
                    trk.upright_recovery_frames > 0
                    or (spine_angle > 45.0 and aspect_ratio < 1.05 and box_ar < 1.05 and com_rose_ok)
                )
                if depth_height is not None:
                    # A diagonal torso alone is not a recovery in this view.
                    is_confirmed = (
                        time_since_impact >= 3.5 and spine_angle <= 52
                        and motion_energy < 0.06 and buf.box_hs[-1] <= 0.65 * depth_height
                    )
                else:
                    is_confirmed = (
                        not actively_rising
                        and ((time_since_impact >= 3.5 and motion_energy < 0.38) or (time_since_impact >= 6.0))
                    )
                if is_confirmed:
                    trk.state = STATE_CONFIRMED_FALL
                    trk.incident_type = "ACCIDENTAL_FALL"
                    if not trk.fall_confirmed and (now_ts - trk.last_alert_ts > 10.0):
                        conf_score = round(max(0.85, min(0.99, float(ema_prob))), 2)
                        if depth_height is not None:
                            conf_score = float(ema_prob)
                        self.publish_event("FALL_DETECTED", "ACCIDENTAL_FALL", conf_score, metrics, zone_name, now_ts=now_ts)
                        trk.fall_confirmed = True
                        trk.last_alert_ts = now_ts
                        self.last_alert_ts = now_ts
                elif not trk.fall_confirmed:
                    trk.state = STATE_UNRESPONSIVE
                else:
                    trk.state = STATE_CONFIRMED_FALL

        elif hybrid_fall_trigger:
            trk.bending_start_ts = None
            self.bending_start_map.pop(p_id, None)
            trk.impact_ts = now_ts
            trk.impact_com_y = com_y
            trk.impact_from_squat = False
            trk.upright_recovery_frames = 0
            trk.state = STATE_UNRESPONSIVE

        elif not is_horizontal:
            trk.state = STATE_STANDING if spine_angle > 65.0 else STATE_SITTING
            trk.fall_confirmed = False
            trk.incident_type = "NONE"
            trk.impact_ts = None
            trk.impact_com_y = None
            trk.bending_start_ts = None
            self.bending_start_map.pop(p_id, None)

        elif is_bending:
            trk.last_bending_ts = now_ts
            if trk.bending_start_ts is None:
                trk.bending_start_ts = now_ts
            self.bending_start_map[p_id] = trk.bending_start_ts
            bending_dur = now_ts - trk.bending_start_ts

            if trk.ever_upright and ((bending_dur > 5.0 and motion_energy < 0.12) or (bending_dur > 8.0)):
                trk.state = STATE_CONFIRMED_FALL
                trk.incident_type = "HEAD_SLUMP_SUSPECTED"
                if not trk.fall_confirmed and (now_ts - trk.last_alert_ts > 10.0):
                    self.publish_event("FALL_DETECTED", "HEAD_SLUMP_SUSPECTED", 0.93, metrics, zone_name, now_ts=now_ts)
                    trk.fall_confirmed = True
                    trk.last_alert_ts = now_ts
                    self.last_alert_ts = now_ts
            else:
                trk.state = STATE_BENDING
                trk.fall_confirmed = False
                trk.incident_type = "NONE"
                trk.impact_ts = None

        else:
            trk.bending_start_ts = None
            self.bending_start_map.pop(p_id, None)
            trk.state = STATE_CONTROLLED_REST
            trk.impact_ts = None
            trk.impact_com_y = None
            trk.impact_from_squat = False

        trk.last_metrics = dict(metrics)

    def _aggregate_engine_state(self, status_info: Dict[str, Any], now_ts: Optional[float] = None):
        super()._aggregate_engine_state(status_info, now_ts=now_ts)
        ts = time.time() if now_ts is None else float(now_ts)
        active_humans = [
            trk for trk in self.trackers.values()
            if trk.ever_valid_human and (trk.impact_ts is not None or (ts - trk.last_update_ts) <= 1.5)
        ]
        if active_humans:
            primary_trk = max(
                active_humans,
                key=lambda t: (
                    STATE_SEVERITY.get(t.state, 0),
                    1 if t.fall_confirmed else 0,
                    t.last_update_ts,
                ),
            )
            status_info["ml_prob"] = primary_trk.last_metrics.get("ml_prob", 0.0)
            status_info["depth_fall"] = (
                primary_trk.impact_ts is not None and "depth_baseline_px" in primary_trk.last_metrics
            )
        else:
            status_info["ml_prob"] = 0.0
            status_info["depth_fall"] = False

    def process_frame(self, frame: np.ndarray, now_ts: Optional[float] = None) -> Tuple[np.ndarray, Dict[str, Any]]:
        out_frame, status_info = super().process_frame(frame, now_ts=now_ts)
        self._prune_stale_ml_state()
        return out_frame, status_info


def main():
    parser = argparse.ArgumentParser(description="HESTA Edge AI Hybrid ML Fall Detection Engine")
    parser.add_argument("--source", type=str, default="auto", help="Webcam index (0), RTSP URL, or 'auto'")
    parser.add_argument("--model", type=str, default=config.YOLO_MODEL_PATH, help="YOLOv8-pose model weights")
    parser.add_argument("--classifier", type=str, default=DEFAULT_ONNX_PATH, help="ONNX fall classifier path")
    parser.add_argument("--mqtt-host", type=str, default=config.MQTT_HOST, help="MQTT Broker Host")
    parser.add_argument("--mqtt-port", type=int, default=config.MQTT_PORT, help="MQTT Broker Port")
    parser.add_argument("--no-gui", action="store_true", help="Run in headless mode without OpenCV GUI")
    args = parser.parse_args()

    if args.source == "auto":
        source = config.RTSP_URL if config.CAMERA_MODE == "IP_CAMERA" else config.WEBCAM_INDEX
    else:
        source = int(args.source) if args.source.isdigit() else args.source

    engine = HybridFallDetectorEngine(
        model_path=args.model,
        classifier_onnx_path=args.classifier,
        mqtt_host=args.mqtt_host,
        mqtt_port=args.mqtt_port,
        enable_mqtt=True,
    )

    stream_mgr = RTSPStreamManager(
        source=source,
        name="MainStreamHybrid",
        health_callback=engine.publish_camera_health,
    ).start()

    if not args.no_gui:
        cv2.namedWindow("HESTA Hybrid ML Fall Detection", cv2.WINDOW_NORMAL)

    prev_time = time.time()
    try:
        while True:
            is_live, frame = stream_mgr.read()
            if frame is None:
                time.sleep(0.02)
                continue
            if is_live:
                processed_frame, status = engine.process_frame(frame)
                cv2.putText(
                    processed_frame,
                    f"ML P(fall): {status.get('ml_prob', 0.0):.2f} | {status.get('state')}",
                    (15, 30),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    (0, 255, 255),
                    2,
                )
            else:
                processed_frame = frame

            curr_time = time.time()
            fps = 1.0 / max(curr_time - prev_time, 0.001)
            prev_time = curr_time
            cv2.putText(
                processed_frame,
                f"FPS: {fps:.1f}",
                (processed_frame.shape[1] - 120, 30),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (0, 255, 0),
                2,
            )
            if not args.no_gui:
                cv2.imshow("HESTA Hybrid ML Fall Detection", processed_frame)
                if (cv2.waitKey(1) & 0xFF) == ord("q"):
                    break
    finally:
        stream_mgr.stop()
        if not args.no_gui:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
