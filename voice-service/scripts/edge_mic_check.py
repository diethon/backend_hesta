"""
Kiểm tra mic + wake word trên máy thật (Orange Pi hoặc PC), KHÔNG gọi server.

    python scripts/edge_mic_check.py --list                 # liệt kê thiết bị âm thanh
    python scripts/edge_mic_check.py --levels 10            # đo RMS 10s để chỉnh audio_gate.rms_threshold
    python scripts/edge_mic_check.py --wake 60              # nói "Hesta ơi" vài lần, in transcript + khớp/không

Cuối mỗi lần chạy in thời gian CPU của process để ước lượng tải (đo thật, không phải ước đoán).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.audio_gate import AudioGate, compute_rms  # noqa: E402
from app.edge_runner import build_configs, cpu_affinity  # noqa: E402
from app.mic_input import MicStream  # noqa: E402
from app.stt import SpeechToText  # noqa: E402
from app.wake_template import TemplateWakeDetector  # noqa: E402
from app.wake_word import WakeWordSpotter  # noqa: E402


def _cpu_report(t_wall0: float, t_cpu0: float) -> None:
    wall = time.perf_counter() - t_wall0
    cpu = time.process_time() - t_cpu0
    print(f"\n⏱  wall={wall:.1f}s  cpu={cpu:.1f}s  → trung bình {100 * cpu / max(wall, 1e-6):.1f}% của 1 core")


def _save_wav(folder: Path, audio: np.ndarray, text: str) -> None:
    import wave
    folder.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}"
    with wave.open(str(folder / f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(audio.astype(np.int16).tobytes())
    (folder / f"{name}.txt").write_text(text, encoding="utf-8")


def _capture(mic, gate, max_s: float = 6.0):
    gate.reset()
    end = time.monotonic() + max_s
    while time.monotonic() < end:
        ch = mic.read(timeout=1.0)
        if ch is None:
            continue
        gate.feed(ch)
        if gate.is_speech_complete():
            audio = gate.get_audio()
            gate.reset()
            return audio
    return None


def _enroll(mic, cfgs, n: int, label: str) -> None:
    folder = ROOT / cfgs["template"].templates_dir / label
    print(f"Ghi {n} mẫu '{label}' vào {folder}. Nói rõ, tự nhiên, mỗi lần 1 câu.")
    gate = AudioGate(cfgs["gate"])
    saved = 0
    with mic:
        while saved < n:
            print(f"  ({saved + 1}/{n}) nói ngay...", flush=True)
            audio = _capture(mic, gate)
            if audio is None:
                print("    không nghe thấy, thử lại")
                continue
            dur = len(audio) / 16000
            if not 0.25 <= dur <= 3.0:
                print(f"    đoạn {dur:.1f}s không hợp lệ (cần 0.25–3s), thử lại")
                continue
            _save_wav(folder, audio, label)
            saved += 1
            print(f"    ✓ {dur:.2f}s")
            time.sleep(0.5)
    print("Xong. Kiểm tra bằng: --wake 60")


def _evaluate(root: Path, cfgs) -> None:
    """Leave-one-out: mỗi file so với mẫu (bỏ chính nó nếu file nằm trong mẫu)."""
    from app.wake_template import load_wav_int16

    det = TemplateWakeDetector(cfgs["template"], base_dir=ROOT)
    if not det.ready:
        print("Chưa có mẫu trong", det.dir)
        return
    names = {n for n, _ in det.templates}
    results: dict[str, list[float]] = {}
    for wav in sorted(root.rglob("*.wav")):
        if wav.parent == root:
            continue  # chỉ đánh giá file đã gắn nhãn (<dir>/<label>/*.wav)
        label = wav.parent.name
        audio = load_wav_int16(wav)
        # leave-one-out: bỏ mẫu là bản sao của chính file này (trùng tên file)
        ds = [d for d in det.distances(audio) if Path(d[1]).name != wav.name] if names else []
        best = ds[0][0] if ds else 99.0
        results.setdefault(label, []).append(best)
        print(f"{label:10} {wav.name:24} DTW={best:6.2f}")
    print()
    for label, v in results.items():
        print(f"{label:10} n={len(v):3d} min={min(v):5.2f} median={np.median(v):5.2f} max={max(v):5.2f}")
    wake = [x for k, v in results.items() if k.startswith("hesta") for x in v]
    other = [x for k, v in results.items() if not k.startswith("hesta") for x in v]
    if wake and other:
        thr = cfgs["template"].threshold
        tp = sum(x <= thr for x in wake) / len(wake)
        fp = sum(x <= thr for x in other) / len(other)
        print()
        print(f"threshold={thr}: bắt đúng {tp:.0%} wake, bắt nhầm {fp:.0%} câu khác")
        print(f"gợi ý threshold ≈ {(np.percentile(wake, 90) + min(other)) / 2:.2f} "
              f"(giữa p90 wake={np.percentile(wake, 90):.2f} và min khác={min(other):.2f})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "voice_config.yaml"))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--levels", type=float, default=0)
    ap.add_argument("--wake", type=float, default=0)
    ap.add_argument("--save", default="", help="lưu từng đoạn nói ra WAV vào thư mục này (để chỉnh offline)")
    ap.add_argument("--label", default="", help="thư mục con khi --save/--enroll, VD: hesta / hesta_oi / khac")
    ap.add_argument("--enroll", type=int, default=0,
                    help="ghi N mẫu giọng wake word vào wake_templates/<label>/ (mặc định label=hesta)")
    ap.add_argument("--eval", default="",
                    help="offline: đo khoảng cách DTW của <dir>/<label>/*.wav với mẫu → gợi ý threshold")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")

    raw = yaml.safe_load(open(args.config, encoding="utf-8"))
    cfgs = build_configs(raw)
    if args.eval:
        _evaluate(Path(args.eval), cfgs)
        return

    import sounddevice as sd
    if args.list or not (args.levels or args.wake or args.enroll):
        print(sd.query_devices())
        return

    mic = MicStream(cfgs["mic"])
    print(f"Mic index={mic.device} capture_rate={mic.capture_rate}Hz → 16000Hz")

    if args.levels:
        levels = []
        t0, c0 = time.perf_counter(), time.process_time()
        with mic:
            end = time.monotonic() + args.levels
            while time.monotonic() < end:
                ch = mic.read(timeout=1.0)
                if ch is None:
                    continue
                r = compute_rms(ch)
                levels.append(r)
                print(f"RMS {r:7.0f} " + "#" * min(60, int(r / 50)), flush=True)
        _cpu_report(t0, c0)
        if levels:
            p = np.percentile(levels, [10, 50, 90])
            print(f"RMS p10={p[0]:.0f} p50={p[1]:.0f} p90={p[2]:.0f} | "
                  f"rms_threshold hiện tại={cfgs['gate'].rms_threshold}")
        return

    if args.enroll:
        _enroll(mic, cfgs, args.enroll, args.label or "hesta")
        return

    template = None
    if cfgs["engine"] == "template":
        template = TemplateWakeDetector(cfgs["template"], base_dir=ROOT)
        if not template.ready:
            print("⚠️  Chưa có mẫu giọng → dùng Whisper tiny. Ghi mẫu: --enroll 5 --label hesta")
            template = None
    stt = SpeechToText(cfgs["wake_stt"])
    if template is None:
        with cpu_affinity(cfgs["edge"].wake_cpu_cores):
            stt.load_model()
    spotter = WakeWordSpotter(stt, cfgs["wake"])
    gate = AudioGate(cfgs["gate"])
    print("Nói 'Hesta ơi' / 'Hesta' và vài câu khác...")
    t0, c0 = time.perf_counter(), time.process_time()
    with mic:
        end = time.monotonic() + args.wake
        while time.monotonic() < end:
            ch = mic.read(timeout=1.0)
            if ch is None:
                continue
            gate.feed(ch)
            if gate.is_speech_complete():
                audio = gate.get_audio()
                gate.reset()
                dur = len(audio) / 16000
                if not spotter.segment_ok(audio):
                    print(f"  [{dur:.1f}s] bỏ qua (ngoài khoảng độ dài)")
                    continue
                if template is not None:
                    from app.wake_template import peak_rms, voiced_ms
                    level = peak_rms(audio)
                    voiced = voiced_ms(audio, template.config.voicing_threshold)
                    ds = template.distances(audio)
                    best = ds[0] if ds else (99.0, "-", 0)
                    loud = level >= template.config.min_peak_rms
                    is_voice = voiced >= template.config.min_voiced_ms
                    ok = loud and is_voice and best[0] <= template.config.threshold
                    tag = ("✅ WAKE" if ok else "— (nhỏ, bỏ)" if not loud
                           else "— (không có giọng, bỏ)" if not is_voice else "—")
                    print(f"  [{dur:.1f}s] peak={level:5.0f} voiced={voiced:4.0f}ms "
                          f"DTW={best[0]:5.2f} ({best[1]}) → {tag}")
                    if args.save:
                        _save_wav(Path(args.save) / args.label, audio, f"dtw={best[0]:.2f}")
                    continue
                win = audio[: int(spotter.config.check_window_s * 16000)]
                res = stt.transcribe(win)
                hallu = spotter.matcher.looks_hallucinated(res.text)
                m = None if hallu else spotter.matcher.match(res.text)
                tag = "⚠️ ảo giác → bỏ" if hallu else ("✅ WAKE" if m else "—")
                print(f"  [{dur:.1f}s] '{res.text[:80]}' → {tag} "
                      f"(stt {res.duration_ms:.0f}ms{', score %.0f' % m.score if m else ''})")
                if args.save:
                    _save_wav(Path(args.save) / args.label, audio, res.text)
    _cpu_report(t0, c0)
    print(f"Mic stats: overflow={mic.stats.overflows} dropped={mic.stats.dropped_chunks}")


if __name__ == "__main__":
    os.chdir(ROOT)
    main()
