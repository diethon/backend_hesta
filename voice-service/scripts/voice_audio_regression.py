"""
HESTA Voice — Test hồi quy bằng GIỌNG THẬT cho Whisper (chế độ edge / Orange Pi).

Ý tưởng: thu âm 1 lần mỗi câu, sau đó chấm lại offline bao nhiêu lần cũng được khi
sửa Whisper/luật sửa lỗi. Bộ câu = (1) câu sinh từ thiết bị/kịch bản ĐANG CÓ trong DB
(bật/tắt/mở/đóng từng thiết bị, chỉnh nhiệt độ/độ sáng/màu, kịch bản) + (2) bộ case chuẩn
scripts/run_voice_test_suite.py (câu đời thường, lỗi STT, hẹn giờ, câu kép, an toàn…).

Chấm theo "Whisper có làm hỏng lệnh không": cùng 1 câu, so kết quả khi đưa CHỮ GỐC vào
pipeline với khi đưa CHỮ WHISPER NGHE ĐƯỢC vào pipeline (cùng thiết bị, cùng hành động,
cùng tham số, cùng thành công/thất bại) → KHỚP / LỆCH. Không phụ thuộc kỳ vọng cũ của DB.

    file WAV → Whisper (cấu hình edge.command_stt) → pipeline.process_text (dispatcher GIẢ)

KHÔNG gửi lệnh nào tới thiết bị thật: chỉ GET danh sách thiết bị/kịch bản từ Spring Boot,
mọi lệnh điều khiển đi vào MockTransport.

    python scripts/voice_audio_regression.py --list                  # xem danh sách câu
    python scripts/voice_audio_regression.py --record                # thu âm các câu chưa có
    python scripts/voice_audio_regression.py --record --only TIMER   # chỉ nhóm có chữ TIMER
    python scripts/voice_audio_regression.py --record --redo TC-012  # thu lại 1 câu
    python scripts/voice_audio_regression.py --eval                  # chấm điểm → docs/VOICE_AUDIO_REGRESSION.md
    python scripts/voice_audio_regression.py --eval --text-only      # chấm bằng chữ gốc (mốc so sánh)

File thu âm: recordings/regression/<TC-xxx>.wav (gitignore — giọng người dùng).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

REC_DIR = ROOT / "recordings" / "regression"
REPORT_MD = ROOT / "docs" / "VOICE_AUDIO_REGRESSION.md"
REPORT_JSON = ROOT / "docs" / "voice_audio_regression.json"


# Cảm biến + bộ điều khiển IR (người dùng nói "điều hòa", không nói "bộ điều khiển điều hòa")
_SENSOR_TYPES = {"TEMP_HUMID_SENSOR", "FLAME_SENSOR", "MOTION_SENSOR", "LUX_SENSOR", "SMOKE_SENSOR", "AC_REMOTE"}


def db_phrases(devs: list[dict], scenes: list[dict]) -> list[tuple[str, str]]:
    """(nhóm, câu) cho mọi thiết bị điều khiển được + kịch bản đang có trong DB."""
    out: list[tuple[str, str]] = []
    for d in devs:
        t, name = d.get("deviceType", ""), (d.get("name") or "").strip()
        if not name or t in _SENSOR_TYPES:
            continue
        cat = f"0. DB {t}"
        room = (d.get("roomName") or "").strip()
        if t == "SMART_PLUG":
            low = f"ổ cắm {room.lower()}".strip() if room else "ổ cắm thông minh"
        else:  # giữ chữ viết hoa ngắn (TV, RGB, LED, DAIKIN), còn lại viết thường như khi nói
            low = " ".join(w if (w.isupper() and len(w) <= 6) else w.lower() for w in name.split())
        if t in {"CURTAIN", "ROLLING_DOOR", "DOOR"}:
            out += [(cat, f"mở {low}"), (cat, f"đóng {low}")]
            if t != "DOOR":
                out.append((cat, f"dừng {low}"))
        else:
            out += [(cat, f"bật {low}"), (cat, f"tắt {low}")]
        if t == "AIR_CONDITIONER":
            out += [(cat, f"chỉnh {low} 25 độ"), (cat, f"tăng nhiệt độ {low} lên 2 độ")]
        if t in {"LIGHT", "LED_RGB"}:
            out.append((cat, f"đặt độ sáng {low} 60 phần trăm"))
        if t == "LED_RGB":
            out += [(cat, f"đổi màu {low} sang màu xanh dương"), (cat, f"bật {low} chế độ thư giãn")]
    for sc in scenes:
        name = (sc.get("name") or "").strip()
        if name:
            out += [("0. DB SCENE", f"bật kịch bản {name.lower()}"), ("0. DB SCENE", f"tắt kịch bản {name.lower()}")]
    return out


def load_cases(devs: list[dict] | None = None, scenes: list[dict] | None = None):
    import run_voice_test_suite as suite
    cases, seen = [], set()
    for i, (cat, phrase) in enumerate(db_phrases(devs or [], scenes or []), start=1):
        if phrase.lower() not in seen:
            seen.add(phrase.lower())
            cases.append({"id": f"DB-{i:03d}", "category": cat, "level": "DB", "phrase": phrase})
    for i, (cat, level, phrase, _ok, exp_desc, _v) in enumerate(suite.build_single_cases(), start=1):
        if phrase.lower() not in seen:
            seen.add(phrase.lower())
            cases.append({"id": f"TC-{i:03d}", "category": cat, "level": level, "phrase": phrase})
    return cases


def _select(cases, only: str):
    if not only:
        return cases
    key = only.lower()
    return [c for c in cases if key in c["category"].lower() or key in c["level"].lower() or key == c["id"].lower()]


def _save_wav(path: Path, audio: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(audio.astype(np.int16).tobytes())


# --------------------------------------------------------------------------- #
# Thu âm
# --------------------------------------------------------------------------- #

def record(cases, cfgs, redo: set[str]) -> None:
    from dataclasses import replace

    from app.audio_gate import AudioGate
    from app.mic_input import MicStream

    gate = AudioGate(replace(cfgs["gate"], max_silence_ms=cfgs["edge"].command_max_silence_ms,
                             preroll_ms=cfgs["edge"].command_preroll_ms))
    mic = MicStream(cfgs["mic"])
    todo = [c for c in cases if c["id"] in redo or not (REC_DIR / f"{c['id']}.wav").exists()]
    print(f"Mic index={mic.device} — cần thu {len(todo)}/{len(cases)} câu. "
          f"Enter = thu, s = bỏ qua, q = thoát. Nói tự nhiên, cách mic như khi dùng thật.\n")
    with mic:
        for n, c in enumerate(todo, 1):
            while True:
                ans = input(f"[{n}/{len(todo)}] {c['id']} ({c['category']})\n   NÓI: «{c['phrase']}»  [Enter/s/q] ").strip().lower()
                if ans == "q":
                    return
                if ans == "s":
                    break
                mic.flush()
                gate.reset()
                audio, end = None, time.monotonic() + 8.0
                while time.monotonic() < end:
                    ch = mic.read(timeout=1.0)
                    if ch is None:
                        continue
                    gate.feed(ch)
                    if gate.is_speech_complete():
                        audio = gate.get_audio()
                        break
                if audio is None or len(audio) < 0.3 * 16000:
                    print("   ⚠️  Không nghe rõ, thu lại.")
                    continue
                _save_wav(REC_DIR / f"{c['id']}.wav", audio)
                (REC_DIR / f"{c['id']}.txt").write_text(c["phrase"], encoding="utf-8")
                print(f"   ✓ {len(audio) / 16000:.1f}s")
                break


# --------------------------------------------------------------------------- #
# Chấm điểm
# --------------------------------------------------------------------------- #

def _wer(ref: str, hyp: str) -> float:
    try:
        import jiwer

        from app.text_normalize import strip_vietnamese_tones  # noqa: F401
        norm = lambda s: " ".join(s.lower().replace(",", " ").replace(".", " ").replace("?", " ").split())  # noqa: E731
        return float(jiwer.wer(norm(ref), norm(hyp) or "∅"))
    except Exception:
        return float("nan")


def _outcome(pipe, dispatched, suite, real_devs, real_scenes, text: str, snap: bool = False):
    dispatched.clear()
    pipe.dialogue_state.clear()
    t0 = time.perf_counter()
    res = pipe.process_text(text, snap=snap)
    ms = (time.perf_counter() - t0) * 1000
    targets = sorted(
        (suite.resolve_target_name(p, real_devs, real_scenes), b.get("action") or "EXEC",
         json.dumps(b.get("parameters"), sort_keys=True, ensure_ascii=False))
        for p, b in dispatched
    )
    # Hẹn giờ: chưa dispatch ngay → so cả câu trả lời đã chuẩn hoá số giây
    timer_sig = ""
    if "hẹn giờ" in (res.message or "").lower():
        timer_sig = res.message
    return res, targets, timer_sig, ms


def evaluate(cases, cfgs, text_only: bool, real_devs, real_scenes) -> dict:
    import run_voice_test_suite as suite

    from app.stt import SpeechToText

    pipe, dispatched = suite.build_pipeline(real_devs, real_scenes)
    by_phrase = {c["phrase"].lower(): c for c in cases}
    wavs = sorted(REC_DIR.glob("*.wav"))
    wanted_ids = {c["id"] for c in cases}
    if not text_only:
        wavs = [w for w in wavs if w.stem in wanted_ids or not wanted_ids]
    stt = None
    if not text_only:
        if not wavs:
            print("Chưa có file thu âm. Chạy --record trước.")
            return {"rows": []}
        stt = SpeechToText(cfgs["command_stt"])
        stt.load_model()

    items = ([(c["id"], c["phrase"], None) for c in cases] if text_only else
             [(w.stem, (w.with_suffix(".txt").read_text(encoding="utf-8").strip()
                        if w.with_suffix(".txt").exists() else ""), w) for w in wavs])
    rows = []
    for cid, phrase, wav in items:
        if not phrase:
            continue
        c = by_phrase.get(phrase.lower(), {"category": "?", "level": "?"})
        ref_res, ref_targets, ref_timer, _ = _outcome(pipe, dispatched, suite, real_devs, real_scenes, phrase)
        if text_only:
            transcript, stt_ms = phrase, 0.0
            res, targets, timer_sig, pipe_ms = ref_res, ref_targets, ref_timer, 0.0
            match = True
        else:
            with wave.open(str(wav), "rb") as w:
                audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            t0 = time.perf_counter()
            transcript = stt.transcribe(audio).text
            stt_ms = (time.perf_counter() - t0) * 1000
            # giống edge thật: server được phép "bắt dính" câu Whisper nghe sai (fuzzySnap=True)
            res, targets, timer_sig, pipe_ms = _outcome(pipe, dispatched, suite, real_devs, real_scenes,
                                                        transcript, snap=True)
            match = (res.success == ref_res.success and res.error_code == ref_res.error_code
                     and targets == ref_targets and timer_sig == ref_timer)
        rows.append({
            "id": cid, "category": c["category"], "level": c["level"],
            "phrase": phrase, "transcript": transcript, "polished": res.transcript,
            "wer": 0.0 if text_only else _wer(phrase, transcript),
            "passed": match, "ref_message": ref_res.message, "message": res.message,
            "ref_success": ref_res.success, "error_code": res.error_code,
            "targets": [f"{n} [{a}]" for n, a, _ in targets],
            "stt_ms": round(stt_ms), "pipeline_ms": round(pipe_ms, 1),
        })
        if text_only:
            print(f"{'✅' if ref_res.success else '⚠️ '} {cid} «{phrase}» ⇒ {ref_res.message[:80]}")
        else:
            mark = "✅" if match else "❌"
            print(f"{mark} {cid} [STT {stt_ms:4.0f}ms + xử lý {pipe_ms:3.0f}ms] «{phrase}» → «{transcript}»"
                  + ("" if match else f"  ⇒ {res.message[:70]}"))
    pipe.timer_manager.stop_all()
    return {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "mode": "text" if text_only else "audio",
            "stt": None if text_only else {
                "engine": cfgs["command_stt"].engine,
                "model": (cfgs["command_stt"].model_dir if cfgs["command_stt"].engine == "sherpa_zipformer"
                          else cfgs["command_stt"].model_size),
                "cpu_threads": cfgs["command_stt"].cpu_threads,
                "decoding": (cfgs["command_stt"].decoding_method if cfgs["command_stt"].engine == "sherpa_zipformer"
                             else f"beam={cfgs['command_stt'].beam_size}"),
            },
            "rows": rows}


def write_report(data: dict) -> None:
    rows = data["rows"]
    if not rows:
        print("Chưa có bản ghi nào để chấm.")
        return
    total = len(rows)
    ok = sum(r["passed"] for r in rows)
    by_cat: dict[str, list] = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)
    stt = [r["stt_ms"] for r in rows if r["stt_ms"]]
    wers = [r["wer"] for r in rows if r["wer"] == r["wer"]]
    lines = [
        f"# Báo cáo test giọng thật — {data['mode']} ({data['generated_at']})",
        "",
        f"- Cấu hình STT: `{data['stt']}`" if data["stt"] else "- Chế độ: chấm bằng chữ gốc (mốc so sánh, không qua Whisper)",
        (f"- **Whisper giữ đúng lệnh: {ok}/{total} ({100 * ok / total:.0f}%)** "
         "(kết quả từ chữ Whisper nghe được trùng với kết quả từ chữ gốc)") if data["mode"] == "audio" else
        f"- Câu chữ gốc được server xử lý thành công: {sum(r['ref_success'] for r in rows)}/{total} "
        "(câu từ chối có chủ đích như phủ định / ngoài phạm vi sẽ không thành công)",
    ]
    if stt:
        lines.append(f"- Thời gian Whisper: trung bình {statistics.mean(stt):.0f} ms, "
                     f"p95 {np.percentile(stt, 95):.0f} ms (máy chạy test, không phải Pi)")
    if wers and data["mode"] == "audio":
        lines.append(f"- WER trung bình (so với câu gốc, sau khi bỏ dấu câu): {statistics.mean(wers):.2f}")
    lines += ["", "| Nhóm | Khớp |", "|---|---|"]
    for cat, rs in sorted(by_cat.items()):
        lines.append(f"| {cat} | {sum(r['passed'] for r in rs)}/{len(rs)} |")
    fails = [r for r in rows if not r["passed"]]
    if fails:
        lines += ["", "## Câu Whisper làm hỏng", "",
                  "| ID | Câu gốc | Whisper nghe | Sau sửa lỗi | Phản hồi (Whisper) | Phản hồi đúng (chữ gốc) |",
                  "|---|---|---|---|---|---|"]
        for r in fails:
            lines.append(f"| {r['id']} | {r['phrase']} | {r['transcript']} | {r['polished']} | "
                         f"{r['message'][:70]} | {r['ref_message'][:70]} |")
    REPORT_MD.parent.mkdir(parents=True, exist_ok=True)
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    REPORT_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nĐạt {ok}/{total}. Báo cáo: {REPORT_MD}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "voice_config.yaml"))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--text-only", action="store_true")
    ap.add_argument("--only", default="", help="lọc theo tên nhóm/mức/ID, VD: TIMER, SCENE, TC-012")
    ap.add_argument("--redo", default="", help="danh sách ID thu lại, cách nhau dấu phẩy")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    os.chdir(ROOT)

    from dotenv import load_dotenv

    from app.edge_runner import build_configs
    load_dotenv()
    cfgs = build_configs(yaml.safe_load(open(args.config, encoding="utf-8")))
    import run_voice_test_suite as suite
    inv_cache = REC_DIR / "inventory.json"   # bản sao danh sách thiết bị để chấm khi Spring Boot tắt
    try:
        real_devs, real_scenes = suite.fetch_real_inventory()  # chỉ GET
        REC_DIR.mkdir(parents=True, exist_ok=True)
        inv_cache.write_text(json.dumps({"devices": real_devs, "scenes": real_scenes}, ensure_ascii=False),
                             encoding="utf-8")
    except Exception as e:
        if inv_cache.exists():
            inv = json.loads(inv_cache.read_text(encoding="utf-8"))
            real_devs, real_scenes = inv["devices"], inv["scenes"]
            print(f"ℹ️  Spring Boot không chạy — dùng danh sách thiết bị đã lưu ({inv_cache.name}).")
        else:
            print(f"⚠️  Không lấy được thiết bị từ Spring Boot ({e}). Chỉ dùng bộ case chuẩn.")
            real_devs, real_scenes = [], []
    cases = _select(load_cases(real_devs, real_scenes), args.only)

    if args.list or not (args.record or args.eval):
        for c in cases:
            have = "🎙" if (REC_DIR / f"{c['id']}.wav").exists() else "  "
            print(f"{have} {c['id']}  {c['category']:<40} «{c['phrase']}»")
        print(f"\n{len(cases)} câu. 🎙 = đã thu.")
        return
    if args.record:
        redo = {x.strip().upper() for x in args.redo.split(",") if x.strip()}
        record(cases, cfgs, redo)
    if args.eval:
        if not real_devs:
            print("Cần Spring Boot đang chạy để chấm (lấy danh sách thiết bị).")
            return
        write_report(evaluate(cases, cfgs, args.text_only, real_devs, real_scenes))


if __name__ == "__main__":
    main()
