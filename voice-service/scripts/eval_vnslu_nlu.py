"""
HESTA Voice — Hiểu lệnh trên tập test VN-SLU (sau eval_vnslu.py).

VN-SLU không có thiết bị của nhà mẫu nên không có đáp án "đúng thiết bị" viết tay. Cách chấm:
  đáp án = điều hệ thống làm khi nhận ĐÚNG câu chữ gốc (nhà mẫu 37fd02b2, thiết bị giả lập);
  một cấu hình được tính đúng nếu chữ STT nghe được cho ra CÙNG hành động (thiết bị + lệnh + tham số,
  hoặc cùng câu trả lời khi là câu hỏi/hẹn giờ).
Chỉ tính các câu mà chữ gốc được hệ thống thực hiện (success) — phần còn lại là giới hạn NLU, không phải lỗi nghe.

    python scripts/eval_vnslu_nlu.py --inp D:/hesta_voice_data/train/results/vnslu_test_full.json
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inp", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    logging.disable(logging.WARNING)

    import run_voice_test_suite as suite
    from voice_audio_regression import _outcome
    from score_field_test import HOME_ID, load_inventory

    data = json.loads(Path(args.inp).read_text(encoding="utf-8"))
    devs, scenes = load_inventory(HOME_ID)
    pipe, disp = suite.build_pipeline(devs, scenes)

    def sig(text: str, snap: bool) -> tuple[bool, str]:
        res, targets, _, _ = _outcome(pipe, disp, suite, devs, scenes, text, snap=snap)
        pipe.timer_manager.stop_all()
        if targets:
            return res.success, json.dumps(sorted(targets), ensure_ascii=False)
        return res.success, "MSG:" + (res.message or "")

    cfgs = [("A0", "base", False), ("A", "base", True), ("C0", "ft", False), ("C", "ft", True)]
    ok = {c[0]: 0 for c in cfgs}
    n_valid = 0
    rows = []
    for i, r in enumerate(data["rows"], 1):
        good, ref_sig = sig(r["ref"], False)
        row = {"id": r["id"], "intent": r.get("intent"), "ref_ok": good}
        if good:
            n_valid += 1
            for name, tag, snap in cfgs:
                hit = sig(r[tag], snap)[1] == ref_sig
                ok[name] += hit
                row[name] = hit
        rows.append(row)
        if i % 400 == 0:
            print(f"  {i}/{len(data['rows'])}", flush=True)

    res = {"n": len(data["rows"]), "ref_understood": n_valid,
           "acc": {k: {"ok": v, "pct": round(100 * v / n_valid, 2)} for k, v in ok.items()}, "rows": rows}
    out = args.out or str(Path(args.inp).with_name(Path(args.inp).stem + "_nlu.json"))
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Chữ gốc hệ thống hiểu được: {n_valid}/{len(data['rows'])}")
    for k, v in ok.items():
        print(f"  {k}: {v}/{n_valid} ({100 * v / n_valid:.1f}%) cùng hành động với chữ gốc")
    print("Kết quả:", out)


if __name__ == "__main__":
    main()
