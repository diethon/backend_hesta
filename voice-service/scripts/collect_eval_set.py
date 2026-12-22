"""
HESTA Voice — Thu bộ test THẬT bằng mic của Orange Pi, nhiều người / nhiều giọng.

Dùng để đo trước và sau khi nâng cấp: độ chính xác lệnh (theo từng miền), wake word,
bật nhầm khi có tiếng ồn, và xác thực giọng người nói.

    # mỗi người một lần (~10 phút): lệnh + wake word + câu đăng ký giọng
    python scripts/collect_eval_set.py --speaker duc --region Bac
    # chỉ một phần
    python scripts/collect_eval_set.py --speaker duc --region Bac --only wake
    # thu nền liên tục (TV, nhạc, nói chuyện, quạt...) để đo bật nhầm mỗi giờ
    python scripts/collect_eval_set.py --background tv --minutes 10
    # thử thực địa (đề cố định 43 lệnh có đáp án, scripts/field_test_spec.py):
    #   lượt 1 — gần, yên tĩnh: 3 câu đăng ký + 30 lần "Hét ta ơi" + 43 lệnh
    python scripts/collect_eval_set.py --speaker hue2 --region Trung --province Hue --only field
    #   lượt 2 — xa ~2 m, có TV/nhạc: 43 lệnh
    python scripts/collect_eval_set.py --speaker hue2 --region Trung --province Hue --only field2

File: recordings/eval_set/<speaker>/<phần>_<số>.wav + meta.jsonl (gitignore — giọng người dùng).
Không gửi lệnh nào tới thiết bị: chỉ thu âm.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
import wave
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

OUT_DIR = ROOT / "recordings" / "eval_set"
REGIONS = ("Bac", "Trung", "Nam")

WAKE_PHRASES = ["Hét ta ơi"] * 8 + ["Hét ta"] * 4
# Câu đăng ký giọng: đủ dài (~3-5 s), nhiều âm khác nhau, không phải lệnh.
ENROLL_PHRASES = [
    "Hôm nay trời khá đẹp, tôi định ra ngoài đi dạo một lát.",
    "Số điện thoại của tôi có mười chữ số, bắt đầu bằng số không.",
    "Ngôi nhà này có ba phòng ngủ, một phòng khách và một gian bếp nhỏ.",
    "Tôi thích nghe nhạc nhẹ vào buổi tối sau khi làm việc xong.",
    "Mùa hè năm ngoái cả nhà tôi đã đi biển ở Nha Trang.",
    "Xin chào, tôi là chủ nhà, hãy ghi nhớ giọng nói của tôi.",
]
N_COMMANDS = 40


def _save_wav(path: Path, audio: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.asarray(audio).astype(np.int16).tobytes())


def command_prompts(speaker: str) -> list[dict]:
    """40 lệnh: mọi câu từ thiết bị/kịch bản trong DB lấy mẫu + bộ case chuẩn, cố định theo tên người."""
    import run_voice_test_suite as suite
    from voice_audio_regression import load_cases

    try:
        devs, scenes = suite.fetch_real_inventory()
    except Exception:
        inv = ROOT / "recordings" / "regression" / "inventory.json"
        data = json.loads(inv.read_text(encoding="utf-8")) if inv.exists() else {"devices": [], "scenes": []}
        devs, scenes = data["devices"], data["scenes"]
    cases = load_cases(devs, scenes)
    rng = random.Random(speaker)
    db = [c for c in cases if c["level"] == "DB"]
    other = [c for c in cases if c["level"] != "DB"]
    pick = rng.sample(db, min(len(db), N_COMMANDS // 2))
    pick += rng.sample(other, min(len(other), N_COMMANDS - len(pick)))
    rng.shuffle(pick)
    return [{"part": "cmd", "case_id": c["id"], "text": c["phrase"]} for c in pick]


N_NAMES = 60
DEVICE_SPOKEN = {"TV TCL": "TV"}   # Đức sẽ đổi tên thiết bị thành "TV" (2026-12-10)
ROOM_SPOKEN = {"garden": "vườn nhà", "garage": "gara"}   # tên phòng tiếng Anh trong DB → cách nói thật
COLORS = ["đỏ", "xanh dương", "xanh lá", "vàng", "tím", "trắng ấm"]


def _spoken_name(dev: dict) -> str:
    """Tên người dùng hay nói: bỏ phần model/thương hiệu dài ("Ổ Cắm Thông Minh HESTA PowerPlug v1")."""
    name = (dev.get("name") or "").strip()
    room = (dev.get("roomName") or "").strip()
    if dev.get("deviceType") == "SMART_PLUG":
        return f"ổ cắm {room.lower()}" if room else "ổ cắm thông minh"
    if dev.get("deviceType") == "AC_REMOTE":
        return ""
    name = DEVICE_SPOKEN.get(name, name)
    return name[0].lower() + name[1:] if len(name) > 1 and not name[1].isupper() else name


def name_prompts(speaker: str) -> list[dict]:
    """~60 lệnh chứa đúng tên thiết bị/phòng/kịch bản trong nhà — dữ liệu fine-tune tên riêng (master, ổ cắm...)."""
    inv = ROOT / "recordings" / "regression" / "inventory.json"
    data = json.loads(inv.read_text(encoding="utf-8")) if inv.exists() else {"devices": [], "scenes": []}
    rng = random.Random("names-" + speaker)
    out: list[str] = []
    color_done = False
    for d in data["devices"]:
        n, t = _spoken_name(d), d.get("deviceType", "")
        if not n or t.endswith("_SENSOR"):
            continue
        pct, deg = rng.choice([20, 30, 50, 60, 80, 100]), rng.choice([18, 22, 25, 26, 28])
        is_light = t in ("LIGHT", "LED_RGB") and re.search(r"đèn|led", n, re.I)
        if t in ("LIGHT", "LED_RGB"):
            out += [f"bật {n}", f"tắt {n}"]
            if is_light:   # thiết bị thử nghiệm kiểu LED tên "quạt" → không chỉnh độ sáng/màu
                out += [f"đặt độ sáng {n} {pct} phần trăm"]
            if is_light and t == "LED_RGB" and not color_done:   # đổi màu ít dùng → chỉ 1 câu
                out += [f"đổi màu {n} sang màu {rng.choice(COLORS)}"]
                color_done = True
        elif t in ("SMART_PLUG", "TV", "COMPUTER", "FAN", "WATER_PUMP"):
            out += [f"bật {n}", f"tắt {n}"]
        elif t == "AIR_CONDITIONER":
            out += [f"bật {n}", f"tắt {n}", f"chỉnh {n} {deg} độ"]
        elif t in ("CURTAIN", "DOOR", "ROLLING_DOOR"):
            out += [f"mở {n}", f"đóng {n}"]
    rooms = sorted({(d.get("roomName") or "").strip() for d in data["devices"]} - {""})
    out += [f"tắt tất cả đèn {ROOM_SPOKEN.get(r.lower(), r.lower())}" for r in rooms]
    for s in data.get("scenes", []):
        if re.fullmatch(r"[A-Za-z0-9 _-]+", s["name"]):   # kịch bản thử nghiệm (test1) — không phải tên thật
            continue
        out += [f"bật kịch bản {s['name']}", f"tắt kịch bản {s['name']}"]
    out = list(dict.fromkeys(out))
    rng.shuffle(out)
    return [{"part": "names", "text": t} for t in out[:N_NAMES]]


# Lệnh nhiều thiết bị / đủ loại thiết bị / kịch bản (ít LED, độ sáng) — tên theo DB nhà thật.
MULTI_PHRASES = [
    "bật đèn phòng khách và bật quạt phòng khách",
    "tắt TV và tắt đèn chiếu TV",
    "mở rèm phòng ngủ và tắt đèn ngủ master",
    "bật điều hòa DAIKIN và đóng rèm phòng ngủ",
    "tắt máy tính và tắt đèn phòng ngủ của con",
    "bật máy bơm nước và tắt đèn garage",
    "đóng cửa cuốn và tắt đèn garage",
    "bật TV, bật đèn chiếu TV và tắt đèn phòng khách",
    "tắt quạt phòng khách và bật điều hòa",
    "bật ổ cắm phòng ngủ của con và bật máy tính",
    "mở cửa chính và bật đèn phòng khách",
    "tắt đèn phòng bếp và tắt đèn phòng khách",
    "đóng cửa chính, đóng cửa cuốn và tắt hết đèn",
    "bật quạt phòng khách rồi bật TV",
    "tắt điều hòa và mở rèm phòng ngủ",
    "bật quạt phòng khách",
    "tắt TV",
    "bật máy tính",
    "tắt ổ cắm phòng ngủ của con",
    "chỉnh điều hòa 25 độ",
    "tăng nhiệt độ điều hòa lên 2 độ",
    "mở cửa cuốn",
    "dừng cửa cuốn",
    "đóng rèm phòng ngủ",
    "tắt máy bơm nước",
    "mở cửa chính phòng khách",
    "bật đèn phòng bếp",
    "tắt hết thiết bị phòng khách",
    "tắt tất cả thiết bị trong nhà",
    "tắt tất cả đèn trong nhà",
    "tắt hết thiết bị phòng ngủ master",
    "bật kịch bản Chúc ngủ ngon",
    "tắt kịch bản Chúc ngủ ngon",
    "bật kịch bản Về nhà",
    "tắt kịch bản Về nhà",
    "tôi đi ngủ đây",
    "tôi về nhà rồi",
    "chạy kịch bản Về nhà",
    "sau 10 phút tắt quạt phòng khách",
    "20 phút nữa tắt điều hòa",
    "sau 5 phút tắt TV",
    "nhiệt độ phòng khách là bao nhiêu",
    "độ ẩm trong nhà bao nhiêu",
    "nhà đang bật những thiết bị nào",
    "cửa cuốn đang mở hay đóng",
    "nóng quá bật quạt lên giùm",
    "phòng khách tối quá bật đèn lên",
    "tắt giùm cái TV đi",
    "mở cửa cuốn cho tôi",
    "bật điều hòa phòng ngủ master lên",
    "bật đèn led RGB phòng con",
]


FIELD_ENROLL = [   # giống trình thu "Thêm giọng" trên web (app/speaker_admin.py)
    "Hôm nay trời khá đẹp, tôi định ra ngoài đi dạo một lát.",
    "Ngôi nhà này có ba phòng ngủ, một phòng khách và một gian bếp nhỏ.",
    "Xin chào, tôi là chủ nhà, hãy ghi nhớ giọng nói của tôi.",
]
FIELD_WAKES = 30


def prompts(speaker: str, only: str) -> list[dict]:
    items: list[dict] = []
    if only in ("field", "field2"):
        from field_test_spec import FIELD_COMMANDS
        if only == "field":
            items += [{"part": "enroll", "text": t} for t in FIELD_ENROLL]
            items += [{"part": "wake", "text": "Hét ta ơi"} for _ in range(FIELD_WAKES)]
        part = "fcmd" if only == "field" else "fcmd2"
        return items + [{"part": part, "case_id": c["id"], "text": c["text"]} for c in FIELD_COMMANDS]
    if only in ("multi", "multi_full"):
        if only == "multi_full":
            items += [{"part": "enroll", "text": t} for t in ENROLL_PHRASES]
            items += [{"part": "wake", "text": t} for t in WAKE_PHRASES]
        multi = list(MULTI_PHRASES)
        random.Random("multi-" + speaker).shuffle(multi)
        return items + [{"part": "multi", "text": t} for t in multi]
    if only in ("", "names"):
        items += name_prompts(speaker)
    if only in ("", "enroll"):
        items += [{"part": "enroll", "text": t} for t in ENROLL_PHRASES]
    if only in ("", "wake"):
        items += [{"part": "wake", "text": t} for t in WAKE_PHRASES]
    if only in ("", "cmd"):
        items += command_prompts(speaker)
    return items


def _record_until_enter(mic, max_s: float = 15.0) -> np.ndarray:
    """Thu từ lúc gọi tới khi người dùng nhấn Enter (không phụ thuộc ngưỡng to/nhỏ)."""
    import threading

    stop = threading.Event()
    chunks: list[np.ndarray] = []

    def _loop():
        end = time.monotonic() + max_s
        while not stop.is_set() and time.monotonic() < end:
            ch = mic.read(timeout=0.2)
            if ch is not None:
                chunks.append(np.asarray(ch, dtype=np.int16))

    mic.flush()
    th = threading.Thread(target=_loop, daemon=True)
    th.start()
    input("   🔴 Đang thu… nói xong nhấn Enter ")
    time.sleep(0.25)            # giữ thêm đuôi câu
    stop.set()
    th.join()
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def _trim(audio: np.ndarray, sr: int = 16000, keep_ms: int = 300) -> np.ndarray:
    """Cắt im lặng đầu/cuối theo năng lượng tương đối (giữ lại keep_ms mỗi đầu)."""
    if len(audio) < sr // 5:
        return audio
    f = sr // 50                                    # khung 20 ms
    x = audio[: len(audio) // f * f].astype(np.float64).reshape(-1, f)
    e = np.sqrt((x ** 2).mean(axis=1))
    floor = np.percentile(e, 10)
    voiced = np.where(e > max(3.0 * floor, 0.08 * e.max()))[0]
    if not len(voiced):
        return audio
    k = keep_ms // 20
    a, b = max(0, voiced[0] - k), min(len(e), voiced[-1] + 1 + k)
    return audio[a * f: b * f]


def record_speaker(cfgs, speaker: str, region: str, only: str, redo: set[str] | None = None,
                   province: str = "") -> None:
    from app.mic_input import MicStream

    mic = MicStream(cfgs["mic"])
    out = OUT_DIR / speaker
    out.mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.jsonl"
    done = set()
    if meta_path.exists():
        done = {json.loads(line)["file"] for line in meta_path.read_text(encoding="utf-8").splitlines() if line}
    redo = {r if r.endswith(".wav") else r + ".wav" for r in (redo or set())}
    done -= redo
    items = prompts(speaker, only)
    if redo:   # --redo fcmd2_05 cần biết đang ở lượt nào
        parts = {r.rsplit("_", 1)[0] for r in redo}
        if parts & {"fcmd", "fcmd2"}:
            items = prompts(speaker, "field2" if "fcmd2" in parts else "field")
        elif any(f.startswith("fcmd_") for f in done):   # câu đăng ký / "Hét ta ơi" của bộ thử thực địa
            items = prompts(speaker, "field")
    counters: dict[str, int] = {}
    todo = []
    for it in items:
        counters[it["part"]] = counters.get(it["part"], 0) + 1
        it["file"] = f"{it['part']}_{counters[it['part']]:02d}.wav"
        if it["file"] not in done and (not redo or it["file"] in redo):
            todo.append(it)
    print(f"Người nói: {speaker} ({region}) — mic index={mic.device} — còn {len(todo)}/{len(items)} câu.\n"
          "Nhấn Enter → nói → nhấn Enter khi nói xong.  s = bỏ qua, q = thoát.\n"
          "Ngồi cách mic như khi dùng thật, nói tự nhiên theo giọng quê.\n")
    with mic:
        for n, it in enumerate(todo, 1):
            while True:
                ans = input(f"[{n}/{len(todo)}] ({it['part']})  NÓI: «{it['text']}»  [Enter/s/q] ").strip().lower()
                if ans == "q":
                    return
                if ans == "s":
                    break
                audio = _trim(_record_until_enter(mic))
                peak = int(np.abs(audio.astype(np.int32)).max()) if len(audio) else 0
                if len(audio) < 0.4 * 16000 or peak < 400:
                    print("   ⚠️  Không nghe thấy giọng, thu lại.")
                    continue
                if peak >= 32000:
                    print("   ⚠️  Vỡ tiếng (quá to/quá gần mic) — lùi ra hoặc nói nhỏ hơn, thu lại.")
                    continue
                note = "  (hơi nhỏ, lần sau nói to hơn chút)" if peak < 1500 else ""
                _save_wav(out / it["file"], audio)
                rec = {k: it[k] for k in ("file", "part", "text") if k in it}
                rec.update({"speaker": speaker, "region": region, "province": province,
                            "case_id": it.get("case_id"),
                            "duration": round(len(audio) / 16000, 2), "peak": peak,
                            "time": time.strftime("%Y-%m-%d %H:%M:%S")})
                old = meta_path.read_text(encoding="utf-8").splitlines() if meta_path.exists() else []
                keep = [l for l in old if l.strip() and json.loads(l)["file"] != rec["file"]]
                meta_path.write_text("".join(l + "\n" for l in keep + [json.dumps(rec, ensure_ascii=False)]),
                                     encoding="utf-8")
                print(f"   ✓ {len(audio) / 16000:.1f}s{note}")
                break


def record_background(cfgs, label: str, minutes: float) -> None:
    """Thu liên tục, không cắt câu: dùng để đếm số lần wake word bật nhầm mỗi giờ."""
    from app.mic_input import MicStream

    mic = MicStream(cfgs["mic"])
    path = OUT_DIR / "_background" / f"{label}_{time.strftime('%Y%m%d_%H%M%S')}.wav"
    chunks, end = [], time.monotonic() + minutes * 60
    print(f"Thu nền «{label}» {minutes} phút vào {path} … (Ctrl-C để dừng sớm)")
    try:
        with mic:
            while time.monotonic() < end:
                ch = mic.read(timeout=1.0)
                if ch is not None:
                    chunks.append(np.asarray(ch))
    except KeyboardInterrupt:
        pass
    audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)
    _save_wav(path, audio)
    print(f"✓ {len(audio) / 16000 / 60:.1f} phút")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config" / "voice_config.yaml"))
    ap.add_argument("--speaker", help="tên ngắn không dấu, VD: duc")
    ap.add_argument("--region", choices=REGIONS)
    ap.add_argument("--only", default="", choices=["", "enroll", "wake", "cmd", "names", "multi", "multi_full", "field", "field2"],
                    help="multi_full = câu đăng ký + Hét ta ơi + 51 lệnh nhiều thiết bị/kịch bản")
    ap.add_argument("--redo", default="", help="thu lại các file, VD: names_04,cmd_30")
    ap.add_argument("--province", default="", help="tỉnh/thành quê người nói, VD: Hue, QuangBinh")
    ap.add_argument("--background", help="nhãn tiếng nền, VD: tv, nhac, quat, noichuyen")
    ap.add_argument("--minutes", type=float, default=10.0)
    ap.add_argument("--list", action="store_true", help="chỉ in danh sách câu")
    args = ap.parse_args()
    os.chdir(ROOT)

    from dotenv import load_dotenv

    from app.edge_runner import build_configs
    load_dotenv()
    cfgs = build_configs(yaml.safe_load(open(args.config, encoding="utf-8")))
    if args.background:
        record_background(cfgs, args.background, args.minutes)
        return
    if not args.speaker or not args.region:
        ap.error("cần --speaker và --region (hoặc --background)")
    if args.list:
        for it in prompts(args.speaker, args.only):
            print(f"{it['part']:6s} «{it['text']}»")
        return
    redo = {r.strip() for r in args.redo.split(",") if r.strip()}
    record_speaker(cfgs, args.speaker, args.region, args.only if not redo else "", redo, province=args.province)


if __name__ == "__main__":
    main()
