"""Theo dõi trạng thái ONLINE của máy tính từ PC agent (HestaSmartHomePcService) qua backend_hesta.

Dùng cho chế độ "Giám sát con chơi game, xem TV":
- Máy tính đang online (agent kết nối MQTT -> backend cập nhật Device status=ONLINE, power=ON) và phụ huynh
  BẬT giám sát -> bắt đầu đếm thời gian chơi máy tính ngay (không cần camera nhìn thấy laptop / PC, và vẫn
  đếm kể cả khi Camera giám sát chưa bật hoặc đang chạy camera khác).
- Khi Camera giám sát (`run_tv`) đang chạy -> `run_tv` trực tiếp dùng `ComputerStatusPoller` để đếm chung
  cả TV (qua camera) lẫn máy tính (qua agent).
- Khi Camera giám sát KHÔNG chạy -> `BackgroundComputerMonitor` chạy nền trong FastAPI (`app/api.py`) tiếp
  tục đếm giờ máy tính, cập nhật `data/tv/watch_log.json`, `data/tv/live.json`, và gửi báo cáo quá giờ vào
  `data/tv/alerts.jsonl` (app nhận qua `/monitor/*` và `/notifications`).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..config import Settings
from ..study.tracker import StudyLog, today
from .watch import (
    ALERTS_FILE,
    COMPUTER,
    LIVE_FILE,
    SESSION_FILE,
    SHARED_ID,
    SHARED_NAME,
    TV,
    WATCH_IDS,
    WATCH_LOG,
    WATCH_NAMES,
    ActivityCounter,
    MonitorMode,
    SharedBudgetCounter,
    alert_title,
    append_alert,
    clear_session_state,
    is_camera_live_fresh,
    load_session_state,
    save_session_state,
    write_live,
)

log = logging.getLogger("perception.tv.computer")

COMPUTER_DEVICE_TYPES = frozenset({"COMPUTER", "PC", "LAPTOP", "DESKTOP"})
COMPUTER_SOURCE_AGENT = "agent"
COMPUTER_SOURCE_CAMERA = "camera"
COMPUTER_SOURCE_BOTH = "both"
VALID_COMPUTER_SOURCES = frozenset({COMPUTER_SOURCE_AGENT, COMPUTER_SOURCE_CAMERA, COMPUTER_SOURCE_BOTH})


def normalize_computer_source(value: Any) -> str:
    raw = str(value or COMPUTER_SOURCE_AGENT).strip().lower()
    return raw if raw in VALID_COMPUTER_SOURCES else COMPUTER_SOURCE_AGENT


def is_computer_device(device: dict[str, Any]) -> bool:
    raw_type = str(device.get("deviceType") or device.get("type") or "").strip().upper()
    return raw_type in COMPUTER_DEVICE_TYPES


@dataclass(frozen=True)
class ComputerStatus:
    """Trạng thái máy tính lấy từ backend_hesta (do HestaSmartHomePcService báo qua MQTT)."""

    online: bool = False
    status: str = "UNCONFIGURED"  # ONLINE | OFF | OFFLINE | UNCONFIGURED | UNREACHABLE
    device_id: str = ""
    name: str = ""
    user: str = ""
    checked_at: float = 0.0


def parse_computer_device(device: dict[str, Any], now: float = 0.0) -> ComputerStatus:
    """Chuyển DeviceResponse của backend thành trạng thái đang bật / online của máy tính.

    - ``status`` != ONLINE/ACTIVE -> OFFLINE (mất điện, tắt máy, Last Will -> luôn coi là không online,
      kể cả khi ``currentState.power`` cũ trong DB vẫn còn ON).
    - ``status`` == ONLINE/ACTIVE:
      - không có trường ``power`` -> ONLINE (agent chỉ báo status ONLINE/OFFLINE).
      - ``power`` ON / true / 1 -> ONLINE (agent đang chạy và có người dùng).
      - ``power`` OFF với ``reason == AGENT_STOP`` -> ONLINE (chỉ xảy ra nếu agent chỉ gửi status kết nối lại
        sau bản cũ; HestaSmartHomePcService thật sẽ gửi OFFLINE ngay sau AGENT_STOP và gửi state mới khi kết nối).
      - ``power`` OFF khác (NO_USER, REMOTE_SHUTDOWN, CURFEW, DAILY_LIMIT...) -> OFF (không đếm).
    """
    device_id = str(device.get("id") or device.get("deviceId") or "").strip()
    name = str(device.get("name") or "").strip() or "Máy tính"
    raw_status = str(device.get("status") or "").strip().upper()
    state = device.get("currentState") if isinstance(device.get("currentState"), dict) else {}
    user = str(state.get("user") or "").strip()

    if raw_status not in ("ONLINE", "ACTIVE"):
        return ComputerStatus(online=False, status="OFFLINE", device_id=device_id, name=name, user=user,
                              checked_at=now)

    power = state.get("power")
    if power is not None:
        power_on = (power is True) or (str(power).strip().upper() in ("ON", "TRUE", "1"))
        reason = str(state.get("reason") or "").strip().upper()
        if not power_on and reason != "AGENT_STOP":
            return ComputerStatus(online=False, status="OFF", device_id=device_id, name=name, user=user,
                                  checked_at=now)

    return ComputerStatus(online=True, status="ONLINE", device_id=device_id, name=name, user=user, checked_at=now)


def _extract_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "devices", "homes", "content"):
            val = payload.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


class ComputerStatusPoller:
    """Hỏi trạng thái thiết bị COMPUTER từ backend_hesta theo chu kỳ trên luồng nền.

    - Nếu đã cấu hình ``device_id`` (``home.devices.computer.id`` / ``COMPUTER_DEVICE_ID``): hỏi thẳng
      ``GET /api/v1/devices/{deviceId}``; nếu 404 thì tự tìm thiết bị loại ``COMPUTER`` trong nhà.
    - Nếu chưa cấu hình ``device_id``: tự tìm trong ``GET /api/v1/homes/{homeId}/devices`` (ưu tiên máy đang
      online nếu nhà có nhiều máy tính).
    - Lỗi mạng thoáng qua ngắn hơn ``error_grace_seconds``: giữ trạng thái gần nhất để không đứt lượt đếm.
    """

    def __init__(
        self,
        client: Any,
        device_id: str = "",
        home_id: str = "",
        poll_interval: float = 3.0,
        error_grace_seconds: float = 15.0,
    ):
        self._client = client
        self._device_id = (device_id or "").strip()
        self._home_id = (home_id or "").strip()
        self._resolved_home_id = self._home_id
        self._poll_interval = max(1.0, float(poll_interval))
        self._error_grace = max(0.0, float(error_grace_seconds))
        self._lock = threading.Lock()
        self._status = ComputerStatus(status="UNCONFIGURED" if not (self._device_id or self._home_id) else "OFFLINE",
                                      device_id=self._device_id)
        self._last_ok: ComputerStatus | None = None
        self._last_error_logged: float = -1e9
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def current(self) -> ComputerStatus:
        with self._lock:
            return self._status

    def _resolve_home_id(self) -> str:
        if self._resolved_home_id:
            return self._resolved_home_id
        raw = self._client.get_json("/api/v1/homes/my-homes")
        homes = _extract_list(raw)
        if homes:
            hid = str(homes[0].get("id") or homes[0].get("homeId") or "").strip()
            if hid:
                self._resolved_home_id = hid
                return hid
        return ""

    def _discover_from_home(self, now: float) -> ComputerStatus:
        home_id = self._resolve_home_id()
        if not home_id:
            return ComputerStatus(online=False, status="UNCONFIGURED", checked_at=now)
        raw = self._client.get_json(f"/api/v1/homes/{home_id}/devices")
        computers = [d for d in _extract_list(raw) if is_computer_device(d)]
        if not computers:
            return ComputerStatus(online=False, status="UNCONFIGURED", checked_at=now)
        parsed = [parse_computer_device(d, now) for d in computers]
        for st in parsed:
            if st.online:
                return st
        return parsed[0]

    def _fetch_once(self, now: float) -> ComputerStatus:
        from ..command.device_client import DeviceNotFoundError

        if self._device_id:
            try:
                dev = self._client.get_device_detail(self._device_id)
                return parse_computer_device(dev, now)
            except DeviceNotFoundError:
                log.debug("Thiết bị máy tính %s không tồn tại trên backend -> thử tìm theo nhà", self._device_id)
        return self._discover_from_home(now)

    def poll_once(self, now: float | None = None) -> ComputerStatus:
        now = time.monotonic() if now is None else float(now)
        try:
            st = self._fetch_once(now)
            with self._lock:
                self._status = st
                self._last_ok = st
            return st
        except Exception as exc:  # noqa: BLE001 - lỗi mạng / auth không được làm chết vòng giám sát
            if now - self._last_error_logged >= 30.0:
                log.warning("Không đọc được trạng thái máy tính từ backend: %s", exc)
                self._last_error_logged = now
            with self._lock:
                if self._last_ok is not None and now - self._last_ok.checked_at <= self._error_grace:
                    return self._last_ok
                fallback = ComputerStatus(
                    online=False,
                    status="UNREACHABLE",
                    device_id=self._device_id or (self._last_ok.device_id if self._last_ok else ""),
                    name=self._last_ok.name if self._last_ok else "",
                    checked_at=now,
                )
                self._status = fallback
                return fallback

    def trigger(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="computer-status-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            self.poll_once()
            self._wake.wait(self._poll_interval)


def build_computer_poller(settings: Settings) -> ComputerStatusPoller:
    """Tạo ``ComputerStatusPoller`` nối tới backend_hesta theo cấu hình hiện tại."""
    from ..command.auth_client import AuthClient
    from ..command.device_client import DeviceClient

    home = settings.home or {}
    tv_cfg = home.get("tv") or {}
    comp_cfg = (home.get("devices") or {}).get("computer") or {}
    device_id = str(comp_cfg.get("id") or "").strip()
    home_id = str(settings.gesture_home_id or (settings.face or {}).get("home_id") or "").strip()
    poll_interval = float(tv_cfg.get("computer_poll_seconds", 3.0))
    auth = AuthClient(
        base_url=settings.backend_base_url,
        token=settings.backend_token,
        email=settings.backend_email,
        password=settings.backend_password,
    )
    client = DeviceClient(base_url=settings.backend_base_url, auth=auth, timeout=5.0)
    return ComputerStatusPoller(client=client, device_id=device_id, home_id=home_id, poll_interval=poll_interval)


def discover_computer_device_id(settings: Settings) -> str:
    """Tìm id thiết bị COMPUTER trên backend (ưu tiên máy đang online) khi config.yaml chưa điền id."""
    poller = build_computer_poller(settings)
    st = poller.poll_once()
    return st.device_id


class BackgroundComputerMonitor:
    """Đếm thời gian chơi máy tính theo agent ngay cả khi Camera giám sát (`tv_room`) chưa bật.

    - Nếu Camera giám sát đang chạy (`is_camera_running()` = True), lớp này nhường toàn quyền ghi
      ``watch_log.json`` / ``live.json`` / ``alerts.jsonl`` cho tiến trình camera (`run_tv`).
    - Trước khi camera bắt đầu (`hand_off()`) hoặc khi camera dừng, trạng thái lượt đếm được lưu / đọc qua
      ``data/tv/session.json`` để đồng hồ liên tục không bị về 0 và không gửi trùng cảnh báo.
    """

    def __init__(
        self,
        data_root: Path,
        tv_cfg: dict[str, Any] | None,
        poller: ComputerStatusPoller,
        is_camera_running: Callable[[], bool] | None = None,
        on_alert: Callable[[dict[str, Any]], None] | None = None,
        tick_interval: float = 1.0,
    ):
        self.root = Path(data_root)
        self.tv_cfg = dict(tv_cfg or {})
        self.computer_source = normalize_computer_source(self.tv_cfg.get("computer_source", COMPUTER_SOURCE_AGENT))
        self.poller = poller
        self.live_path = self.root / LIVE_FILE
        self.alerts_path = self.root / ALERTS_FILE
        self.session_path = self.root / SESSION_FILE
        self._is_camera_running = is_camera_running or (lambda: is_camera_live_fresh(self.live_path))
        self._on_alert = on_alert
        self._tick_interval = max(0.2, float(tick_interval))
        self.monitor = MonitorMode.from_config(self.root, self.tv_cfg)
        self.watch_log = StudyLog(self.root / WATCH_LOG)
        grace = float(self.tv_cfg.get("grace_seconds", 15))
        min_session = float(self.tv_cfg.get("min_session_seconds", 30))
        self.pc_counter = ActivityCounter(COMPUTER, grace_seconds=0.0, min_session_seconds=0.0)
        self.budget = SharedBudgetCounter(grace, min_session, instant_activities=(COMPUTER,))
        self._owning = False
        self._last_online: bool | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return self.computer_source in (COMPUTER_SOURCE_AGENT, COMPUTER_SOURCE_BOTH)

    def _save_handoff(self, wall: float) -> None:
        self.watch_log.flush()
        s = self.monitor.settings
        if s.active and (self.pc_counter.continuous > 0 or self.pc_counter.alerter._fired_at is not None
                         or self.budget.alerter._fired_at is not None):
            save_session_state(
                self.session_path,
                s.since,
                self.pc_counter.continuous,
                self.pc_counter.alerter._fired_at,
                self.budget.alerter._fired_at,
                now=wall,
            )
        else:
            clear_session_state(self.session_path)

    def _acquire(self, now: float, wall: float) -> None:
        self.watch_log.reload()
        self.monitor.reload()
        s = self.monitor.settings
        saved = load_session_state(self.session_path, s.since, now=wall) if s.active else None
        if saved is not None:
            cont = float(saved.get("computer_continuous") or 0.0)
            self.pc_counter.restore(s, cont, saved.get("computer_fired_at"), now)
            self.budget.restore(s, cont > 0, saved.get("shared_fired_at"), now)
        else:
            self.pc_counter._reset()
            self.pc_counter._active = s.active
            self.budget = SharedBudgetCounter(self.budget.grace_seconds, self.budget.min_session_seconds,
                                              instant_activities=(COMPUTER,))
        self._owning = True

    def hand_off(self, wall: float | None = None) -> None:
        """Gọi ngay trước khi bật Camera giám sát: ghi xong watch_log + session để camera tiếp nối liền mạch."""
        with self._lock:
            if not self._owning:
                return
            self._save_handoff(time.time() if wall is None else float(wall))
            self._owning = False

    def on_settings_changed(self) -> None:
        self.poller.trigger()
        self._wake.set()

    def _emit_alert(self, alert: dict[str, Any]) -> None:
        append_alert(self.alerts_path, alert)
        if self._on_alert is not None:
            self._on_alert(alert)
        else:
            from ..notify import notify_parent

            toast = bool(self.tv_cfg.get("windows_notification", True))
            notify_parent(f"SYNA - {alert_title(alert)}", alert["message"], toast=toast)

    def tick(self, now: float | None = None, wall: float | None = None, sync_poll: bool = False) -> dict[str, Any] | None:
        """Một nhịp giám sát nền (mỗi ~1 giây). Trả về dữ liệu ``live.json`` đã ghi, hoặc None khi camera đang chạy."""
        if not self.enabled:
            return None
        now = time.monotonic() if now is None else float(now)
        wall = time.time() if wall is None else float(wall)

        with self._lock:
            if self._is_camera_running():
                if self._owning:
                    self._save_handoff(wall)
                    self._owning = False
                return None

            if not self._owning:
                self._acquire(now, wall)

            self.monitor.reload()
            s = self.monitor.settings
            pc = self.poller.poll_once(now) if sync_poll else self.poller.current

            if pc.online != self._last_online:
                self._last_online = pc.online
                log.info("Trạng thái máy tính (agent): %s (%s%s)", pc.status, pc.name or "Máy tính",
                         f", user={pc.user}" if pc.user else "")

            doing_pc = pc.online
            added, alert = self.pc_counter.update(s, doing_pc, 0, now, by_agent=True, device_label=pc.name)
            if added:
                self.watch_log.add(WATCH_IDS[COMPUTER], WATCH_NAMES[COMPUTER], added, ts=wall)
            if alert:
                self._emit_alert(alert)

            doing_now = {TV: False, COMPUTER: doing_pc}
            shared_added = self.budget.update(s, doing_now, now)
            if shared_added:
                self.watch_log.add(SHARED_ID, SHARED_NAME, shared_added, ts=wall)
            day = today(wall)
            shared_used = self.watch_log.on_day(SHARED_ID, day)
            used_by = {TV: self.watch_log.on_day(WATCH_IDS[TV], day),
                       COMPUTER: self.watch_log.on_day(WATCH_IDS[COMPUTER], day)}
            shared_alert = self.budget.check(s, shared_used, doing_now, 0, used_by, computer_by_agent=True)
            if shared_alert:
                self._emit_alert(shared_alert)

            self.watch_log.flush()
            if s.active and (self.pc_counter.continuous > 0 or self.pc_counter.alerter._fired_at is not None
                             or self.budget.alerter._fired_at is not None):
                save_session_state(
                    self.session_path, s.since, self.pc_counter.continuous,
                    self.pc_counter.alerter._fired_at, self.budget.alerter._fired_at, now=wall,
                )
            elif not s.active:
                clear_session_state(self.session_path)

            live = {
                "camera_running": False,
                "active": s.active,
                "since": s.since,
                "alert_minutes": s.alert_minutes,
                "computer_alert_minutes": s.computer_alert_minutes,
                "shared_limit": s.shared_limit,
                "shared_minutes": s.shared_minutes,
                "shared_counting": self.budget.tracker.counting,
                "shared_today_seconds": round(shared_used, 1),
                "people": 0,
                "tv": "CAMERA_OFF",
                "watching": False,
                "counting": False,
                "continuous_seconds": 0.0,
                "today_seconds": round(used_by[TV], 1),
                "computers": [],
                "computer_source": self.computer_source,
                "computer_online": pc.online,
                "computer_status": pc.status,
                "computer_name": pc.name,
                "computer_user": pc.user,
                "computer_device_id": pc.device_id,
                "computer_in_use": doing_pc,
                "computer_counting": self.pc_counter.tracker.counting,
                "computer_continuous_seconds": round(self.pc_counter.continuous, 1),
                "computer_today_seconds": round(used_by[COMPUTER], 1),
            }
            write_live(self.live_path, live)
            return live

    def start(self) -> None:
        if not self.enabled:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self.poller.start()
        self._thread = threading.Thread(target=self._run, name="computer-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.poller.stop()
        with self._lock:
            if self._owning:
                self._save_handoff(time.time())
                self._owning = False

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - luồng nền không được chết
                log.exception("Lỗi giám sát thời gian máy tính chạy nền")
            self._wake.wait(self._tick_interval)

