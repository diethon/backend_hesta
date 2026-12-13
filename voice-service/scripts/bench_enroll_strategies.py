"""Đăng ký giọng bằng ít câu: so 3 cách (2026-12-14, cho tính năng thu giọng trên web).

Dữ liệu mic Pi: eval_set/{duc,ban1,hue1}/wake_*.wav (12 câu "Hét ta ơi"/người), enroll_*.wav (6 câu dài).
Mỗi người lần lượt đóng vai chủ nhà, 2 người còn lại là người lạ (3 vai × nhiều lần bốc ngẫu nhiên).

  A. Số câu đăng ký k = 3 / 5 / 8 (cách 3: bớt câu).
  B. Có / không nhân bản mẫu (tốc độ 0,9/1,1, to/nhỏ, trộn nhiễu MUSAN 15–20 dB) (cách 2).
  C. Tự học khi dùng: bắt đầu từ k câu, mỗi câu gọi được nhận với điểm ≥ ngưỡng+biên thì thêm vào mẫu
     (cách 1). Đo tỉ lệ nhận chủ nhà ở nửa sau và người lạ có lọt / có bị học nhầm không.
  D. Khác mic: câu lệnh của chủ nhà thu bằng mic laptop, chấm với mẫu dựng từ mic Pi (ý "âm thầm nhận
     giọng khi dùng app/web").
Kết quả: train/results/enroll_strategies.json
"""
import json
import random
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

ES = Path(r"D:\hesta_voice_data\eval_set")
VS = Path(r"C:\Users\Admin\Desktop\Capstone\backend_hesta\voice-service")
MODEL = r"D:/hesta_voice_data/models/speaker/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
NOISE = sorted(Path(r"D:\hesta_voice_data\raw\MUSAN\noise").rglob("*.wav"))[:40]
SPK = ["duc", "ban1", "hue1"]
THR_WAKE, THR_CMD, MARGIN = 0.55, 0.58, 0.10
REPEATS = 30
rng = np.random.default_rng(7)

ex = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=MODEL, num_threads=4))


def wav(p):
    with wave.open(str(p)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        if w.getframerate() != 16000:
            x = np.interp(np.arange(0, len(x), w.getframerate() / 16000), np.arange(len(x)), x).astype(np.float32)
        return x


def emb(x):
    s = ex.create_stream()
    s.accept_waveform(16000, x)
    s.input_finished()
    v = np.array(ex.compute(s))
    return v / np.linalg.norm(v)


def l2(v):
    return v / np.linalg.norm(v)


_noise = [wav(p) for p in NOISE]


def augment(x):
    out = []
    for sp in (0.9, 1.1):                                    # tốc độ
        out.append(np.interp(np.arange(0, len(x), sp), np.arange(len(x)), x).astype(np.float32))
    out.append(np.clip(x * 0.5, -1, 1))                      # nhỏ
    out.append(np.clip(x * 1.6, -1, 1))                      # to
    for snr in (20, 15):                                     # nhiễu nền
        n = _noise[rng.integers(len(_noise))]
        if len(n) < len(x):
            n = np.tile(n, len(x) // max(1, len(n)) + 1)
        st = rng.integers(0, len(n) - len(x) + 1)
        n = n[st:st + len(x)]
        k = np.sqrt((x ** 2).mean() / max((n ** 2).mean(), 1e-9) / 10 ** (snr / 10))
        out.append(np.clip(x + k * n, -1, 1).astype(np.float32))
    return out


print("Tính embedding…")
W = {s: [wav(p) for p in sorted((ES / s).glob("wake_*.wav"))] for s in SPK}
WE = {s: [emb(x) for x in W[s]] for s in SPK}
WA = {s: [[emb(a) for a in augment(x)] for x in W[s]] for s in SPK}   # embedding các bản nhân của từng câu
EN = {s: [emb(wav(p)) for p in sorted((ES / s).glob("enroll_*.wav"))] for s in SPK}


def profile(spk, idx, aug):
    vs = [WE[spk][i] for i in idx]
    if aug:
        for i in idx:
            vs += WA[spk][i]
    return l2(np.mean(vs, axis=0))


def eer(gen, imp):
    best = (1.0, 0.0)
    for t in np.linspace(0, 1, 501):
        frr = np.mean(np.array(gen) < t)
        far = np.mean(np.array(imp) >= t)
        if abs(frr - far) < best[0]:
            best = (abs(frr - far), (frr + far) / 2)
    return best[1]


results = {"static": {}, "self_learning": {}, "cross_mic": {}}

# ---- A + B: số câu × nhân bản ----
for k in (3, 5, 8):
    for aug in (False, True):
        gen, imp = [], []
        for owner in SPK:
            others = [s for s in SPK if s != owner]
            for _ in range(REPEATS):
                idx = list(rng.choice(12, size=k, replace=False))
                p = profile(owner, idx, aug)
                gen += [float(p @ WE[owner][i]) for i in range(12) if i not in idx]
                imp += [float(p @ e) for o in others for e in WE[o]]
        g, i_ = np.array(gen), np.array(imp)
        key = f"k{k}_{'aug' if aug else 'plain'}"
        results["static"][key] = {
            "owner_accept": round(float((g >= THR_WAKE).mean()), 4),
            "owner_score_p5": round(float(np.percentile(g, 5)), 3),
            "owner_score_mean": round(float(g.mean()), 3),
            "impostor_accept": round(float((i_ >= THR_WAKE).mean()), 4),
            "impostor_max": round(float(i_.max()), 3),
            "eer": round(float(eer(g, i_)), 4),
            "n_owner": len(g), "n_impostor": len(i_),
        }
        print(key, results["static"][key])

# ---- C: tự học khi dùng ----
for k in (3, 5):
    for aug in (False, True):
        first, second, learned_imp, imp_acc = [], [], 0, []
        static_second = []
        for owner in SPK:
            others = [s for s in SPK if s != owner]
            for _ in range(REPEATS):
                idx = list(rng.choice(12, size=k, replace=False))
                rest = [i for i in range(12) if i not in idx]
                rng.shuffle(rest)
                # luồng sử dụng: câu gọi của chủ nhà xen lẫn người lạ thử gọi
                stream = [("own", i) for i in rest] + [("imp", (o, j)) for o in others for j in rng.choice(12, 3, replace=False)]
                rng.shuffle(stream)
                base = [WE[owner][i] for i in idx] + ([a for i in idx for a in WA[owner][i]] if aug else [])
                learned = []
                p0 = l2(np.mean(base, axis=0))
                own_seen = 0
                for who, ref in stream:
                    e = WE[owner][ref] if who == "own" else WE[ref[0]][ref[1]]
                    p = l2(np.mean(base + learned, axis=0)) if learned else p0
                    s = float(p @ e)
                    if who == "own":
                        own_seen += 1
                        (first if own_seen <= len(rest) // 2 else second).append(s >= THR_WAKE)
                        if own_seen > len(rest) // 2:
                            static_second.append(float(p0 @ e) >= THR_WAKE)
                    else:
                        imp_acc.append(s >= THR_WAKE)
                    if s >= THR_WAKE + MARGIN:      # chỉ học câu chắc chắn
                        learned.append(e)
                        if who == "imp":
                            learned_imp += 1
        key = f"k{k}_{'aug' if aug else 'plain'}"
        results["self_learning"][key] = {
            "owner_accept_later_static": round(float(np.mean(static_second)), 4),
            "owner_accept_later_learning": round(float(np.mean(second)), 4),
            "impostor_accept": round(float(np.mean(imp_acc)), 4),
            "impostor_clips_learned": learned_imp,
        }
        print("learn", key, results["self_learning"][key])

# ---- D: khác mic (laptop) ----
lap = sorted((VS / "recordings" / "regression").glob("DB-*.wav")) + sorted((VS / "recordings" / "edge_log").glob("*.wav"))
lap_e = [emb(x) for x in (wav(p) for p in lap) if len(x) >= 8000]
p_pi_main = l2(np.mean(EN["duc"], axis=0))
s_lap = np.array([float(p_pi_main @ e) for e in lap_e])
# mẫu riêng cho mic laptop: lấy 5 câu laptop làm mẫu, chấm phần còn lại
split = 5
p_lap = l2(np.mean(lap_e[:split], axis=0))
s_lap_own = np.array([float(p_lap @ e) for e in lap_e[split:]])
s_lap_imp = np.array([float(p_lap @ e) for s in ("ban1", "hue1") for e in EN[s] + WE[s]])
results["cross_mic"] = {
    "laptop_cmds_vs_pi_profile_accept": round(float((s_lap >= THR_CMD).mean()), 4),
    "laptop_cmds_vs_pi_profile_mean": round(float(s_lap.mean()), 3),
    "laptop_cmds_vs_laptop_profile_accept": round(float((s_lap_own >= THR_CMD).mean()), 4),
    "laptop_cmds_vs_laptop_profile_mean": round(float(s_lap_own.mean()), 3),
    "pi_impostors_vs_laptop_profile_max": round(float(s_lap_imp.max()), 3),
    "n_laptop": len(lap_e),
}
print("cross_mic", results["cross_mic"])

out = Path(r"D:\hesta_voice_data\train\results\enroll_strategies.json")
out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
print("→", out)
