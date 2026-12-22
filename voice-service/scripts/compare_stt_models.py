"""
So sánh 2 model STT lệnh (sherpa Zipformer) trên các câu đã thu thật (recordings/regression/DB-*.wav + .txt).

    python scripts/compare_stt_models.py models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20 \
        models/stt/hesta-zipformer-vi-ft-2026-12-10 [--no-hotwords]

Dùng đúng cấu hình edge.command_stt (hotwords, beam, pad) trong config/voice_config.yaml, chỉ đổi model_dir.
In tỉ lệ sai từ và từng câu khác nhau giữa 2 model; câu có tên đặc biệt (master, chiếu, LED...) được đánh dấu.
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
import wave
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SPECIAL = re.compile(r"master|chiếu|led|rgb|game|gara|cuốn|rèm|ổ cắm|kịch bản|chế độ|\d", re.I)
DIGITS = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]


def norm(t: str) -> list[str]:
    t = unicodedata.normalize("NFC", t.lower())
    t = re.sub(r"[^\w\s%]", " ", t)
    t = t.replace("%", " phần trăm ")
    words = []
    for w in t.split():
        if w.isdigit():   # số → chữ (đơn giản: 0-99) để so được với model đọc chữ
            n = int(w)
            if n < 10:
                words.append(DIGITS[n])
            elif n < 100:
                words += (["mười"] if n // 10 == 1 else [DIGITS[n // 10], "mươi"])
                if n % 10:
                    words.append({1: "mốt", 5: "lăm"}.get(n % 10, DIGITS[n % 10]) if n // 10 > 1 else
                                 {5: "lăm"}.get(n % 10, DIGITS[n % 10]))
            else:
                words.append(w)
        else:
            words.append(w)
    return words


def edits(a: list[str], b: list[str]) -> int:
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(b)]


def read_wav(p: Path) -> np.ndarray:
    with wave.open(str(p), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs=2)
    ap.add_argument("--no-hotwords", action="store_true")
    ap.add_argument("--dir", default=str(ROOT / "recordings" / "regression"))
    args = ap.parse_args()

    from app.edge_runner import build_configs
    from app.stt import SpeechToText

    raw = yaml.safe_load(open(ROOT / "config" / "voice_config.yaml", encoding="utf-8"))
    base = build_configs(raw)["command_stt"]
    cases = []
    for wav in sorted(Path(args.dir).glob("*.wav")):
        txt = wav.with_suffix(".txt")
        if txt.exists() and txt.read_text(encoding="utf-8").strip():
            cases.append((wav.stem, txt.read_text(encoding="utf-8").strip(), read_wav(wav)))
    print(f"{len(cases)} câu thu thật trong {args.dir}")

    hyps = []
    for md in args.models:
        cfg = base.__class__(**{**base.__dict__, "model_dir": md})
        if args.no_hotwords:
            cfg.hotwords = None
        stt = SpeechToText(cfg)
        stt.load_model()
        out = [stt.transcribe(a).text for _, _, a in cases]
        err = sum(edits(norm(r), norm(h)) for (_, r, _), h in zip(cases, out))
        n = sum(len(norm(r)) for _, r, _ in cases)
        sp = [(c, h) for c, h in zip(cases, out) if SPECIAL.search(c[1])]
        sp_err = sum(edits(norm(c[1]), norm(h)) for c, h in sp)
        sp_n = sum(len(norm(c[1])) for c, _ in sp)
        exact = sum(norm(r) == norm(h) for (_, r, _), h in zip(cases, out))
        print(f"\n== {Path(md).name}{' (không hotwords)' if args.no_hotwords else ''}: sai từ {100 * err / n:.1f}% "
              f"| đúng nguyên câu {exact}/{len(cases)} | câu có tên đặc biệt: sai từ {100 * sp_err / max(1, sp_n):.1f}% "
              f"({len(sp)} câu)")
        hyps.append(out)

    print("\nCâu mà 2 model nghe khác nhau (★ = có tên đặc biệt):")
    for (cid, ref, _), a, b in zip(cases, *hyps):
        if norm(a) != norm(b):
            ea, eb = edits(norm(ref), norm(a)), edits(norm(ref), norm(b))
            mark = "★" if SPECIAL.search(ref) else " "
            print(f"{mark} {cid} | đúng: {ref}\n     cũ ({ea} lỗi): {a}\n     mới ({eb} lỗi): {b}")


if __name__ == "__main__":
    main()
