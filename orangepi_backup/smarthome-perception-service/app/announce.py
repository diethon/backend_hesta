"""Đọc thông báo của Gesture AI qua loa (cùng giọng với trợ lý giọng nói Hesta).

Chủ nhà bật / tắt trong app SYNA (Cử chỉ điều khiển -> Loa thông báo), đồng bộ qua gesture-settings
`speakerAnnouncements` mỗi GESTURE_BINDINGS_SYNC_SECONDS giây. Chỉ ảnh hưởng cử chỉ, không ảnh hưởng Voice AI.

Đọc khi:
- bật / tắt (mở / đóng) một thiết bị bằng cử chỉ, chạy kịch bản, bật / tắt nhóm (đọc sau khi backend trả kết quả,
  thất bại thì đọc lý do: ngoại tuyến / không phản hồi);
- chọn thiết bị khi có nhiều thiết bị cùng loại (VD 3 đèn: tay trái 1 ngón, FINGER_GUN đổi đèn);
- bật / tắt điều khiển cử chỉ (2 tay SHAKA, tự tắt khi lâu không thấy cử chỉ).

Âm thanh lấy từ voice-service (`GET /api/voice/tts`, chạy trên Orange Pi cạnh service này → cùng giọng, cùng
cache với Voice AI); không gọi được thì gọi thẳng Google TTS. Câu đã đọc được lưu RAM + đĩa (data/tts_cache)
nên lần sau phát ngay, kể cả khi mất mạng.

Phát bằng lệnh ngoài (ffplay, giống voice edge) qua PulseAudio/PipeWire của người dùng → ra loa Bluetooth đang
kết nối. Service hệ thống không có XDG_RUNTIME_DIR nên tự đặt /run/user/<uid> để vào được phiên âm thanh đó.

Cấu hình: config.yaml `gesture.announce`; biến môi trường GESTURE_ANNOUNCE=0 tắt hẳn, ANNOUNCE_TTS_URL,
ANNOUNCE_PLAYER (lệnh phát, VD "mpg123 -q -").
"""

from __future__ import annotations

import collections
import hashlib
import logging
import os
import shlex
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import PROJECT_ROOT

log = logging.getLogger("perception.announce")

DEFAULT_TTS_URL = "http://127.0.0.1:8001/api/voice/tts"
DEFAULT_PLAYER = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "pipe:0"]
# Thử lần lượt khi lệnh phát trong cấu hình không có trên máy (cả 3 đều đọc được MP3 từ stdin)
FALLBACK_PLAYERS = (
    ["mpg123", "-q", "-"],
    ["mpv", "--no-video", "--really-quiet", "-"],
)
CACHE_DIR = PROJECT_ROOT / "data" / "tts_cache"


# --------------------------------------------------------------------------- #
# Câu thông báo
# --------------------------------------------------------------------------- #

# hành động -> động từ khi đọc (rèm / cửa cuốn bật = mở, tắt = đóng)
POWER_VERBS = {
    "POWER_ON": "bật",
    "TURN_ON": "bật",
    "POWER_OFF": "tắt",
    "TURN_OFF": "tắt",
    "OPEN": "mở",
    "CLOSE": "đóng",
}
FAILURE_REASONS = {
    "DEVICE_OFFLINE": "thiết bị đang ngoại tuyến",
    "TIMEOUT_NO_ACK": "thiết bị không phản hồi",
    "TIMEOUT": "thiết bị không phản hồi",
    "DEVICE_NOT_FOUND": "không tìm thấy thiết bị",
    "UNAUTHENTICATED": "chưa đăng nhập được hệ thống",
    "BACKEND_UNAVAILABLE": "mất kết nối máy chủ",
}


def device_label(device: Any) -> str:
    """Tên đọc lên của thiết bị: tên + phòng (nếu tên chưa có tên phòng), VD "Đèn trần Phòng khách"."""
    name = str(getattr(device, "name", "") or "").strip()
    room = str(getattr(device, "room_name", "") or "").strip()
    if room and room.lower() not in name.lower():
        return f"{name} {room}".strip()
    return name


def result_message(intent: Any, result: Any, label: str | None = None) -> str | None:
    """Câu đọc sau khi gửi lệnh; None = hành động này không cần đọc (độ sáng, phím TV, nhiệt độ...)."""
    action = str(getattr(intent, "action", "") or "")
    kind = str(getattr(intent, "kind", "DEVICE") or "DEVICE")
    ok = bool(getattr(result, "success", False))
    name = (label or getattr(intent, "target_name", None) or "").strip()
    reason = FAILURE_REASONS.get(str(getattr(result, "error_code", "") or ""), "")
    tail = f", {reason}." if reason else "."

    if kind == "SCENE":
        what = f"kịch bản {name}" if name else "kịch bản"
        return f"Đã chạy {what}." if ok else f"Không chạy được {what}{tail}"

    verb = POWER_VERBS.get(action)
    if not verb:
        return None
    if kind == "GROUP":
        what = f"nhóm {name}" if name else "nhóm thiết bị"
    else:
        what = name or "thiết bị"
    return f"Đã {verb} {what}." if ok else f"Không {verb} được {what}{tail}"


def selection_message(device: Any, index: int, total: int, candidates: list[Any] | None = None) -> str:
    """Câu đọc khi chọn 1 thiết bị trong nhiều thiết bị cùng loại. Trùng tên thì đọc thêm số thứ tự."""
    label = device_label(device)
    same = [c for c in candidates or [] if device_label(c).lower() == label.lower()]
    if len(same) > 1 and index > 0:
        return f"Đã chọn {label}, số {index} trên {total}."
    return f"Đã chọn {label}."


def control_message(active: bool, reason: str = "") -> str:
    if active:
        return "Đã bật điều khiển cử chỉ."
    if reason == "idle":
        return "Đã tự tắt điều khiển cử chỉ."
    return "Đã tắt điều khiển cử chỉ."


# --------------------------------------------------------------------------- #
# Cấu hình
# --------------------------------------------------------------------------- #

@dataclass
class AnnounceConfig:
    enabled: bool = True
    tts_url: str = DEFAULT_TTS_URL
    google_fallback: bool = True       # voice-service không chạy -> gọi thẳng Google TTS
    timeout_seconds: float = 5.0
    player_cmd: list[str] = field(default_factory=lambda: list(DEFAULT_PLAYER))
    device_power: bool = True          # bật / tắt / mở / đóng thiết bị, kịch bản, nhóm
    device_select: bool = True         # chọn thiết bị khi có nhiều thiết bị cùng loại
    control_toggle: bool = True        # bật / tắt điều khiển cử chỉ
    failures: bool = True              # đọc cả khi lệnh thất bại
    warmup: bool = True                # tải trước câu thông báo của các thiết bị khi khởi động


def _as_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "off")


def load_announce_config(settings: Any) -> AnnounceConfig:
    raw = dict(((getattr(settings, "gesture", None) or {}).get("announce")) or {})
    cfg = AnnounceConfig()
    for key in ("enabled", "google_fallback", "device_power", "device_select", "control_toggle", "failures", "warmup"):
        setattr(cfg, key, _as_bool(raw.get(key), getattr(cfg, key)))
    if raw.get("tts_url") is not None:
        cfg.tts_url = str(raw["tts_url"]).strip()
    if raw.get("timeout_seconds") is not None:
        cfg.timeout_seconds = float(raw["timeout_seconds"])
    if raw.get("player_cmd"):
        player = raw["player_cmd"]
        cfg.player_cmd = shlex.split(player) if isinstance(player, str) else [str(p) for p in player]

    cfg.enabled = _as_bool(os.getenv("GESTURE_ANNOUNCE"), cfg.enabled)
    if os.getenv("ANNOUNCE_TTS_URL") is not None:
        cfg.tts_url = os.getenv("ANNOUNCE_TTS_URL", "").strip()
    if os.getenv("ANNOUNCE_PLAYER"):
        cfg.player_cmd = shlex.split(os.environ["ANNOUNCE_PLAYER"])
    return cfg


# --------------------------------------------------------------------------- #
# Phát loa
# --------------------------------------------------------------------------- #

def audio_env() -> dict[str, str]:
    """Môi trường cho lệnh phát: service hệ thống (systemd User=...) không có XDG_RUNTIME_DIR nên không thấy
    PulseAudio/PipeWire của người dùng (nơi loa Bluetooth được ghép) -> trỏ về /run/user/<uid>."""
    env = dict(os.environ)
    if os.name != "posix" or not hasattr(os, "getuid"):
        return env
    runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if Path(runtime).is_dir():
        env["XDG_RUNTIME_DIR"] = runtime
        pulse = Path(runtime) / "pulse" / "native"
        if "PULSE_SERVER" not in env and pulse.exists():
            env["PULSE_SERVER"] = f"unix:{pulse}"
    return env


def resolve_player(cmd: list[str]) -> list[str] | None:
    for candidate in (cmd, *FALLBACK_PLAYERS):
        if candidate and shutil.which(candidate[0]):
            return list(candidate)
    return None


class Announcer:
    """Hàng đợi đọc thông báo chạy nền: say() không chặn vòng lặp camera.

    Chỉ giữ tối đa `max_pending` câu chưa đọc (bỏ câu cũ nhất): đổi đèn liên tục thì chỉ đọc đèn cuối,
    không đọc dồn lại sau vài giây.
    """

    def __init__(
        self,
        config: AnnounceConfig,
        cache_dir: Path | None = CACHE_DIR,
        fetcher: Callable[[str], bytes] | None = None,
        player: Callable[[bytes], None] | None = None,
        max_pending: int = 2,
        max_disk_files: int = 400,
    ):
        self.config = config
        self.cache_dir = cache_dir
        self.max_disk_files = max_disk_files
        self._fetch = fetcher or self._fetch_http
        self._pending: collections.deque[str] = collections.deque(maxlen=max(1, max_pending))
        self._cond = threading.Condition()
        self._memory: dict[str, bytes] = {}
        self._cache_lock = threading.Lock()
        self._stopped = False
        self._env = audio_env()
        self._http: Any = None
        self._voice_down_until = 0.0

        if player is not None:
            self._play = player
            self.player_cmd: list[str] | None = None
        else:
            self.player_cmd = resolve_player(config.player_cmd)
            self._play = self._play_external
            if self.player_cmd is None:
                log.warning("Không tìm thấy lệnh phát âm thanh (%s, mpg123, mpv) -> tắt thông báo bằng loa. "
                            "Trên Orange Pi: sudo apt install ffmpeg", config.player_cmd[0] if config.player_cmd else "")
                self.config.enabled = False

        self._thread: threading.Thread | None = None
        if self.config.enabled:
            self._thread = threading.Thread(target=self._worker, name="announcer", daemon=True)
            self._thread.start()
            log.info("Thông báo bằng loa: BẬT (TTS %s, phát bằng %s)", config.tts_url or "Google",
                     (self.player_cmd or ["(tuỳ chỉnh)"])[0])

    @property
    def enabled(self) -> bool:
        return self.config.enabled and not self._stopped

    # ---------------- API ----------------
    def say(self, text: str | None) -> None:
        text = (text or "").strip()
        if not text or not self.enabled:
            return
        with self._cond:
            if text in self._pending:
                return
            self._pending.append(text)
            self._cond.notify()
        log.info("Loa: %s", text)

    def warmup(self, phrases: list[str]) -> None:
        """Tải trước (không phát) các câu sẽ đọc, chạy nền, để lần đọc đầu tiên không phải chờ mạng."""
        if not self.enabled or not phrases:
            return
        unique = [p for p in dict.fromkeys(p.strip() for p in phrases if p and p.strip())]

        def _run() -> None:
            fetched = 0
            for phrase in unique:
                if self._stopped:
                    return
                if self._cached(phrase) is None and self.audio_for(phrase):
                    fetched += 1
                    time.sleep(0.2)
            log.info("Thông báo bằng loa: đã tải trước %d/%d câu", fetched, len(unique))

        threading.Thread(target=_run, name="announcer-warmup", daemon=True).start()

    def close(self) -> None:
        with self._cond:
            self._stopped = True
            self._pending.clear()
            self._cond.notify_all()
        if self._http is not None:
            try:
                self._http.close()
            except Exception:
                pass

    # ---------------- worker ----------------
    def _worker(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._stopped:
                    self._cond.wait()
                if self._stopped:
                    return
                text = self._pending.popleft()
            try:
                data = self.audio_for(text)
                if data:
                    self._play(data)
                else:
                    log.warning("Không lấy được âm thanh cho: %s", text)
            except Exception as exc:  # loa lỗi không được làm chết vòng lặp cử chỉ
                log.warning("Lỗi đọc thông báo '%s': %s", text, exc)

    # ---------------- âm thanh ----------------
    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha256(text.strip().lower().encode("utf-8")).hexdigest()[:24]

    def _cached(self, text: str) -> bytes | None:
        key = self._key(text)
        with self._cache_lock:
            if key in self._memory:
                return self._memory[key]
        if self.cache_dir:
            path = self.cache_dir / f"{key}.mp3"
            try:
                data = path.read_bytes() if path.is_file() else b""
            except OSError:
                data = b""
            if data:
                with self._cache_lock:
                    self._memory[key] = data
                return data
        return None

    def _store(self, text: str, data: bytes) -> None:
        key = self._key(text)
        with self._cache_lock:
            self._memory[key] = data
        if not self.cache_dir:
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / f"{key}.mp3").write_bytes(data)
            files = sorted(self.cache_dir.glob("*.mp3"), key=lambda p: p.stat().st_mtime)
            for old in files[: max(0, len(files) - self.max_disk_files)]:
                old.unlink(missing_ok=True)
        except OSError as exc:
            log.debug("Không ghi được cache âm thanh: %s", exc)

    def audio_for(self, text: str) -> bytes:
        cached = self._cached(text)
        if cached:
            return cached
        try:
            data = self._fetch(text)
        except Exception as exc:
            log.warning("TTS lỗi cho '%s': %s", text, exc)
            data = b""
        if data:
            self._store(text, data)
        return data

    def _client(self) -> Any:
        if self._http is None:
            import httpx

            self._http = httpx.Client(timeout=self.config.timeout_seconds, follow_redirects=True)
        return self._http

    def _fetch_http(self, text: str) -> bytes:
        """voice-service (cùng giọng Voice AI) -> Google TTS dự phòng."""
        http = self._client()
        if self.config.tts_url and time.monotonic() >= self._voice_down_until:
            try:
                headers = {}
                if os.getenv("VOICE_API_KEY"):
                    headers["X-API-Key"] = os.environ["VOICE_API_KEY"]
                r = http.get(self.config.tts_url, params={"text": text}, headers=headers)
                if r.status_code == 200 and len(r.content) > 256:
                    return r.content
                log.warning("voice-service TTS trả về %s cho '%s'", r.status_code, text)
            except Exception as exc:
                # voice-service đang tắt: thử lại sau 30s, trong lúc đó dùng Google
                self._voice_down_until = time.monotonic() + 30.0
                log.warning("Không gọi được voice-service TTS (%s): %s", self.config.tts_url, exc)
        if not self.config.google_fallback:
            return b""
        r = http.get(
            "https://translate.google.com/translate_tts",
            params={"ie": "UTF-8", "client": "tw-ob", "tl": "vi", "q": text[:200]},
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://translate.google.com/"},
        )
        return r.content if r.status_code == 200 and len(r.content) > 256 else b""

    def _play_external(self, data: bytes) -> None:
        if not self.player_cmd:
            return
        try:
            subprocess.run(self.player_cmd, input=data, env=self._env, timeout=30,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            log.warning("Phát âm thanh quá 30s -> bỏ qua")
        except OSError as exc:
            log.warning("Lỗi phát âm thanh: %s", exc)


# --------------------------------------------------------------------------- #
# Gắn vào Gesture AI
# --------------------------------------------------------------------------- #

def warmup_phrases(devices: Any, cfg: AnnounceConfig) -> list[str]:
    """Các câu có thể đọc với danh sách thiết bị hiện tại (để tải trước)."""
    from .intent.catalog import DEVICE_TYPES

    phrases: list[str] = []
    if cfg.control_toggle:
        phrases += [control_message(True), control_message(False), control_message(False, "idle")]
    for dtype in DEVICE_TYPES:
        candidates = devices.candidates(dtype)
        for idx, dev in enumerate(candidates, start=1):
            label = device_label(dev)
            if cfg.device_select and len(candidates) > 1:
                phrases.append(selection_message(dev, idx, len(candidates), candidates))
            if cfg.device_power:
                on, off = ("mở", "đóng") if dtype in ("CURTAIN", "ROLLING_DOOR") else ("bật", "tắt")
                phrases += [f"Đã {on} {label}.", f"Đã {off} {label}."]
    return phrases


class GestureAnnouncer:
    """Nối Announcer với GestureStateManager (chọn thiết bị, bật / tắt điều khiển) và kết quả lệnh."""

    def __init__(self, announcer: Announcer, state_mgr: Any):
        self.announcer = announcer
        self.cfg = announcer.config
        self.state_mgr = state_mgr
        if self.cfg.device_select:
            state_mgr.on_select = self._on_select
        if self.cfg.control_toggle:
            state_mgr.on_control = self._on_control

    @property
    def active(self) -> bool:
        """Chủ nhà bật / tắt loa thông báo cử chỉ trong app SYNA (gesture-settings speakerAnnouncements)."""
        return bool(getattr(self.state_mgr, "speaker_enabled", True))

    def _say(self, text: str | None) -> None:
        if self.active:
            self.announcer.say(text)

    def _on_select(self, device: Any, index: int, total: int) -> None:
        candidates = self.state_mgr.devices.candidates(device.type)
        self._say(selection_message(device, index, total, candidates))

    def _on_control(self, active: bool, reason: str) -> None:
        # startup: camera vừa mở, người dùng chưa làm gì; setting: chủ nhà bật / tắt yêu cầu 2 tay SHAKA trong app
        if reason in ("startup", "setting"):
            return
        self._say(control_message(active, reason))

    def on_result(self, intent: Any, result: Any) -> None:
        if not self.cfg.device_power:
            return
        if not getattr(result, "success", False) and not self.cfg.failures:
            return
        label = None
        if getattr(intent, "kind", "DEVICE") == "DEVICE":
            device = self.state_mgr.devices.get(intent.device_id)
            label = device_label(device) if device else None
        self._say(result_message(intent, result, label))

    def warmup(self) -> None:
        if self.cfg.warmup:
            self.announcer.warmup(warmup_phrases(self.state_mgr.devices, self.cfg))

    def close(self) -> None:
        self.announcer.close()


def build_gesture_announcer(settings: Any, state_mgr: Any) -> GestureAnnouncer | None:
    cfg = load_announce_config(settings)
    if not cfg.enabled:
        log.info("Thông báo bằng loa: TẮT (gesture.announce.enabled / GESTURE_ANNOUNCE)")
        return None
    announcer = Announcer(cfg)
    if not announcer.enabled:
        return None
    return GestureAnnouncer(announcer, state_mgr)
