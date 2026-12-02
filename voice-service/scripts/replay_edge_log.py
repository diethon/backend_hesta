"""
Phát lại các câu lệnh edge đã lưu (run.py --edge --save-audio) với code/cấu hình HIỆN TẠI.

    python scripts/replay_edge_log.py [recordings/edge_log]

Mỗi file: Whisper nghe lại → pipeline (dispatcher GIẢ, không gửi lệnh tới thiết bị thật)
→ in so sánh lúc ghi (Whisper cũ + phản hồi cũ) với bây giờ. Dùng để vá lỗi theo log.
"""

from __future__ import annotations

import json
import logging
import sys
import time
import wave
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "recordings" / "edge_log"
    wavs = sorted(folder.glob("*.wav"))
    if not wavs:
        print(f"Không có file trong {folder}. Chạy: python run.py --edge --save-audio")
        return

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    import run_voice_test_suite as suite
    import voice_audio_regression as reg

    from app.edge_runner import build_configs
    from app.stt import SpeechToText
    from app.text_normalize import polish_transcript

    cfgs = build_configs(yaml.safe_load(open(ROOT / "config" / "voice_config.yaml", encoding="utf-8")))
    inv_cache = ROOT / "recordings" / "regression" / "inventory.json"
    try:
        devs, scenes = suite.fetch_real_inventory()
    except Exception:
        inv = json.loads(inv_cache.read_text(encoding="utf-8"))
        devs, scenes = inv["devices"], inv["scenes"]
    pipe, dispatched = suite.build_pipeline(devs, scenes)
    stt = SpeechToText(cfgs["command_stt"])
    stt.load_model()

    ok = 0
    for w in wavs:
        meta = {}
        if w.with_suffix(".json").exists():
            meta = json.loads(w.with_suffix(".json").read_text(encoding="utf-8"))
        with wave.open(str(w), "rb") as f:
            audio = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
        t0 = time.perf_counter()
        text = stt.transcribe(audio).text
        ms = (time.perf_counter() - t0) * 1000
        res, targets, _, _ = reg._outcome(pipe, dispatched, suite, devs, scenes, text, snap=True)
        ok += bool(res.success)
        print(f"\n{w.stem}  ({len(audio) / 16000:.1f}s, STT {ms:.0f}ms)")
        print(f"   lúc ghi : «{meta.get('whisper', '?')}» → {meta.get('message', '?')}")
        print(f"   bây giờ : «{text}» → «{polish_transcript(text)}» → {'✅' if res.success else '❌'} {res.message}")
    pipe.timer_manager.stop_all()
    print(f"\nThành công {ok}/{len(wavs)} (câu nói sai/không có trong nhà thì thất bại là đúng)")


if __name__ == "__main__":
    main()
