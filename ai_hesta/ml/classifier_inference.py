#!/usr/bin/env python3
"""
HESTA Fall Detection - Lightweight ONNX Runtime Fall Classifier
===============================================================
CPU-efficient temporal fall classifier wrapper using `onnxruntime`
(`intra_op_num_threads=2`), compatible with both Windows x86 and Orange Pi 5 Plus (aarch64).
"""

import json
import math
import os
from typing import Any, Dict, Optional

import numpy as np
import onnxruntime as ort


ML_DIR = os.path.abspath(os.path.dirname(__file__))
DEFAULT_ONNX_PATH = os.path.join(ML_DIR, "artifacts", "fall_classifier.onnx")
DEFAULT_META_PATH = os.path.join(ML_DIR, "artifacts", "fall_classifier_meta.json")


class OnnxFallClassifier:
    """Loads exported temporal ONNX classifier and predicts fall probability for a (30, 55) window."""

    def __init__(
        self,
        onnx_path: str = DEFAULT_ONNX_PATH,
        meta_path: str = DEFAULT_META_PATH,
        num_threads: int = 2,
    ):
        if not os.path.isfile(onnx_path):
            raise FileNotFoundError(f"ONNX fall classifier not found: {onnx_path}")

        self.onnx_path = onnx_path
        self.meta_path = meta_path
        self.meta: Dict[str, Any] = {}
        if meta_path and os.path.isfile(meta_path):
            with open(meta_path, "r", encoding="utf-8") as f:
                self.meta = json.load(f)

        self.threshold = float(self.meta.get("threshold", 0.5))
        self.arch = str(self.meta.get("arch", "unknown"))

        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = max(1, int(num_threads))
        sess_opts.inter_op_num_threads = 1
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        self.session = ort.InferenceSession(
            onnx_path,
            sess_options=sess_opts,
            providers=["CPUExecutionProvider"],
        )
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name

    @staticmethod
    def _sigmoid(x: float) -> float:
        if x >= 0.0:
            z = math.exp(-x)
            return 1.0 / (1.0 + z)
        z = math.exp(x)
        return z / (1.0 + z)

    def predict_logit(self, seq_30x55: np.ndarray) -> float:
        arr = np.asarray(seq_30x55, dtype=np.float32)
        if arr.ndim == 2:
            arr = arr[np.newaxis, :, :]
        out = self.session.run([self.output_name], {self.input_name: arr})[0]
        return float(out[0, 0])

    def predict_proba(self, seq_30x55: np.ndarray) -> float:
        logit = self.predict_logit(seq_30x55)
        return float(self._sigmoid(logit))
