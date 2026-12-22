"""
HESTA Voice — Đăng ký / quản lý giọng người dùng cho xác thực giọng (chạy trên Pi).

    # Đăng ký bằng mic: đọc 6 câu (gồm cả "Hét ta ơi")
    python scripts/voice_enroll.py --add duc
    # Đăng ký từ file WAV có sẵn (VD bộ test đã thu: recordings/eval_set/duc/enroll_*.wav)
    python scripts/voice_enroll.py --add duc --from-wavs recordings/eval_set/duc/enroll_*.wav
    python scripts/voice_enroll.py --list
    python scripts/voice_enroll.py --remove duc
    # Thử: nói 1 câu, in điểm giống với từng người
    python scripts/voice_enroll.py --test

Dấu vân giọng lưu ở speaker_verify.store_path (mặc định data/voiceprints.json, chỉ trên máy).
Bật xác thực: speaker_verify.enabled: true trong config/voice_config.yaml rồi khởi động lại edge.
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
import time
import wave
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PROMPTS = [
    "Hét ta ơi",
    "Hôm nay trời khá đẹp, tôi định ra ngoài đi dạo một lát.",
    "Hét ta ơi, bật đèn phòng khách giúp tôi.",
    "Ngôi nhà này có ba phòng ngủ, một phòng khách và một gian bếp nhỏ.",
    "Hét ta ơi, tắt điều hòa phòng ngủ.",
    "Xin chào, tôi là chủ nhà, hãy ghi nhớ giọng nói của tôi.",
]


def _read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() > 1:
            a = a.reshape(-1, w.getnchannels()).mean(axis=1).astype(np.int16)
        if w.getframerate() != 16000:
            raise SystemExit(f"{path}: cần WAV 16 kHz")
    return a


def _record(cfgs, prompts: list[str]) -> list[np.ndarray]:
    from dataclasses import replace

    from app.audio_gate import AudioGate
    from app.mic_input import MicStream

    gate = AudioGate(replace(cfgs["gate"], max_silence_ms=cfgs["edge"].command_max_silence_ms,
                             preroll_ms=cfgs["edge"].command_preroll_ms))
    mic = MicStream(cfgs["mic"])
    clips = []
    with mic:
        for i, p in enumerate(prompts, 1):
            while True:
                input(f"[{i}/{len(prompts)}] Enter rồi đọc: «{p}» ")
                mic.flush()
                gate.reset()
                audio, end = None, time.monotonic() + 10.0
                while time.monotonic() < end:
                    ch = mic.read(timeout=1.0)
                    if ch is None:
                        continue
                    gate.feed(ch)
                    if gate.is_speech_complete():
                        audio = gate.get_audio()
                        break
                if audio is None or len(audio) < 0.4 * 16000:
                    print("   ⚠️  Không nghe rõ, đọc lại.")
                    continue
                clips.append(np.asarray(audio, dtype=np.int16))
                print(f"   ✓ {len(audio) / 16000:.1f}s")
                break
    return clips


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "voice_config.yaml"))
    ap.add_argument("--add", metavar="TÊN")
    ap.add_argument("--from-wavs", nargs="*", default=None)
    ap.add_argument("--wake", action="store_true",
                    help='các câu là "Hét ta ơi" → lưu làm mẫu wake riêng (cần đăng ký câu thường trước)')
    ap.add_argument("--remove", metavar="TÊN")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()
    os.chdir(ROOT)

    from app.edge_runner import build_configs
    from app.speaker_verify import SpeakerVerifier

    cfgs = build_configs(yaml.safe_load(open(args.config, encoding="utf-8")) or {})
    ver = SpeakerVerifier(cfgs["speaker"])

    if args.remove:
        print("Đã xoá." if ver.remove(args.remove) else "Không có người này.")
    if args.add:
        from app.speaker_admin import MAX_PEOPLE
        if args.add not in ver.speakers and len(ver.speakers) >= MAX_PEOPLE:
            print(f"✗ Đã đủ {MAX_PEOPLE} giọng chủ nhà ({', '.join(ver.speakers)}). Xóa bớt bằng --remove trước.")
            return
        if args.from_wavs is not None:
            files = [f for pat in args.from_wavs for f in sorted(glob.glob(pat))]
            clips = [_read_wav(f) for f in files]
            print(f"Đọc {len(clips)} file WAV.")
        else:
            clips = _record(cfgs, ["Hét ta ơi"] * 8 if args.wake else PROMPTS)
        n = ver.enroll(args.add, clips, wake=args.wake)
        kind = "mẫu wake" if args.wake else "câu"
        print(f"✓ Đã lưu giọng «{args.add}» ({n} {kind}) vào {cfgs['speaker'].store_path}")
    if args.test:
        while True:
            clip = _record(cfgs, ["(nói câu bất kỳ, Ctrl-C để thoát)"])[0]
            r = ver.verify(clip)
            scores = ", ".join(f"{k}: {v:.2f}" for k, v in sorted(r.scores.items(), key=lambda kv: -kv[1]))
            print(f"   → {'CHẤP NHẬN ' + r.speaker if r.accepted else 'TỪ CHỐI'}  ({scores}; ngưỡng "
                  f"{ver.config.threshold:.2f}; {r.ms:.0f}ms)")
    if args.list or not (args.add or args.remove or args.test):
        if not ver.speakers:
            print("Chưa có ai đăng ký.")
        for name in ver.speakers:
            e = ver._store[name]
            print(f"- {name}: {len(e['embeddings'])} câu, {len(e.get('wake_embeddings', []))} mẫu wake "
                  f"(cập nhật {e.get('updated')})")


if __name__ == "__main__":
    main()
