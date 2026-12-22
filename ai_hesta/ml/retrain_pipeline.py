#!/usr/bin/env python3
"""
HESTA Fall Detection - One-Command Retrain Pipeline
===================================================
Supports adding new failure-case clips (e.g., via `--extra-csv`) and running:
1. Incremental pose extraction (only new videos are processed)
2. Retraining selected architecture(s) with zero-leakage validation
3. Exporting updated `fall_classifier.onnx` + `fall_classifier_meta.json`
4. Printing Before vs After validation metrics comparison
"""

import os
import sys
import json
import argparse
from typing import Dict, Any, List

ML_DIR = os.path.abspath(os.path.dirname(__file__))
AI_HESTA_DIR = os.path.abspath(os.path.join(ML_DIR, ".."))
for p in (AI_HESTA_DIR, ML_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from extract_dataset import DEFAULT_LABELS_CSV, CACHE_VIDEOS_DIR, run_extraction
from train_and_eval import ARTIFACTS_DIR, run_training_pipeline


def main():
    parser = argparse.ArgumentParser(description="HESTA 1-Command Retrain Pipeline")
    parser.add_argument("--labels-csv", type=str, default=DEFAULT_LABELS_CSV, help="Base training labels CSV")
    parser.add_argument("--extra-csv", type=str, action="append", default=[], help="Extra hard-case labels CSV(s)")
    parser.add_argument(
        "--model",
        type=str,
        default="all",
        choices=["mlp", "tcn1d", "bigru", "all"],
        help="Architecture to train (default: all)",
    )
    parser.add_argument("--epochs", type=int, default=35)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--force-extract", action="store_true")
    args = parser.parse_args()

    csvs: List[str] = [args.labels_csv] + list(args.extra_csv)

    # Load previous validation metrics (Before) if present
    meta_path = os.path.join(ARTIFACTS_DIR, "fall_classifier_meta.json")
    prev_meta: Dict[str, Any] = {}
    if os.path.isfile(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            prev_meta = json.load(f)

    print("============================================================")
    print(" HESTA RETRAIN PIPELINE - STEP 1: INCREMENTAL EXTRACTION")
    print("============================================================", flush=True)
    ext_summary = run_extraction(csvs, cache_dir=CACHE_VIDEOS_DIR, force=args.force_extract)
    print(f"Extraction summary: {ext_summary}", flush=True)

    print("\n============================================================")
    print(" HESTA RETRAIN PIPELINE - STEP 2: TRAIN & ONNX EXPORT")
    print("============================================================", flush=True)
    archs = ["mlp", "tcn1d", "bigru"] if args.model == "all" else [args.model]
    out = run_training_pipeline(
        csv_paths=csvs,
        cache_dir=CACHE_VIDEOS_DIR,
        artifacts_dir=ARTIFACTS_DIR,
        archs=archs,
        epochs=args.epochs,
        seed=args.seed,
    )

    new_meta = out["meta"]
    print("\n============================================================")
    print(" BEFORE vs AFTER VALIDATION SUMMARY")
    print("============================================================")
    if prev_meta and "val_metrics" in prev_meta:
        pm = prev_meta["val_metrics"]
        nm = new_meta["val_metrics"]
        print(
            f"BEFORE ({prev_meta.get('arch')} | val={prev_meta.get('val_videos')}): "
            f"Acc={pm.get('accuracy', 0)*100:.1f}% Prec={pm.get('precision', 0)*100:.1f}% "
            f"Rec={pm.get('recall', 0)*100:.1f}% F1={pm.get('f1', 0)*100:.1f}% "
            f"(FP={pm.get('fp')}, FN={pm.get('fn')})"
        )
        print(
            f"AFTER  ({new_meta.get('arch')} | val={new_meta.get('val_videos')}): "
            f"Acc={nm.get('accuracy', 0)*100:.1f}% Prec={nm.get('precision', 0)*100:.1f}% "
            f"Rec={nm.get('recall', 0)*100:.1f}% F1={nm.get('f1', 0)*100:.1f}% "
            f"(FP={nm.get('fp')}, FN={nm.get('fn')})"
        )
    else:
        nm = new_meta["val_metrics"]
        print(
            f"NEW ({new_meta.get('arch')} | val={new_meta.get('val_videos')}): "
            f"Acc={nm.get('accuracy', 0)*100:.1f}% Prec={nm.get('precision', 0)*100:.1f}% "
            f"Rec={nm.get('recall', 0)*100:.1f}% F1={nm.get('f1', 0)*100:.1f}% "
            f"(FP={nm.get('fp')}, FN={nm.get('fn')})"
        )


if __name__ == "__main__":
    main()
