#!/usr/bin/env python3
"""
HESTA Fall Detection - Lightweight Temporal Skeleton Classifiers
================================================================
Three ONNX-compatible PyTorch architectures operating on (B, 30, 55)
normalized pose sequences and returning (B, 1) raw logits:
1. FallMLP: temporal statistics pooling + 3-layer MLP
2. FallTCN1D: dilated 1D temporal convolutional network with residual blocks
3. FallBiGRU: 2-layer bidirectional GRU with learned attention pooling
"""

import os
import time
from typing import Dict, Any, Tuple

import numpy as np
import torch
import torch.nn as nn
import onnxruntime as ort

from feature_extractor import WINDOW_LEN, FEATURE_DIM


class FallMLP(nn.Module):
    def __init__(self, in_dim: int = FEATURE_DIM):
        super().__init__()
        stat_dim = in_dim * 4  # mean, std, max, last - first
        self.net = nn.Sequential(
            nn.Linear(stat_dim, 96),
            nn.ReLU(),
            nn.Dropout(0.30),
            nn.Linear(96, 32),
            nn.ReLU(),
            nn.Dropout(0.20),
            nn.Linear(32, 1),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: (B, T, F)
        mean_f = x.mean(dim=1)
        var_f = ((x - mean_f.unsqueeze(1)) ** 2).mean(dim=1)
        std_f = torch.sqrt(var_f + 1e-6)
        max_f = x.max(dim=1).values
        delta_f = x[:, -1, :] - x[:, 0, :]
        feats = torch.cat([mean_f, std_f, max_f, delta_f], dim=-1)
        return self.net(feats)


class _DilatedResBlock1D(nn.Module):
    def __init__(self, channels: int, dilation: int, dropout: float = 0.25):
        super().__init__()
        self.conv1 = nn.Conv1d(channels, channels, kernel_size=3, padding=dilation, dilation=dilation)
        self.bn1 = nn.BatchNorm1d(channels)
        self.relu = nn.ReLU()
        self.drop = nn.Dropout(dropout)
        self.conv2 = nn.Conv1d(channels, channels, kernel_size=3, padding=dilation, dilation=dilation)
        self.bn2 = nn.BatchNorm1d(channels)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out = self.drop(self.relu(self.bn1(self.conv1(x))))
        out = self.bn2(self.conv2(out))
        return self.relu(x + out)


class FallTCN1D(nn.Module):
    def __init__(self, in_dim: int = FEATURE_DIM, channels: int = 64):
        super().__init__()
        self.stem = nn.Sequential(
            nn.Conv1d(in_dim, channels, kernel_size=3, padding=1),
            nn.BatchNorm1d(channels),
            nn.ReLU(),
        )
        self.block1 = _DilatedResBlock1D(channels, dilation=2, dropout=0.25)
        self.block2 = _DilatedResBlock1D(channels, dilation=4, dropout=0.25)
        self.head = nn.Sequential(
            nn.Linear(channels * 2, 32),
            nn.ReLU(),
            nn.Dropout(0.20),
            nn.Linear(32, 1),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: (B, T, F) -> (B, F, T)
        h = x.transpose(1, 2)
        h = self.stem(h)
        h = self.block1(h)
        h = self.block2(h)
        avg_p = h.mean(dim=-1)
        max_p = h.max(dim=-1).values
        return self.head(torch.cat([avg_p, max_p], dim=-1))


class FallBiGRU(nn.Module):
    def __init__(self, in_dim: int = FEATURE_DIM, proj_dim: int = 48, hidden_dim: int = 48):
        super().__init__()
        self.proj = nn.Sequential(
            nn.Linear(in_dim, proj_dim),
            nn.LayerNorm(proj_dim),
            nn.ReLU(),
            nn.Dropout(0.20),
        )
        self.gru = nn.GRU(
            input_size=proj_dim,
            hidden_size=hidden_dim,
            num_layers=2,
            batch_first=True,
            bidirectional=True,
            dropout=0.25,
        )
        attn_in = hidden_dim * 2
        self.attn = nn.Linear(attn_in, 1)
        self.head = nn.Sequential(
            nn.Linear(attn_in, 32),
            nn.ReLU(),
            nn.Linear(32, 1),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: (B, T, F)
        h = self.proj(x)
        seq_out, _ = self.gru(h)  # (B, T, 96)
        weights = torch.softmax(self.attn(seq_out), dim=1)  # (B, T, 1)
        pooled = (seq_out * weights).sum(dim=1)  # (B, 96)
        return self.head(pooled)


def build_model(arch: str) -> nn.Module:
    key = arch.strip().lower()
    if key == "mlp":
        return FallMLP()
    if key == "tcn1d":
        return FallTCN1D()
    if key == "bigru":
        return FallBiGRU()
    raise ValueError(f"Unknown model architecture: {arch}")


def count_parameters(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters() if p.requires_grad)


def export_to_onnx(model: nn.Module, out_path: str, seq_len: int = WINDOW_LEN, feat_dim: int = FEATURE_DIM) -> Dict[str, Any]:
    """Exports PyTorch model to ONNX, verifies numerical parity, and benchmarks CPU latency."""
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    model_cpu = model.to("cpu").eval()

    dummy = torch.randn(1, seq_len, feat_dim, dtype=torch.float32)
    export_kwargs = dict(
        f=out_path,
        export_params=True,
        opset_version=13,
        do_constant_folding=True,
        input_names=["pose_seq"],
        output_names=["fall_logit"],
        dynamic_axes={"pose_seq": {0: "batch"}, "fall_logit": {0: "batch"}},
    )
    try:
        torch.onnx.export(model_cpu, dummy, dynamo=False, **export_kwargs)
    except TypeError:
        torch.onnx.export(model_cpu, dummy, **export_kwargs)

    # Parity check with random batch of 4
    rng = np.random.default_rng(0)
    test_np = rng.normal(0.0, 0.5, size=(4, seq_len, feat_dim)).astype(np.float32)
    with torch.no_grad():
        pt_out = model_cpu(torch.from_numpy(test_np)).numpy()

    sess_opts = ort.SessionOptions()
    sess_opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(out_path, sess_options=sess_opts, providers=["CPUExecutionProvider"])
    ort_out = sess.run(["fall_logit"], {"pose_seq": test_np})[0]

    max_diff = float(np.max(np.abs(pt_out - ort_out)))
    if max_diff >= 1e-3:
        raise AssertionError(f"ONNX parity check failed for {out_path}: max_abs_diff={max_diff:.6f}")

    # Benchmark single-sample latency
    single = test_np[:1]
    for _ in range(10):
        sess.run(["fall_logit"], {"pose_seq": single})
    n_runs = 200
    t0 = time.perf_counter()
    for _ in range(n_runs):
        sess.run(["fall_logit"], {"pose_seq": single})
    latency_ms = (time.perf_counter() - t0) * 1000.0 / n_runs

    return {
        "onnx_path": out_path,
        "size_kb": round(os.path.getsize(out_path) / 1024.0, 1),
        "params": count_parameters(model_cpu),
        "max_abs_diff": max_diff,
        "cpu_latency_ms": round(latency_ms, 3),
    }
