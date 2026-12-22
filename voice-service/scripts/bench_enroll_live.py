"""Đăng ký ít câu + tự học, đo trên các lần chủ nhà gọi "Hét ta ơi" THẬT trên Pi (2026-12-14).

Chủ nhà: live_pi/wake/*.wav (80 lần gọi thật 2026-12-11, theo thứ tự thời gian, đoạn edge đã cắt).
Người lạ: eval_set/{ban1,hue1}/wake_*.wav (24 câu gọi thu trên mic Pi).
  - Mẫu từ k lần gọi đầu tiên (giống người dùng đăng ký trên web: cùng cách cắt âm của edge).
  - Mẫu từ k câu thu bằng script thu mẫu (cách cắt khác) để so.
  - Tự học: đi theo thời gian, câu được nhận với điểm ≥ ngưỡng + biên thì thêm vào mẫu (tối đa N).
Kết quả: train/results/enroll_live.json
"""
import json
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

D = Path(r"D:\hesta_voice_data")
MODEL = str(D / "models/speaker/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx")
THR, MARGIN, CAP = 0.55, 0.10, 30
ex = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=MODEL, num_threads=4))


def emb(p):
    with wave.open(str(p)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    s = ex.create_stream()
    s.accept_waveform(16000, x)
    s.input_finished()
    v = np.array(ex.compute(s))
    return v / np.linalg.norm(v)


l2 = lambda v: v / np.linalg.norm(v)
live = [emb(p) for p in sorted((D / "live_pi/wake").glob("*.wav"))]
coll = [emb(p) for p in sorted((D / "eval_set/duc").glob("wake_*.wav"))]
imp = [emb(p) for s in ("ban1", "hue1") for p in sorted((D / "eval_set" / s).glob("wake_*.wav"))]
print(f"chủ nhà gọi thật: {len(live)}, câu thu sẵn: {len(coll)}, người lạ: {len(imp)}")


def stats(p, test):
    g = np.array([float(p @ e) for e in test])
    i = np.array([float(p @ e) for e in imp])
    return {"owner_accept": round(float((g >= THR).mean()), 4), "owner_min": round(float(g.min()), 3),
            "owner_p5": round(float(np.percentile(g, 5)), 3), "owner_mean": round(float(g.mean()), 3),
            "impostor_accept": round(float((i >= THR).mean()), 4), "impostor_max": round(float(i.max()), 3)}


res = {"static_live_first_k": {}, "static_collector_k": {}, "self_learning": {}, "all_live_profile": {}}
TEST_FROM = 10                      # luôn chấm trên các lần gọi từ thứ 11 trở đi để so công bằng
test = live[TEST_FROM:]
for k in (3, 5, 8, 10):
    res["static_live_first_k"][k] = stats(l2(np.mean(live[:k], axis=0)), test)
    print("live", k, res["static_live_first_k"][k])
rng = np.random.default_rng(1)
for k in (3, 5, 8, 12):
    rows = [stats(l2(np.mean([coll[i] for i in rng.choice(12, k, replace=False)], axis=0)), test) for _ in range(20)]
    res["static_collector_k"][k] = {m: round(float(np.mean([r[m] for r in rows])), 4) for m in rows[0]}
    print("coll", k, res["static_collector_k"][k])

for k in (3, 5):
    base = live[:k]
    learned = []
    acc_static, acc_learn, imp_learned = [], [], 0
    order = [("own", e) for e in test] + [("imp", e) for e in imp]
    # người lạ thử gọi rải đều trong luồng thời gian
    pos = np.linspace(0, len(test), len(imp), endpoint=False).astype(int)
    stream = []
    ii = 0
    for t, e in enumerate(test):
        while ii < len(imp) and pos[ii] == t:
            stream.append(("imp", imp[ii]))
            ii += 1
        stream.append(("own", e))
    p0 = l2(np.mean(base, axis=0))
    imp_acc = []
    for who, e in stream:
        p = l2(np.mean(base + learned, axis=0))
        s = float(p @ e)
        if who == "own":
            acc_learn.append(s >= THR)
            acc_static.append(float(p0 @ e) >= THR)
        else:
            imp_acc.append(s >= THR)
        if s >= THR + MARGIN and len(learned) < CAP:
            learned.append(e)
            imp_learned += who == "imp"
    half = len(acc_learn) // 2
    res["self_learning"][k] = {
        "owner_accept_static": round(float(np.mean(acc_static)), 4),
        "owner_accept_learning": round(float(np.mean(acc_learn)), 4),
        "owner_accept_static_2nd_half": round(float(np.mean(acc_static[half:])), 4),
        "owner_accept_learning_2nd_half": round(float(np.mean(acc_learn[half:])), 4),
        "impostor_accept": round(float(np.mean(imp_acc)), 4),
        "clips_learned": len(learned), "impostor_clips_learned": int(imp_learned),
    }
    print("learn", k, res["self_learning"][k])

res["all_live_profile"] = stats(l2(np.mean(live, axis=0)), live)
out = D / "train/results/enroll_live.json"
out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
print("→", out)
