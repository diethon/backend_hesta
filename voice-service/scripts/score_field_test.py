"""
HESTA Voice — Chấm bộ thử thực địa (đề scripts/field_test_spec.py, thu bằng collect_eval_set.py --only field|field2).

Chỉ đọc file thu âm và chạy offline: KHÔNG gửi lệnh tới thiết bị thật (pipeline dùng dispatcher giả),
không sửa số. Mọi con số trong báo cáo là kết quả đo của lần chạy này.

  1. Lệnh — mỗi model STT × fuzzy (snap) tắt/bật, so với ĐÁP ÁN viết tay:
        A0 = model gốc, fuzzy tắt   A = model gốc, fuzzy bật
        C0 = model fine-tune, tắt   C = model fine-tune, bật
     kèm mốc "chữ gốc" (đưa đúng câu mẫu vào pipeline → đo riêng lỗi hiểu lệnh) và WER.
  2. Wake word — mỗi câu "Hét ta ơi" chạy qua đúng đường edge (lớp 1 DTW + lớp 2 STT), chưa xét giọng.
  3. Giọng chủ nhà — lần lượt coi từng người là chủ nhà (đăng ký 3 câu + 5 câu gọi đầu như trên web),
     chấm câu gọi còn lại của chính họ (chủ nhà) và toàn bộ câu gọi của người khác (người lạ).
  4. Wake nhầm — đếm số lần thức dậy trên file nền dài (recordings/eval_set/_background/*.wav).

    python scripts/score_field_test.py                                   # mọi người có file fcmd_*
    python scripts/score_field_test.py --speakers hue2,qb1 --skip wake,background
    python scripts/score_field_test.py --base models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20 \\
        --ft models/stt/hesta-zipformer-vi-ft2-2026-12-11 --threshold 0.63

Báo cáo: docs/FIELD_TEST_REPORT.md + docs/field_test_report.json
"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import statistics
import sys
import tempfile
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from field_test_spec import BY_ID, CATEGORY_NAMES, CONDITIONS, FIELD_COMMANDS, judge  # noqa: E402

EVAL_DIR = ROOT / "recordings" / "eval_set"
REPORT_MD = ROOT / "docs" / "FIELD_TEST_REPORT.md"
REPORT_JSON = ROOT / "docs" / "field_test_report.json"
DEFAULT_BASE = "models/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20"
DEFAULT_FT = "models/stt/hesta-zipformer-vi-ft2-2026-12-11"
HOME_ID = "37fd02b2-e87c-4e73-86fb-df5b70e97fb2"   # nhà mẫu (nhà của Đức) mà Pi phục vụ
WAKE_ENROLL = 5          # 5 câu gọi đầu dùng để đăng ký (giống web), phần còn lại để chấm
SR = 16000


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def load_meta(folder: Path) -> list[dict]:
    p = folder / "meta.jsonl"
    if not p.exists():
        return []
    rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    # exclude.txt: file người thu báo lỗi khi thu (mỗi dòng "tên_file.wav  # lý do") → không chấm
    ex = folder / "exclude.txt"
    skip = {l.split("#")[0].strip() for l in ex.read_text(encoding="utf-8").splitlines()} - {""} if ex.exists() else set()
    if skip:
        print(f"  {folder.name}: bỏ {len(skip)} file theo exclude.txt: {', '.join(sorted(skip))}")
    return [r for r in rows if r["file"] not in skip]


def pct(a: int, b: int) -> str:
    return f"{a}/{b} ({100 * a / b:.1f}%)" if b else "—"


# --------------------------------------------------------------------------- #
# 1. Lệnh
# --------------------------------------------------------------------------- #

def _wer(ref: str, hyp: str) -> tuple[int, int]:
    """(số lỗi từ, số từ câu mẫu) — cộng dồn để ra WER tổng (không lấy trung bình WER từng câu)."""
    from compare_stt_models import edits, norm
    r, h = norm(ref), norm(hyp)
    return edits(r, h), len(r)


def load_inventory(home_id: str) -> tuple[list[dict], list[dict]]:
    """Thiết bị/kịch bản của ĐÚNG 1 nhà (như Pi đã gắn HESTA_HOME_ID), không lẫn thiết bị nhà khác."""
    inv = json.loads((ROOT / "recordings" / "regression" / "inventory.json").read_text(encoding="utf-8"))
    if not home_id:
        return inv["devices"], inv["scenes"]
    return ([d for d in inv["devices"] if d.get("homeId") == home_id],
            [x for x in inv["scenes"] if x.get("homeId") == home_id])


def score_commands(items: list[dict], cfgs: dict, models: dict[str, str], home_id: str) -> dict:
    import run_voice_test_suite as suite
    from voice_audio_regression import _outcome

    from app.stt import SpeechToText

    devs, scenes = load_inventory(home_id)
    pipe, disp = suite.build_pipeline(devs, scenes)

    def run(text: str, snap: bool) -> tuple[bool, str, str]:
        res, targets, _, _ = _outcome(pipe, disp, suite, devs, scenes, text, snap=snap)
        pipe.timer_manager.stop_all()   # mỗi câu độc lập: không để hẹn giờ dồn tới giới hạn 20/nhà
        t = [(n, a, json.loads(p) or {}) for n, a, p in targets]
        return (*judge(BY_ID[it_id], t, res.message, res.success), res.message)

    rows = []
    text_cache: dict[str, tuple] = {}
    for it in items:
        it_id = it["case_id"]
        if it_id not in text_cache:
            text_cache[it_id] = run(it["text"], False)
        ok, why, msg = text_cache[it_id]
        rows.append({**{k: it[k] for k in ("speaker", "province", "cond", "file", "case_id", "text", "group")},
                     "category": BY_ID[it_id]["category"], "text_ok": ok, "text_reason": why})

    for tag, model_dir in models.items():
        sc = copy.deepcopy(cfgs["command_stt"])
        sc.model_dir = model_dir
        stt = SpeechToText(sc)
        stt.load_model()
        print(f"\n== STT {tag}: {model_dir}")
        for row, it in zip(rows, items):
            it_id = it["case_id"]
            t0 = time.perf_counter()
            hyp = stt.transcribe(read_wav(it["path"])).text
            ms = (time.perf_counter() - t0) * 1000
            e, n = _wer(it["text"], hyp)
            row[f"{tag}_hyp"], row[f"{tag}_err"], row[f"{tag}_words"], row[f"{tag}_ms"] = hyp, e, n, round(ms)
            for snap in (False, True):
                ok, why, msg = run(hyp, snap)
                key = f"{tag}_{'fz' if snap else 'nofz'}"
                row[f"{key}_ok"], row[f"{key}_reason"], row[f"{key}_msg"] = ok, why, msg[:120]
            print(f"  {'✅' if row[f'{tag}_fz_ok'] else '❌'} {it['speaker']}/{it['file']} «{it['text']}» → «{hyp}»")
        stt.unload_model()
    pipe.timer_manager.stop_all()
    return {"rows": rows}


# --------------------------------------------------------------------------- #
# 2 + 4. Wake word qua đúng đường edge (không loa, không server)
# --------------------------------------------------------------------------- #

class _Mic:
    def __init__(self, audio: np.ndarray, chunk: int):
        self.chunks = [audio[i:i + chunk] for i in range(0, len(audio), chunk)]
        self.device = "offline"
        self.empty = 0
        self.on_exhausted = None

    def read(self, timeout=1.0):
        if self.chunks:
            return self.chunks.pop(0)
        self.empty += 1
        if self.empty > 3 and self.on_exhausted:
            self.on_exhausted()
        return None

    def flush(self):
        pass

    def muted(self):
        from contextlib import nullcontext
        return nullcontext()


def make_wake_runner(cfgs: dict, template, wake_stt, cmd_stt):
    from app.edge_runner import EdgeRunner

    class Counter(EdgeRunner):
        wakes: list[float] = []

        def _mark(self):
            pos = (self._fed - sum(len(c) for c in self.mic.chunks)) / SR
            self.wakes.append(round(pos, 1))

        def listen_and_handle(self):       # đã thức dậy (đáp "Dạ" rồi chờ lệnh)
            self._mark()

        def handle_command(self, text, **kw):   # thức dậy kèm lệnh liền câu
            self._mark()
            return None

        def play(self, data):
            pass

        def ready_audio(self):
            return b""

    edge = copy.deepcopy(cfgs["edge"])
    edge.save_command_audio = ""
    r = Counter(_Mic(np.zeros(0, np.int16), 1), wake_stt, cmd_stt, None, None, edge,
                cfgs["wake"], cfgs["gate"], template_detector=template, verify_cfg=cfgs["verify"], speaker=None)
    return r


def count_wakes(runner, audio: np.ndarray, chunk: int) -> list[float]:
    runner.mic = _Mic(audio, chunk)
    runner._fed = len(audio)
    runner.wakes = []
    runner._last_wake = -1e9
    runner._stop.clear()
    runner.mic.on_exhausted = runner.stop
    while not runner._stop.is_set() and runner.mic.chunks:
        runner.step_idle()
    return runner.wakes


def _person_templates(clips: list[Path]) -> list[np.ndarray]:
    """Giống web (SpeakerAdminStore.install_templates): 3 câu gọi có độ dài gần trung vị làm mẫu DTW."""
    from app.speaker_admin import TEMPLATES_PER_PERSON
    segs = [a for a in (read_wav(p) for p in clips) if len(a) >= 0.4 * SR]
    if not segs:
        return []
    med = float(np.median([len(a) for a in segs]))
    return sorted(segs, key=lambda a: abs(len(a) - med))[:TEMPLATES_PER_PERSON]


def score_wake(items: list[dict], backgrounds: list[Path], cfgs: dict, do_wake: bool, do_bg: bool,
               stt_model: str) -> dict:
    from app.stt import SpeechToText
    from app.wake_template import TemplateWakeDetector, mfcc

    template = TemplateWakeDetector(cfgs["template"], base_dir=ROOT)
    # Bỏ mẫu của những người đã đăng ký trên máy này (enrolled/) để không lẫn vào kết quả
    template.templates = [(n, c) for n, c in template.templates if not n.replace("\\", "/").startswith("enrolled/")]
    base_templates = list(template.templates)
    sc = copy.deepcopy(cfgs["command_stt"])
    sc.model_dir = stt_model          # lớp 2 dùng model STT của edge (trên Pi: bản fine-tune)
    wake_stt, cmd_stt = SpeechToText(cfgs["wake_stt"]), SpeechToText(sc)
    cmd_stt.load_model()
    runner = make_wake_runner(cfgs, template, wake_stt, cmd_stt)
    chunk = int(cfgs["gate"].sample_rate * cfgs["gate"].chunk_ms / 1000)
    pad_a, pad_b = np.zeros(int(0.8 * SR), np.int16), np.zeros(int(1.5 * SR), np.int16)
    out = {"templates": len(base_templates), "layer2_model": stt_model, "rows": [], "background": []}
    if do_wake:
        print(f"\n== Wake word ({len(items)} câu)")
        by_spk: dict[str, list[dict]] = {}
        for it in items:
            by_spk.setdefault(it["speaker"], []).append(it)
        for spk, its in by_spk.items():
            # (a) chưa đăng ký: chỉ mẫu chung; (b) sau "Thêm giọng" trên web: thêm 3 mẫu của chính người đó
            #     lấy từ 5 câu gọi đầu, chấm các câu còn lại
            own = [mfcc(a).ceps for a in _person_templates([i["path"] for i in its[:WAKE_ENROLL]])]
            for stage, tpls, test in (("chua_dang_ky", base_templates, its),
                                      ("sau_dang_ky", base_templates + [(f"{spk}_{k}", c) for k, c in enumerate(own)],
                                       its[WAKE_ENROLL:])):
                template.templates = list(tpls)
                for it in test:
                    woke = bool(count_wakes(runner, np.concatenate([pad_a, read_wav(it["path"]), pad_b]), chunk))
                    out["rows"].append({"speaker": spk, "province": it["province"], "file": it["file"],
                                        "stage": stage, "woke": woke})
            for stage in ("chua_dang_ky", "sau_dang_ky"):
                rs = [r for r in out["rows"] if r["speaker"] == spk and r["stage"] == stage]
                print(f"  {spk} {stage}: thức {sum(r['woke'] for r in rs)}/{len(rs)}")
        template.templates = list(base_templates)
    if do_bg:
        for bg in backgrounds:
            audio = read_wav(bg)
            hours = len(audio) / SR / 3600
            t0 = time.perf_counter()
            w = count_wakes(runner, audio, chunk)
            out["background"].append({"file": bg.name, "minutes": round(hours * 60, 1), "wakes": len(w),
                                      "per_hour": round(len(w) / hours, 2) if hours else None, "at_s": w,
                                      "replay_s": round(time.perf_counter() - t0, 1)})
            print(f"  nền {bg.name}: {len(w)} lần thức trong {hours * 60:.1f} phút")
    return out


# --------------------------------------------------------------------------- #
# 3. Giọng chủ nhà (đăng ký như web, ngưỡng wake_print_threshold)
# --------------------------------------------------------------------------- #

def score_speaker(by_speaker: dict[str, dict], cfgs: dict, threshold: float | None) -> dict:
    from app.speaker_verify import SpeakerVerifier

    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        base = copy.deepcopy(cfgs["speaker"])
        base.store_path = str(Path(tmp) / "vp.json")
        if threshold is not None:
            base.wake_print_threshold = threshold
        v = SpeakerVerifier(base)
        thr = v.config.wake_print_threshold
        print(f"\n== Giọng chủ nhà (ngưỡng {thr})")
        for owner, d in by_speaker.items():
            if len(d["enroll"]) < 2 or len(d["wake"]) <= WAKE_ENROLL:
                continue
            for name in list(v.speakers):
                v.remove(name)
            v.enroll(owner, [read_wav(p) for p in d["enroll"]])
            v.enroll(owner, [read_wav(p) for p in d["wake"][:WAKE_ENROLL]], wake=True)
            for spk, e in by_speaker.items():
                clips = e["wake"][WAKE_ENROLL:] if spk == owner else e["wake"]
                for p in clips:
                    r = v.verify_wake(read_wav(p))
                    rows.append({"owner": owner, "speaker": spk, "file": p.name, "role": "owner" if spk == owner
                                 else "impostor", "score": round(float(r.scores.get(owner, r.score)), 4)})
            own = [r for r in rows if r["owner"] == owner and r["role"] == "owner"]
            imp = [r for r in rows if r["owner"] == owner and r["role"] == "impostor"]
            print(f"  chủ nhà {owner}: nhận {sum(r['score'] >= thr for r in own)}/{len(own)}, "
                  f"người lạ lọt {sum(r['score'] >= thr for r in imp)}/{len(imp)}")
    return {"threshold": thr, "rows": rows}


def eer(own: list[float], imp: list[float]) -> tuple[float, float]:
    if not own or not imp:
        return float("nan"), float("nan")
    best = (2.0, 0.0)
    for t in sorted(set(own + imp)):
        frr = sum(s < t for s in own) / len(own)
        far = sum(s >= t for s in imp) / len(imp)
        if abs(frr - far) < best[0]:
            best = (abs(frr - far), t, (frr + far) / 2)
    return best[2], best[1]


# --------------------------------------------------------------------------- #
# Báo cáo
# --------------------------------------------------------------------------- #

def write_report(data: dict) -> None:
    L = [f"# Báo cáo thử thực địa HESTA Voice ({data['generated_at']})", "",
         "Số đo thật từ file thu âm, chấm offline bằng `scripts/score_field_test.py`; đề và đáp án trong "
         "`scripts/field_test_spec.py`.", "",
         "Người tham gia: " + ", ".join(f"{s} ({p or '?'})" for s, p in data["speakers"].items()), ""]
    for c, desc in CONDITIONS.items():
        L.append(f"- Điều kiện {c}: {desc}")
    cmd = data.get("commands")
    if cmd and cmd["rows"]:
        rows, tags = cmd["rows"], list(data["models"])
        L += ["", "## 1. Hiểu đúng lệnh", "",
              f"- Mốc chữ gốc (đưa đúng câu mẫu vào pipeline, không qua STT): "
              f"{pct(sum(r['text_ok'] for r in rows), len(rows))} — phần còn thiếu là lỗi hiểu lệnh, không phải lỗi nghe.",
              "", "- WER = tỉ lệ lỗi từ. Câu lỗi từ = câu STT nghe sai ít nhất 1 từ. "
              "“Lỗi từ nhưng vẫn đúng lệnh” = câu nghe sai từ mà hệ thống vẫn thực hiện đúng (nhờ fuzzy/NLU). "
              "Sai lệnh = hệ thống làm sai hoặc không làm.", "",
              "| Cấu hình | Model | Fuzzy | WER | Câu lỗi từ | Lỗi từ nhưng vẫn đúng lệnh | Đúng lệnh | Sai lệnh |",
              "|---|---|---|---|---|---|---|---|"]
        names = {"base": ("A", "gốc"), "ft": ("C", "fine-tune")}
        for tag in tags:
            e = sum(r[f"{tag}_err"] for r in rows)
            n = sum(r[f"{tag}_words"] for r in rows)
            letter, label = names.get(tag, (tag, tag))
            werr = [r for r in rows if r[f"{tag}_err"] > 0]
            for fz, suffix in (("nofz", "0"), ("fz", "")):
                ok = sum(r[f"{tag}_{fz}_ok"] for r in rows)
                L.append(f"| {letter}{suffix} | {label} | {'bật' if fz == 'fz' else 'tắt'} | {e / n:.3f} | "
                         f"{pct(len(werr), len(rows))} | {pct(sum(r[f'{tag}_{fz}_ok'] for r in werr), len(werr))} | "
                         f"{pct(ok, len(rows))} | {pct(len(rows) - ok, len(rows))} |")
        if data.get("seen_in_training"):
            L += ["", f"Giọng đã có trong dữ liệu fine-tune: {', '.join(data['seen_in_training'])} — xem dòng "
                  "“chua_nghe” để đánh giá công bằng (người model chưa từng nghe)."]
        for title, key in (("nhóm người (đã/chưa có trong dữ liệu train)", "group"), ("điều kiện", "cond"),
                           ("người nói", "speaker"), ("tỉnh", "province"),
                           ("nhóm lệnh", "category")):
            vals = sorted({r[key] for r in rows})
            L += ["", f"### Theo {title}", "", "| " + title.capitalize() + " | Chữ gốc | "
                  + " | ".join(f"{names.get(t, (t,))[0]}0 | {names.get(t, (t,))[0]}" for t in tags) + " |",
                  "|---|---|" + "---|---|" * len(tags)]
            for v in vals:
                rs = [r for r in rows if r[key] == v]
                label = CATEGORY_NAMES.get(v, v) if key == "category" else v
                cells = [pct(sum(r["text_ok"] for r in rs), len(rs))]
                for t in tags:
                    cells += [pct(sum(r[f"{t}_nofz_ok"] for r in rs), len(rs)),
                              pct(sum(r[f"{t}_fz_ok"] for r in rs), len(rs))]
                L.append(f"| {label} | " + " | ".join(cells) + " |")
        last = tags[-1]
        fails = [r for r in rows if not r[f"{last}_fz_ok"]]
        if fails:
            L += ["", f"### Câu sai ở cấu hình cuối ({names.get(last, (last,))[0]})", "",
                  "| Người | File | Câu mẫu | STT nghe | Lý do |", "|---|---|---|---|---|"]
            L += [f"| {r['speaker']} | {r['file']} | {r['text']} | {r[f'{last}_hyp']} | {r[f'{last}_fz_reason']} |"
                  for r in fails]
    wk = data.get("wake")
    if wk and wk["rows"]:
        rs = wk["rows"]
        a = [r for r in rs if r["stage"] == "chua_dang_ky"]
        b = [r for r in rs if r["stage"] == "sau_dang_ky"]
        L += ["", "## 2. Nhận wake word “Hét ta ơi” (lớp 1 + lớp 2, chưa xét giọng)", "",
              f"Mẫu chung: {wk['templates']} mẫu (không tính mẫu của người đã đăng ký trên máy). "
              f"“Sau đăng ký” = thêm 3 mẫu DTW lấy từ {WAKE_ENROLL} câu gọi đầu của chính người đó (như nút Thêm giọng), "
              "chấm các câu còn lại.", "",
              f"- Chưa đăng ký: {pct(sum(r['woke'] for r in a), len(a))}",
              f"- Sau đăng ký: {pct(sum(r['woke'] for r in b), len(b))}", "",
              "| Người | Tỉnh | Chưa đăng ký | Sau đăng ký |", "|---|---|---|---|"]
        for spk in sorted({r["speaker"] for r in rs}):
            sa = [r for r in a if r["speaker"] == spk]
            sb = [r for r in b if r["speaker"] == spk]
            L.append(f"| {spk} | {(sa or sb)[0]['province']} | {pct(sum(r['woke'] for r in sa), len(sa))} | "
                     f"{pct(sum(r['woke'] for r in sb), len(sb))} |")
    sp = data.get("speaker")
    if sp and sp["rows"]:
        thr, rs = sp["threshold"], sp["rows"]
        own = [r["score"] for r in rs if r["role"] == "owner"]
        imp = [r["score"] for r in rs if r["role"] == "impostor"]
        e, t = eer(own, imp)
        L += ["", f"## 3. Xác thực giọng chủ nhà (ngưỡng {thr})", "",
              f"Mỗi người lần lượt làm chủ nhà: đăng ký 3 câu dài + {WAKE_ENROLL} câu gọi đầu, chấm các câu gọi còn lại "
              "của họ và mọi câu gọi của người khác.", "",
              f"- Chủ nhà được nhận: {pct(sum(s >= thr for s in own), len(own))}",
              f"- Người lạ lọt: {pct(sum(s >= thr for s in imp), len(imp))}",
              f"- EER: {100 * e:.1f}% tại ngưỡng {t:.3f}",
              f"- Điểm chủ nhà: thấp nhất {min(own):.3f}, trung vị {statistics.median(own):.3f}; "
              f"người lạ: cao nhất {max(imp):.3f}, trung vị {statistics.median(imp):.3f}", "",
              "| Chủ nhà | Nhận chủ nhà | Người lạ lọt | Người lạ điểm cao nhất (ai) |", "|---|---|---|---|"]
        for o in sorted({r["owner"] for r in rs}):
            ow = [r for r in rs if r["owner"] == o and r["role"] == "owner"]
            im = [r for r in rs if r["owner"] == o and r["role"] == "impostor"]
            top = max(im, key=lambda r: r["score"]) if im else None
            L.append(f"| {o} | {pct(sum(r['score'] >= thr for r in ow), len(ow))} | "
                     f"{pct(sum(r['score'] >= thr for r in im), len(im))} | "
                     + (f"{top['score']:.3f} ({top['speaker']})" if top else "—") + " |")
    if wk and wk["background"]:
        L += ["", "## 4. Wake nhầm khi không ai gọi", "", "| File nền | Thời lượng | Số lần thức | Mỗi giờ |",
              "|---|---|---|---|"]
        L += [f"| {b['file']} | {b['minutes']} phút | {b['wakes']} | {b['per_hour']} |" for b in wk["background"]]
        L.append("")
        L.append("Ghi chú: phát lại nhanh hơn thời gian thực nên thời gian nghỉ giữa 2 lần wake (cooldown) gần như "
                 "không có tác dụng — số đếm có thể cao hơn thực tế một chút, không thấp hơn.")
    REPORT_MD.parent.mkdir(parents=True, exist_ok=True)
    REPORT_MD.write_text("\n".join(L) + "\n", encoding="utf-8")
    REPORT_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\nBáo cáo: {REPORT_MD}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "voice_config.yaml"))
    ap.add_argument("--root", default=str(EVAL_DIR))
    ap.add_argument("--speakers", default="", help="tên thư mục, cách nhau dấu phẩy (mặc định: ai có fcmd_*)")
    ap.add_argument("--base", default=DEFAULT_BASE, help="model STT gốc (A0/A)")
    ap.add_argument("--ft", default=DEFAULT_FT, help="model STT fine-tune (C0/C)")
    ap.add_argument("--threshold", type=float, default=None, help="ngưỡng giọng (mặc định theo config)")
    ap.add_argument("--home-id", default=HOME_ID, help="chỉ dùng thiết bị của nhà này ('' = mọi nhà)")
    ap.add_argument("--seen", default="", help="người có giọng nằm trong dữ liệu fine-tune (báo cáo tách riêng), VD: duc")
    ap.add_argument("--skip", default="", help="bỏ phần: cmd,wake,speaker,background")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    os.chdir(ROOT)
    from dotenv import load_dotenv

    from app.edge_runner import build_configs
    load_dotenv()
    cfgs = build_configs(yaml.safe_load(open(args.config, encoding="utf-8")))
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    root = Path(args.root)
    wanted = {s.strip() for s in args.speakers.split(",") if s.strip()}

    cmd_items, wake_items, by_speaker, speakers = [], [], {}, {}
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_")):
        if wanted and folder.name not in wanted:
            continue
        meta = load_meta(folder)
        if not any(m["part"] in ("fcmd", "fcmd2") for m in meta):
            continue
        prov = next((m.get("province") for m in meta if m.get("province")), "")
        speakers[folder.name] = prov
        d = by_speaker.setdefault(folder.name, {"enroll": [], "wake": []})
        for m in sorted(meta, key=lambda m: m["file"]):
            path = folder / m["file"]
            if not path.exists():
                continue
            base = {"speaker": folder.name, "province": prov, "file": m["file"], "path": path}
            if m["part"] in ("fcmd", "fcmd2") and m.get("case_id") in BY_ID:
                cmd_items.append({**base, "case_id": m["case_id"], "text": BY_ID[m["case_id"]]["text"],
                                  "cond": "c1" if m["part"] == "fcmd" else "c2"})
            elif m["part"] == "wake":
                wake_items.append(base)
                d["wake"].append(path)
            elif m["part"] == "enroll":
                d["enroll"].append(path)
    if not speakers:
        sys.exit(f"Không thấy ai có file fcmd_* trong {root}")
    print(f"Người nói: {speakers} — {len(cmd_items)} lệnh, {len(wake_items)} câu gọi")

    models = {"base": args.base, "ft": args.ft}
    seen = {s.strip() for s in args.seen.split(",") if s.strip()}
    for it in cmd_items:
        it["group"] = "da_nghe" if it["speaker"] in seen else "chua_nghe"
    data = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "speakers": speakers, "models": models,
            "home_id": args.home_id,
            "seen_in_training": sorted(seen),
            "n_commands_in_spec": len(FIELD_COMMANDS)}
    if "cmd" not in skip:
        data["commands"] = score_commands(cmd_items, cfgs, models, args.home_id)
    if not {"wake", "background"} <= skip:
        bgs = sorted((root / "_background").glob("*.wav")) if (root / "_background").is_dir() else []
        data["wake"] = score_wake(wake_items, bgs, cfgs, "wake" not in skip, "background" not in skip, args.ft)
    if "speaker" not in skip:
        data["speaker"] = score_speaker(by_speaker, cfgs, args.threshold)
    for it in data.get("commands", {}).get("rows", []):
        it.pop("path", None)
    write_report(data)


if __name__ == "__main__":
    main()
