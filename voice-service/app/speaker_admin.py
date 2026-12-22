"""Quản lý "giọng chủ nhà" từ web: bật/tắt xác thực, thu mẫu giọng bằng mic Pi.

Server (FastAPI) và edge (giữ mic) là hai tiến trình trên cùng Pi, trao đổi qua thư mục data/:
  speaker_settings.json            {"enabled": true/false}  — web bật/tắt, edge tự đọc lại
  speaker_jobs/req_<id>.json       server yêu cầu edge thu 1 câu
  speaker_jobs/res_<id>.json/.wav  edge trả kết quả
  speaker_jobs/edge_alive          edge chạm file định kỳ (server biết edge đang chạy)
  speaker_jobs/enroll_hold         đang thu mẫu trên web → edge tạm bỏ qua câu gọi
  speaker_enroll/<slug>/           các câu đã thu của phiên đăng ký đang làm dở
Mẫu "Hét ta ơi" của người mới được chép vào <wake_templates>/enrolled/ để lớp 1 (DTW) nhận ra họ.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
import uuid
import wave
from pathlib import Path

import numpy as np

from app.text_normalize import strip_vietnamese_tones

logger = logging.getLogger(__name__)

SR = 16000

# Đo 2026-12-14 (bench_enroll_strategies.py): 5 câu gọi đã cho 97,6% nhận chủ nhà, thêm câu chỉ tăng biên điểm.
# Câu dài chỉ là mẫu dự phòng → 3 câu.
ENROLL_PROMPTS = [
    "Hôm nay trời khá đẹp, tôi định ra ngoài đi dạo một lát.",
    "Ngôi nhà này có ba phòng ngủ, một phòng khách và một gian bếp nhỏ.",
    "Xin chào, tôi là chủ nhà, hãy ghi nhớ giọng nói của tôi.",
]
WAKE_PROMPTS = ["Hét ta ơi"] * 5
HOLD_S = 60.0          # giữ tạm ngừng tới 60 s sau thao tác thu mẫu cuối
MIN_ENROLL_OK = 2          # tối thiểu câu dài hợp lệ để tạo mẫu giọng
MIN_WAKE_OK = 4            # tối thiểu câu "Hét ta ơi" hợp lệ
TEMPLATES_PER_PERSON = 3   # số mẫu DTW lớp 1 thêm cho mỗi người
# Tối đa số giọng chủ nhà: máy chấp nhận khi khớp BẤT KỲ hồ sơ nào, nên mỗi hồ sơ thêm là thêm 1
# cơ hội để người lạ lọt (đo 21/12: 1,2%/hồ sơ ở ngưỡng 0,65 → ~6% với 5 người). Đã thử thực địa đúng 5 người.
MAX_PEOPLE = 5

KINDS = ("enroll", "wake", "test")
CAPTURE_LIMITS = {          # (chờ bắt đầu nói, độ dài tối đa) giây
    "enroll": (8.0, 9.0),
    "wake": (8.0, 3.5),
    "test": (8.0, 3.5),
}


def slugify(name: str) -> str:
    s = strip_vietnamese_tones(name.strip().lower())
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s[:40] or "user"


def save_wav(path: Path, audio: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(np.asarray(audio, dtype=np.int16).tobytes())
    tmp.replace(path)


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


class SpeakerAdminStore:
    def __init__(self, root: Path, templates_dir: Path, default_enabled: bool = False):
        self.root = Path(root)
        self.templates_dir = Path(templates_dir)
        self.default_enabled = default_enabled
        self.settings_path = self.root / "speaker_settings.json"
        self.jobs_dir = self.root / "speaker_jobs"
        self.sessions_dir = self.root / "speaker_enroll"
        self.heartbeat_path = self.jobs_dir / "edge_alive"

    # ---- bật / tắt ----
    def enabled(self) -> bool:
        data = _read_json(self.settings_path)
        if data and isinstance(data.get("enabled"), bool):
            return data["enabled"]
        return self.default_enabled

    def set_enabled(self, value: bool, by: str = "") -> None:
        _write_json(self.settings_path, {"enabled": bool(value), "by": by,
                                         "updated": time.strftime("%Y-%m-%d %H:%M:%S")})

    def settings_signature(self) -> float:
        return _mtime(self.settings_path)

    # ---- edge còn sống ----
    def touch_heartbeat(self) -> None:
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.heartbeat_path.write_text(str(time.time()), encoding="utf-8")

    def edge_online(self, max_age_s: float = 8.0) -> bool:
        return time.time() - _mtime(self.heartbeat_path) <= max_age_s

    # ---- tạm ngừng nghe lệnh khi đang thu mẫu ----
    @property
    def hold_path(self) -> Path:
        return self.jobs_dir / "enroll_hold"

    def hold(self, seconds: float = HOLD_S) -> None:
        """Đang thu mẫu trên web: edge bỏ qua câu gọi giữa các bước (tránh lọt lệnh của người đang đăng ký)."""
        _write_json(self.hold_path, {"until": time.time() + seconds})

    def release(self) -> None:
        self.hold_path.unlink(missing_ok=True)

    def held(self) -> bool:
        data = _read_json(self.hold_path) if self.hold_path.exists() else None
        return bool(data) and float(data.get("until", 0)) > time.time()

    # ---- yêu cầu thu âm (phía server) ----
    def submit(self, kind: str, start_timeout_s: float | None = None, max_len_s: float | None = None) -> str:
        if kind not in KINDS:
            raise ValueError(f"kind không hợp lệ: {kind}")
        st, ml = CAPTURE_LIMITS[kind]
        job_id = uuid.uuid4().hex[:12]
        st = start_timeout_s or st
        _write_json(self.jobs_dir / f"req_{job_id}.json", {
            "id": job_id, "kind": kind, "start_timeout_s": st, "max_len_s": max_len_s or ml,
            "created": time.time(), "expires": time.time() + 15.0,
        })
        return job_id

    def wait_result(self, job_id: str, timeout_s: float) -> tuple[dict, np.ndarray | None] | None:
        """Chờ edge trả kết quả. None = hết giờ (yêu cầu bị huỷ để edge không thu muộn)."""
        res, wav = self.jobs_dir / f"res_{job_id}.json", self.jobs_dir / f"res_{job_id}.wav"
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            info = _read_json(res) if res.exists() else None
            if info is not None:
                audio = load_wav(wav) if wav.exists() else None
                for p in (res, wav):
                    p.unlink(missing_ok=True)
                return info, audio
            time.sleep(0.1)
        (self.jobs_dir / f"req_{job_id}.json").unlink(missing_ok=True)
        return None

    def busy(self) -> bool:
        return any(self.jobs_dir.glob("req_*.json")) if self.jobs_dir.is_dir() else False

    # ---- yêu cầu thu âm (phía edge) ----
    def next_job(self) -> dict | None:
        if not self.jobs_dir.is_dir():
            return None
        now = time.time()
        for p in sorted(self.jobs_dir.glob("req_*.json"), key=_mtime):
            job = _read_json(p)
            p.unlink(missing_ok=True)
            if job and job.get("expires", 0) >= now and job.get("kind") in KINDS:
                return job
        return None

    def finish_job(self, job_id: str, audio: np.ndarray | None, ctx_samples: int = 0, error: str = "") -> None:
        if audio is not None and len(audio):
            save_wav(self.jobs_dir / f"res_{job_id}.wav", audio)
        _write_json(self.jobs_dir / f"res_{job_id}.json",
                    {"id": job_id, "error": error, "ctx_samples": int(ctx_samples)})

    # ---- phiên đăng ký ----
    def session_dir(self, name: str) -> Path:
        return self.sessions_dir / slugify(name)

    def save_clip(self, name: str, kind: str, index: int, audio: np.ndarray, ctx_samples: int = 0) -> None:
        d = self.session_dir(name)
        save_wav(d / f"{kind}_{index:02d}.wav", audio)
        if kind == "wake":   # phần sau ngữ cảnh = đúng câu gọi, dùng làm mẫu DTW lớp 1
            save_wav(d / f"{kind}_{index:02d}_seg.wav", audio[ctx_samples:])

    def session_status(self, name: str) -> dict[str, list[int]]:
        d = self.session_dir(name)
        out: dict[str, list[int]] = {"enroll": [], "wake": []}
        if d.is_dir():
            for kind in out:
                for p in d.glob(f"{kind}_[0-9][0-9].wav"):
                    out[kind].append(int(p.stem.split("_")[1]))
                out[kind].sort()
        return out

    def load_session(self, name: str) -> tuple[list[np.ndarray], list[np.ndarray], list[np.ndarray]]:
        d = self.session_dir(name)
        enroll = [load_wav(p) for p in sorted(d.glob("enroll_[0-9][0-9].wav"))]
        wake = [load_wav(p) for p in sorted(d.glob("wake_[0-9][0-9].wav"))]
        segs = [load_wav(p) for p in sorted(d.glob("wake_[0-9][0-9]_seg.wav"))]
        return enroll, wake, segs

    def clear_session(self, name: str) -> None:
        shutil.rmtree(self.session_dir(name), ignore_errors=True)

    # ---- mẫu lớp 1 ----
    @property
    def enrolled_templates_dir(self) -> Path:
        return self.templates_dir / "enrolled"

    def install_templates(self, name: str, segments: list[np.ndarray]) -> int:
        """Chép vài câu gọi (độ dài gần trung vị) làm mẫu DTW cho người này."""
        self.remove_templates(name)
        segs = [s for s in segments if len(s) >= 0.4 * SR]
        if not segs:
            return 0
        med = float(np.median([len(s) for s in segs]))
        chosen = sorted(segs, key=lambda s: abs(len(s) - med))[:TEMPLATES_PER_PERSON]
        slug = slugify(name)
        for i, s in enumerate(chosen, 1):
            save_wav(self.enrolled_templates_dir / f"{slug}_{i}.wav", s)
        return len(chosen)

    def remove_templates(self, name: str) -> None:
        d = self.enrolled_templates_dir
        if d.is_dir():
            for p in d.glob(f"{slugify(name)}_*.wav"):
                p.unlink(missing_ok=True)

    def templates_signature(self) -> tuple:
        d = self.enrolled_templates_dir
        if not d.is_dir():
            return ()
        return tuple(sorted((p.name, _mtime(p)) for p in d.glob("*.wav")))


def check_clip(kind: str, audio: np.ndarray | None, ctx_samples: int = 0) -> str:
    """Lỗi chất lượng của câu vừa thu (chuỗi rỗng = đạt)."""
    if audio is None or not len(audio):
        return "Không nghe thấy giọng. Hãy nói rõ hơn, cách mic khoảng 10–15 cm."
    speech = np.asarray(audio[ctx_samples:], dtype=np.int32)
    dur = len(speech) / SR
    peak = int(np.abs(speech).max()) if len(speech) else 0
    if peak >= 32000:
        return "Tiếng bị vỡ (quá to hoặc quá gần mic). Hãy lùi ra một chút."
    if peak < 400:
        return "Giọng quá nhỏ. Hãy nói to hơn hoặc lại gần mic."
    if kind == "enroll" and dur < 1.5:
        return "Câu quá ngắn. Hãy đọc hết cả câu."
    if kind in ("wake", "test") and dur < 0.4:
        return "Câu gọi quá ngắn. Hãy nói rõ \"Hét ta ơi\"."
    return ""


def wake_text_ok(text: str) -> bool:
    t = strip_vietnamese_tones(text.lower())
    return bool(re.search(r"\b(he[ts]\s*ta|hesta|het\s*ta|hech\s*ta)\b", t))
