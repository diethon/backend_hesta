"""
HESTA Voice — Đo STT trên tập test VN-SLU (2 401 câu lệnh nhà thông minh, 240 người nói).

Chỉ dùng phần TEST: model fine-tune đã học train + dev của VN-SLU, chấm trên đó sẽ không công bằng.
So model gốc với bản fine-tune đang chạy trên Pi: WER, tỉ lệ câu có lỗi từ, tốc độ.

    python scripts/eval_vnslu.py                       # cả 2 401 câu
    python scripts/eval_vnslu.py --limit 50            # chạy thử
Kết quả: docs/vnslu_test_report.json (+ in bảng ra màn hình).
"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import sys
import time
import wave
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from compare_stt_models import edits, norm  # noqa: E402

SLU = Path(r"C:\Users\Admin\Desktop\Capstone\data_set\VN-SLU\VN-SLU_Dataset")
MODELS = {"base": "models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20",
          "ft": "models/stt/hesta-zipformer-vi-ft2-2026-12-11"}


def read_wav(p: Path) -> np.ndarray:
    with wave.open(str(p), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "voice_config.yaml"))
    ap.add_argument("--split", default="test")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(ROOT / "docs" / "vnslu_test_report.json"))
    args = ap.parse_args()
    logging.disable(logging.WARNING)

    from app.edge_runner import build_configs
    from app.stt import SpeechToText

    cfgs = build_configs(yaml.safe_load(open(args.config, encoding="utf-8")))
    rows = [json.loads(l) for l in open(SLU / f"{args.split}.jsonl", encoding="utf-8") if l.strip()]
    if args.limit:
        rows = rows[: args.limit]
    audio = {r["id"]: read_wav(SLU / "data" / "audio" / r["file"]) for r in rows}
    total_s = sum(len(a) for a in audio.values()) / 16000
    print(f"VN-SLU {args.split}: {len(rows)} câu, {total_s / 3600:.2f} giờ")

    out = {"split": args.split, "n": len(rows), "hours": round(total_s / 3600, 3), "models": {}, "rows": []}
    hyps: dict[str, dict[str, str]] = {r["id"]: {} for r in rows}
    for tag, model_dir in MODELS.items():
        sc = copy.deepcopy(cfgs["command_stt"])
        sc.model_dir = model_dir
        stt = SpeechToText(sc)
        stt.load_model()
        err = words = sent_err = 0
        t0 = time.time()
        for i, r in enumerate(rows, 1):
            hyp = stt.transcribe(audio[r["id"]]).text
            ref_w, hyp_w = norm(r["sentence"]), norm(hyp)
            e = edits(ref_w, hyp_w)
            err, words, sent_err = err + e, words + len(ref_w), sent_err + (e > 0)
            hyps[r["id"]][tag] = hyp
            if i % 200 == 0:
                print(f"  {tag}: {i}/{len(rows)} — WER {100 * err / words:.2f}%", flush=True)
        dt = time.time() - t0
        out["models"][tag] = {"model_dir": model_dir, "wer": round(100 * err / words, 2),
                              "sentence_error": round(100 * sent_err / len(rows), 2), "sent_err": sent_err,
                              "errors": err, "words": words, "rtf": round(dt / total_s, 3)}
        print(f"== {tag}: WER {100 * err / words:.2f}%  câu lỗi {sent_err}/{len(rows)}  RTF {dt / total_s:.3f}")
    for r in rows:
        out["rows"].append({"id": r["id"], "intent": r.get("intent"), "ref": r["sentence"], **hyps[r["id"]]})
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("Kết quả:", args.out)


if __name__ == "__main__":
    main()
