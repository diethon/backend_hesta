"""
Kiểm tra chất lượng 1 người trong bộ thu (recordings/eval_set/<speaker>): độ to, vỡ tiếng, câu đọc sai.

    python scripts/check_eval_set.py <thư mục người nói> <model cũ> <model mới> [--out report.json]

Mỗi câu: đỉnh/RMS, % mẫu bị vỡ (clip), STT của 2 model (cấu hình edge.command_stt), số lỗi so với câu mẫu.
Câu mà CẢ HAI model đều lệch nhiều so với câu mẫu → khả năng người đọc sai/khác câu (cần nghe lại).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from compare_stt_models import edits, norm, read_wav  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("models", nargs=2)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    from app.edge_runner import build_configs
    from app.stt import SpeechToText

    folder = Path(args.folder)
    meta = [json.loads(l) for l in (folder / "meta.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    base = build_configs(yaml.safe_load(open(ROOT / "config" / "voice_config.yaml", encoding="utf-8")))["command_stt"]
    rows = []
    for m in meta:
        a = read_wav(folder / m["file"])
        x = a.astype(np.float64)
        rows.append({**m, "peak": int(np.abs(x).max()), "rms": round(float(np.sqrt((x ** 2).mean()))),
                     "clip_pct": round(100 * float((np.abs(x) >= 32000).mean()), 2), "audio": a})
    for tag, md in zip(("old", "new"), args.models):
        stt = SpeechToText(base.__class__(**{**base.__dict__, "model_dir": md}))
        stt.load_model()
        for r in rows:
            h = stt.transcribe(r["audio"]).text
            r[f"{tag}_text"] = h
            r[f"{tag}_err"] = edits(norm(r["text"]), norm(h))
    for r in rows:
        r["n_words"] = len(norm(r["text"]))
        flags = []
        if r["clip_pct"] > 0.05 or r["peak"] >= 32000:
            flags.append("VỠ TIẾNG")
        if r["peak"] < 1500:
            flags.append("QUÁ NHỎ")
        if min(r["old_err"], r["new_err"]) >= max(2, 0.4 * r["n_words"]):
            flags.append("LỆCH CÂU MẪU")
        r["flags"] = flags
        del r["audio"]

    by_part: dict[str, list] = {}
    for r in rows:
        by_part.setdefault(r["part"], []).append(r)
    print(f"{folder.name}: {len(rows)} câu, {sum(r['duration'] for r in rows) / 60:.1f} phút")
    print(f"đỉnh trung vị {int(np.median([r['peak'] for r in rows]))}, RMS trung vị {int(np.median([r['rms'] for r in rows]))}")
    for part, rs in by_part.items():
        n = sum(r["n_words"] for r in rs)
        o, w = sum(r["old_err"] for r in rs), sum(r["new_err"] for r in rs)
        print(f"  {part:7s} {len(rs):3d} câu | sai từ: model cũ {100 * o / n:5.1f}%  model mới {100 * w / n:5.1f}%")
    bad = [r for r in rows if r["flags"]]
    print(f"\n{len(bad)} câu cần xem lại:")
    for r in bad:
        print(f"  {r['file']:14s} {','.join(r['flags']):22s} đỉnh {r['peak']:5d} | mẫu: {r['text']}\n"
              f"  {'':14s} cũ: {r['old_text']}\n  {'':14s} mới: {r['new_text']}")
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
