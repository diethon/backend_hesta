#!/usr/bin/env python3
"""
Unit & Behavioral Tests for HESTA Hybrid ML Fall Detection Pipeline
===================================================================
Covers:
1. Shared feature extractor shape, scale invariance, flip symmetry, and variable-FPS parity
2. ONNX export & OnnxFallClassifier runtime numerical parity
3. HybridFallDetectorEngine anti-phantom rejection, multi-person isolation, and graceful fallback
"""

import os
import sys
import tempfile
import unittest
import numpy as np

AI_HESTA_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ML_DIR = os.path.join(AI_HESTA_DIR, "ml")
for p in (AI_HESTA_DIR, ML_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from fall_detector import STATE_IDLE, STATE_CONFIRMED_FALL, STATE_STANDING, STATE_CONTROLLED_REST
from fall_detector_hybrid import HybridFallDetectorEngine
from ml.feature_extractor import (
    WINDOW_LEN,
    FEATURE_DIM,
    RollingPoseFeatureBuffer,
    extract_pose_observation,
    resample_window_to_features,
    augment_sequence,
)
from ml.models import build_model, export_to_onnx
from ml.classifier_inference import OnnxFallClassifier
from pose_detector import StandardPoseResult


def _synthetic_kpts(cx, cy, sx, sy, ay, kconf=0.9, spread=20.0):
    k = np.zeros((17, 3), dtype=np.float32)
    k[0] = [sx, sy - 30.0, kconf]
    k[1] = [sx - 5.0, sy - 35.0, kconf]
    k[2] = [sx + 5.0, sy - 35.0, kconf]
    k[3] = [sx - 10.0, sy - 32.0, kconf]
    k[4] = [sx + 10.0, sy - 32.0, kconf]
    k[5] = [sx - spread, sy, kconf]
    k[6] = [sx + spread, sy, kconf]
    k[7] = [sx - spread, (sy + cy) * 0.5, kconf]
    k[8] = [sx + spread, (sy + cy) * 0.5, kconf]
    k[9] = [sx - spread, cy, kconf]
    k[10] = [sx + spread, cy, kconf]
    k[11] = [cx - spread * 0.8, cy, kconf]
    k[12] = [cx + spread * 0.8, cy, kconf]
    k[13] = [cx - spread * 0.8, (cy + ay) * 0.5, kconf]
    k[14] = [cx + spread * 0.8, (cy + ay) * 0.5, kconf]
    k[15] = [cx - spread * 0.8, ay, kconf]
    k[16] = [cx + spread * 0.8, ay, kconf]
    return k


class _MockModel:
    def __init__(self):
        self.res = [StandardPoseResult(np.zeros((0, 5), np.float32), np.zeros((0, 17, 3), np.float32), (480, 640))]

    def __call__(self, frame, verbose=False, conf=None):
        return self.res


class TestFeatureExtractorAndModels(unittest.TestCase):
    def test_feature_shape_and_scale_invariance(self):
        buf1 = RollingPoseFeatureBuffer()
        buf2 = RollingPoseFeatureBuffer()
        for i in range(30):
            t = i / 15.0
            k1 = _synthetic_kpts(300.0, 260.0 + i * 2.0, 300.0, 180.0 + i * 2.0, 380.0)
            b1 = np.array([260.0, 140.0 + i * 2.0, 340.0, 390.0], dtype=np.float32)
            buf1.push(t, k1, b1)

            k2 = k1.copy()
            k2[:, :2] *= 2.0
            b2 = b1 * 2.0
            buf2.push(t, k2, b2)

        f1, vr1 = buf1.get_feature_window()
        f2, vr2 = buf2.get_feature_window()
        self.assertEqual(f1.shape, (WINDOW_LEN, FEATURE_DIM))
        self.assertGreater(vr1, 0.95)
        self.assertAlmostEqual(vr1, vr2, places=4)
        self.assertFalse(np.isnan(f1).any())
        self.assertLess(float(np.max(np.abs(f1 - f2))), 1e-4)

    def test_variable_fps_resampling_parity(self):
        # 30 FPS vs 15 FPS over identical linear motion
        def build_stream(fps):
            n = int(round(2.0 * fps)) + 1
            times, kxy, kc, com, ang, hs, ars, val = [], [], [], [], [], [], [], []
            for i in range(n):
                t = i / fps
                cy = 200.0 + 40.0 * t
                sy = 120.0 + 60.0 * t
                k = _synthetic_kpts(320.0, cy, 320.0 + 20.0 * t, sy, 360.0)
                box = np.array([280.0, sy - 30.0, 360.0 + 20.0 * t, 370.0], dtype=np.float32)
                obs = extract_pose_observation(k, box)
                times.append(t)
                kxy.append(obs["kpts_xy"])
                kc.append(obs["kpts_conf"])
                com.append([obs["com_x"], obs["com_y"]])
                ang.append(obs["spine_angle"])
                hs.append(obs["box_h"])
                ars.append(obs["box_ar"])
                val.append(obs["valid"])
            return resample_window_to_features(
                np.asarray(times), np.asarray(kxy), np.asarray(kc),
                np.asarray(com, np.float32), np.asarray(ang, np.float32),
                np.asarray(hs, np.float32), np.asarray(ars, np.float32),
                np.asarray(val, bool), t_end=2.0, h_baseline=250.0,
            )

        f30, _ = build_stream(30.0)
        f15, _ = build_stream(15.0)
        self.assertLess(float(np.mean(np.abs(f30 - f15))), 0.03)

    def test_augment_sequence_shape_and_finiteness(self):
        rng = np.random.default_rng(7)
        seq = np.zeros((WINDOW_LEN, FEATURE_DIM), dtype=np.float32)
        seq[:, 34:51] = 0.9
        seq[:, 53] = 0.8
        for _ in range(10):
            aug = augment_sequence(seq, rng)
            self.assertEqual(aug.shape, (WINDOW_LEN, FEATURE_DIM))
            self.assertTrue(np.isfinite(aug).all())

    def test_onnx_export_and_classifier_parity(self):
        import torch
        with tempfile.TemporaryDirectory() as tmp:
            for arch in ("mlp", "tcn1d", "bigru"):
                model = build_model(arch)
                onnx_p = os.path.join(tmp, f"{arch}.onnx")
                info = export_to_onnx(model, onnx_p)
                self.assertLess(info["max_abs_diff"], 1e-3)

                clf = OnnxFallClassifier(onnx_p, meta_path="")
                seq = np.random.default_rng(1).normal(0, 0.3, (WINDOW_LEN, FEATURE_DIM)).astype(np.float32)
                with torch.no_grad():
                    logit_pt = float(model(torch.from_numpy(seq).unsqueeze(0)).item())
                logit_ort = clf.predict_logit(seq)
                self.assertAlmostEqual(logit_pt, logit_ort, places=3)
                prob = clf.predict_proba(seq)
                self.assertGreaterEqual(prob, 0.0)
                self.assertLessEqual(prob, 1.0)


class TestHybridEngineBehavior(unittest.TestCase):
    def test_graceful_fallback_when_onnx_missing(self):
        eng = HybridFallDetectorEngine(
            classifier_onnx_path="E:/nonexistent_model_12345.onnx",
            enable_mqtt=False,
        )
        self.assertFalse(eng.use_ml)
        mock = _MockModel()
        eng.model = mock
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        _, status = eng.process_frame(frame, now_ts=100.0)
        self.assertEqual(status["state"], STATE_IDLE)

    def test_hybrid_phantom_rejection_and_multiperson_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Build deterministic ONNX model whose output fires strongly when horizontal/low
            onnx_p = os.path.join(tmp, "dummy_tcn.onnx")
            model = build_model("tcn1d")
            export_to_onnx(model, onnx_p)

            eng = HybridFallDetectorEngine(
                classifier_onnx_path=onnx_p,
                classifier_meta_path="",
                enable_mqtt=False,
                threshold_override=0.5,
            )
            mock = _MockModel()
            eng.model = mock
            frame = np.zeros((480, 640, 3), dtype=np.uint8)

            # 1. Static low-keypoint curtain phantom -> rejected
            curtain_k = _synthetic_kpts(100.0, 250.0, 100.0, 150.0, 400.0, kconf=0.20)
            curtain_k[11, 2] = 0.5
            curtain_k[12, 2] = 0.45
            mock.res = [StandardPoseResult(
                np.array([[20, 20, 180, 460, 0.7]], dtype=np.float32),
                curtain_k[np.newaxis, :, :],
                (480, 640),
            )]
            for i in range(25):
                _, st = eng.process_frame(frame, now_ts=10.0 + i * 0.05)
                self.assertEqual(st["state"], STATE_IDLE)
                self.assertEqual(st["people_count"], 0)

            # 2. Override ONNX classifier predict_proba to simulate clear fall trigger for horizontal person
            eng.reset(now_ts=100.0)
            eng.ml_classifier.predict_proba = lambda seq: 0.96 if float(np.mean(seq[-5:, 53])) < 0.5 else 0.05

            t = 100.0
            # Stand upright for 1s
            k_up = _synthetic_kpts(320.0, 240.0, 320.0, 150.0, 380.0, kconf=0.9)
            b_up = np.array([280, 100, 360, 400, 0.9], dtype=np.float32)
            for _ in range(15):
                mock.res = [StandardPoseResult(b_up[np.newaxis, :], k_up[np.newaxis, :, :], (480, 640))]
                _, st = eng.process_frame(frame, now_ts=t)
                t += 1.0 / 15.0
            self.assertEqual(st["state"], STATE_STANDING)

            # Collapse onto floor + lie motionless for 4.2s while upright bystander stands on left
            k_fall = _synthetic_kpts(320.0, 380.0, 260.0, 375.0, 410.0, kconf=0.85, spread=30.0)
            b_fall = np.array([220, 340, 420, 425, 0.8], dtype=np.float32)
            k_bys = _synthetic_kpts(80.0, 240.0, 80.0, 150.0, 380.0, kconf=0.9)
            b_bys = np.array([45, 100, 115, 400, 0.9], dtype=np.float32)

            for _ in range(65):
                mock.res = [StandardPoseResult(
                    np.vstack([b_fall, b_bys]),
                    np.stack([k_fall, k_bys], axis=0),
                    (480, 640),
                )]
                _, st = eng.process_frame(frame, now_ts=t)
                t += 1.0 / 15.0

            self.assertEqual(st["state"], STATE_CONFIRMED_FALL)
            self.assertTrue(st["alert"])

    def test_rate_limiting_and_static_lying_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            onnx_p = os.path.join(tmp, "dummy_tcn.onnx")
            export_to_onnx(build_model("tcn1d"), onnx_p)

            eng = HybridFallDetectorEngine(
                classifier_onnx_path=onnx_p,
                classifier_meta_path="",
                enable_mqtt=False,
                threshold_override=0.5,
            )
            mock = _MockModel()
            eng.model = mock
            frame = np.zeros((480, 640, 3), dtype=np.uint8)

            call_counter = {"n": 0}

            def always_high(seq):
                call_counter["n"] += 1
                return 0.96

            eng.ml_classifier.predict_proba = always_high

            # Person is ALREADY lying completely motionless horizontally (ankle_y == com_y) -> no transition -> never triggers fall
            k_lie = _synthetic_kpts(320.0, 380.0, 240.0, 375.0, 380.0, kconf=0.90, spread=25.0)
            b_lie = np.array([200, 340, 420, 415, 0.85], dtype=np.float32)
            mock.res = [StandardPoseResult(b_lie[np.newaxis, :], k_lie[np.newaxis, :, :], (480, 640))]

            t = 500.0
            # Feed 150 frames @ 30 FPS (5.0 seconds)
            for _ in range(150):
                _, st = eng.process_frame(frame, now_ts=t)
                t += 1.0 / 30.0
                self.assertNotEqual(st["state"], STATE_CONFIRMED_FALL)
                self.assertFalse(st["alert"])

            self.assertEqual(st["state"], STATE_CONTROLLED_REST)
            # At 30 FPS over 5.0s with ~0.5s buffer warmup and 0.133s eval cadence, ONNX calls must be <= 38 (not 143!)
            self.assertLessEqual(call_counter["n"], 40)


if __name__ == "__main__":
    unittest.main(verbosity=2)
