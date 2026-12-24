"""Camera giám sát: chế độ "Giám sát con chơi game, xem TV" + logic quyết định khi nào gửi báo cáo.

Chỉ khi BẬT chế độ giám sát (nút trong cửa sổ trung tâm, tab "Giám sát con", hoặc phím G / nút trên cửa sổ
camera) thì mới đếm giờ, riêng cho từng hoạt động:
    tv        có người + TV đang bật liên tục quá ``alert_minutes`` phút          -> báo
    computer  có người NGỒI TRƯỚC laptop / PC liên tục quá ``computer_alert_minutes`` phút -> báo, kèm nút
              "Tắt máy tính" (phụ huynh tắt từ xa: cửa sổ trung tâm, sau này qua app - xem app/api.py; máy tính
              cần agent nhận lệnh tắt - xem KE_HOACH_AGENT_WINDOWS.md)
    repeat_minutes  vẫn tiếp tục thì nhắc lại mỗi K phút (0 = chỉ báo 1 lần mỗi lượt)
Gộp hạn mức (``shared_limit``, mặc định bật trong config): TV và máy tính dùng CHUNG một quỹ giờ chơi
``shared_minutes`` phút mỗi ngày, thay cho 2 giới hạn riêng ở trên - chuyển từ TV sang máy tính vẫn trừ tiếp vào
quỹ, nghỉ giữa chừng không được cộng lại. Hết quỹ mà vẫn xem / chơi -> báo. Sang ngày mới quỹ đầy lại.

Các file:
    data/tv/monitor.json    cửa sổ trung tâm, camera (phím G / + - [ ]) và API cùng ghi, bên kia đọc lại khi file đổi
        {"active": true, "since": 1764000000.0, "alert_minutes": 30, "computer_alert_minutes": 30,
         "repeat_minutes": 0, "shared_limit": true, "shared_minutes": 60}
        (bản cũ: data/tv/away.json của chế độ "Ra khỏi nhà" -> tự đọc sang lần đầu)
    data/tv/watch_log.json  camera ghi: tổng giờ xem TV (khoá tv_room) / ngồi máy tính (khoá computer) / quỹ chung
                            đã dùng (khoá shared) khi đang giám sát, theo ngày (định dạng StudyLog)
    data/tv/live.json       camera ghi mỗi giây: số người, TV bật không, ai đang ngồi máy tính, đã liên tục bao lâu
    data/tv/alerts.jsonl    camera ghi: mỗi dòng 1 báo cáo -> cửa sổ trung tâm hiện lên (kèm nút tắt thiết bị);
                            sau này gửi lên backend -> thông báo đẩy trong app
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

from ..study.tracker import StudyTracker, _read_json, _write_json, fmt_duration

log = logging.getLogger("perception.tv.watch")

MONITOR_FILE = "data/tv/monitor.json"
LEGACY_AWAY_FILE = "data/tv/away.json"  # chế độ "Ra khỏi nhà" cũ
WATCH_LOG = "data/tv/watch_log.json"
LIVE_FILE = "data/tv/live.json"
SESSION_FILE = "data/tv/session.json"  # giữ lượt đếm máy tính khi bật / tắt Camera giám sát
MIN_ALERT_MINUTES = 0.25  # giới hạn xem TV / ngồi máy tính nhỏ nhất: 15 giây
ALERTS_FILE = "data/tv/alerts.jsonl"
MODE_NAME = "Giám sát con chơi game, xem TV"

TV, COMPUTER = "tv", "computer"  # 2 hoạt động được đếm riêng (cũng là khoá thiết bị trong home.devices)
ACTIVITIES = (TV, COMPUTER)
SHARED_KIND = "MONITOR_SHARED"  # ``kind`` của báo cáo hết quỹ chung
WATCH_IDS = {TV: "tv_room", COMPUTER: "computer"}  # khoá trong watch_log.json
WATCH_NAMES = {TV: "Xem TV", COMPUTER: "Ngồi máy tính"}
DEVICE_NAMES = {TV: "TV", COMPUTER: "máy tính"}
SHARED_ID, SHARED_NAME = "shared", "Quỹ giờ chơi chung"  # khoá quỹ chung trong watch_log.json
# giữ tên cũ cho phần còn lại của dự án
WATCH_ID, WATCH_NAME = WATCH_IDS[TV], WATCH_NAMES[TV]


def fmt_limit(minutes: float) -> str:
    """Giới hạn (phút) -> chữ: 0.25 -> "15 giây", 1.5 -> "1 phút 30 giây", 30 -> "30 phút"."""
    m, s = divmod(int(round(float(minutes) * 60)), 60)
    if s == 0:
        return f"{m} phút"
    return f"{m} phút {s} giây" if m else f"{s} giây"


@dataclass(frozen=True)
class MonitorSettings:
    active: bool = False  # đang giám sát -> đếm giờ xem TV / ngồi máy tính
    since: float = 0.0  # lúc bật chế độ (time.time())
    alert_minutes: float = 30.0  # TV
    repeat_minutes: float = 0.0
    computer_alert_minutes: float = 30.0  # máy tính (laptop / PC)
    shared_limit: bool = False  # True = TV + máy tính dùng chung 1 quỹ / ngày (2 giới hạn riêng không áp dụng)
    shared_minutes: float = 60.0  # quỹ chung mỗi ngày

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "MonitorSettings":
        data = data or {}
        kwargs: dict[str, Any] = {}
        for f in fields(cls):
            value = data.get(f.name)
            if value is None:
                continue
            if f.type in ("bool", bool):
                kwargs[f.name] = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
            else:
                try:
                    kwargs[f.name] = max(0.0, float(value))
                except (TypeError, ValueError):
                    continue
        return cls(**kwargs)

    def minutes_for(self, activity: str) -> float:
        return self.computer_alert_minutes if activity == COMPUTER else self.alert_minutes

    def describe(self) -> str:
        parts = []
        if self.shared_limit:
            if self.shared_minutes <= 0:
                return "chưa đặt số phút"
            text = f"TV + máy tính hôm nay > {fmt_limit(self.shared_minutes)} (quỹ chung)"
        else:
            if self.alert_minutes > 0:
                parts.append(f"xem TV > {fmt_limit(self.alert_minutes)}")
            if self.computer_alert_minutes > 0:
                parts.append(f"ngồi máy tính > {fmt_limit(self.computer_alert_minutes)}")
            if not parts:
                return "chưa đặt số phút"
            text = "liên tục " + ", ".join(parts)
        if self.repeat_minutes > 0:
            text += f", nhắc lại mỗi {self.repeat_minutes:g} phút"
        return text


class MonitorMode:
    """Trạng thái giám sát lưu ở data/tv/monitor.json -> nút ở cửa sổ trung tâm, phím G trên cửa sổ camera và
    API luôn khớp nhau. Bên nào cũng gọi ``reload()`` định kỳ để thấy thay đổi của bên kia."""

    def __init__(self, path: Path, default_minutes: float = 30.0, default_computer_minutes: float | None = None,
                 legacy_path: Path | None = None, shared_limit: bool = False, default_shared_minutes: float = 60.0):
        self.path = Path(path)
        self.settings = MonitorSettings(
            alert_minutes=default_minutes,
            computer_alert_minutes=default_minutes if default_computer_minutes is None else default_computer_minutes,
            shared_limit=shared_limit, shared_minutes=default_shared_minutes)
        self._stamp: tuple[int, int] | None = None
        if legacy_path is not None and not self.path.exists() and Path(legacy_path).exists():
            old = _read_json(Path(legacy_path))  # số phút đã đặt ở chế độ "Ra khỏi nhà" cũ
            if old:
                self.settings = MonitorSettings.from_dict({**asdict(self.settings), **old, "active": False,
                                                           "since": 0.0})
                self.save()
        self.reload()

    @classmethod
    def from_config(cls, root: Path, cfg: dict[str, Any] | None) -> "MonitorMode":
        """``cfg`` = home.tv trong config.yaml (giá trị mặc định khi monitor.json chưa có trường đó)."""
        cfg = cfg or {}
        default_min = float(cfg.get("default_alert_minutes", 30))
        return cls(Path(root) / MONITOR_FILE, default_min, float(cfg.get("default_computer_alert_minutes", default_min)),
                   legacy_path=Path(root) / LEGACY_AWAY_FILE, shared_limit=bool(cfg.get("shared_limit", True)),
                   default_shared_minutes=float(cfg.get("default_shared_minutes", 60)))

    @property
    def active(self) -> bool:
        return self.settings.active

    def reload(self) -> bool:
        """Đọc lại file nếu đã đổi. True nếu cài đặt thay đổi."""
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return False
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp == self._stamp:
            return False
        self._stamp = stamp
        data = _read_json(self.path)
        if not data:
            return False
        new = MonitorSettings.from_dict({**asdict(self.settings), **data})
        changed, self.settings = new != self.settings, new
        return changed

    def set_active(self, active: bool, now: float | None = None) -> MonitorSettings:
        self.reload()  # không ghi đè số phút bên kia vừa đổi
        if active != self.settings.active:
            self.settings = replace(self.settings, active=active,
                                    since=(time.time() if now is None else now) if active else 0.0)
            self.save()
        return self.settings

    def set_minutes(self, alert_minutes: float | None = None, repeat_minutes: float | None = None,
                    computer_minutes: float | None = None, shared_minutes: float | None = None,
                    shared_limit: bool | None = None) -> MonitorSettings:
        """Đổi số phút (None = giữ nguyên). ``alert_minutes`` là của TV."""
        self.reload()
        s = self.settings
        self.settings = replace(
            s,
            alert_minutes=max(0.0, float(s.alert_minutes if alert_minutes is None else alert_minutes)),
            repeat_minutes=max(0.0, float(s.repeat_minutes if repeat_minutes is None else repeat_minutes)),
            computer_alert_minutes=max(0.0, float(s.computer_alert_minutes if computer_minutes is None
                                                  else computer_minutes)),
            shared_minutes=max(0.0, float(s.shared_minutes if shared_minutes is None else shared_minutes)),
            shared_limit=s.shared_limit if shared_limit is None else bool(shared_limit))
        self.save()
        return self.settings

    def save(self) -> None:
        _write_json(self.path, asdict(self.settings))
        st = self.path.stat()
        self._stamp = (st.st_mtime_ns, st.st_size)


class WatchAlerter:
    """Quyết định gửi báo cáo cho 1 hoạt động (logic thuần, có test). Mỗi lượt liên tục báo 1 lần (hoặc nhắc
    lại theo ``repeat_minutes``). Lượt kết thúc / tắt giám sát -> ``reset()`` để lượt sau báo lại."""

    def __init__(self, activity: str = TV) -> None:
        self.activity = activity
        self._fired_at: float | None = None  # số giây liên tục lúc báo gần nhất

    def reset(self) -> None:
        self._fired_at = None

    def check(self, settings: MonitorSettings, continuous_seconds: float, people: int = 1,
              by_agent: bool = False, device_label: str = "") -> dict[str, Any] | None:
        minutes = settings.minutes_for(self.activity)
        if settings.shared_limit:  # đang dùng quỹ chung: SharedBudgetAlerter báo thay
            return None
        if not settings.active or minutes <= 0 or continuous_seconds < minutes * 60:
            return None
        last = self._fired_at
        if last is not None and (settings.repeat_minutes <= 0
                                 or continuous_seconds < last + settings.repeat_minutes * 60):
            return None
        self._fired_at = continuous_seconds
        if self.activity == COMPUTER and by_agent:
            label = device_label.strip() or "Máy tính"
            message = (f"{label} đang bật liên tục {fmt_duration(continuous_seconds)} "
                       f"(giới hạn {fmt_limit(minutes)}) - bạn có thể tắt máy tính từ xa")
        else:
            who = f"{people} người" if people > 1 else "Có người"
            doing = "đang xem TV" if self.activity == TV else "đang ngồi chơi máy tính"
            message = f"{who} {doing} liên tục {fmt_duration(continuous_seconds)} (giới hạn {fmt_limit(minutes)})"
            if self.activity == COMPUTER:
                message += " - bạn có thể tắt máy tính từ xa"
        return make_alert(minutes, continuous_seconds, people, message, self.activity)


class SharedBudgetAlerter:
    """Báo khi quỹ giờ chơi chung (TV + máy tính) trong ngày đã hết mà vẫn đang xem / chơi. Mỗi lượt báo 1 lần
    (hoặc nhắc lại theo ``repeat_minutes``); nghỉ rồi chơi lại khi quỹ đã hết -> lượt mới, báo lại."""

    def __init__(self) -> None:
        self._fired_at: float | None = None  # số giây quỹ đã dùng lúc báo gần nhất

    def reset(self) -> None:
        self._fired_at = None

    def check(self, settings: MonitorSettings, used_seconds: float, using: list[str], people: int = 1,
              used_by: dict[str, float] | None = None, computer_by_agent: bool = False) -> dict[str, Any] | None:
        """``using``: hoạt động đang diễn ra (TV / COMPUTER); ``used_by``: hôm nay mỗi hoạt động đã bao nhiêu giây."""
        minutes = settings.shared_minutes
        if not settings.active or not settings.shared_limit or minutes <= 0 or used_seconds < minutes * 60:
            self._fired_at = None  # còn quỹ (ngày mới / phụ huynh tăng quỹ) -> lần hết sau sẽ báo lại
            return None
        if not using:
            return None
        last = self._fired_at
        if last is not None and (settings.repeat_minutes <= 0 or used_seconds < last + settings.repeat_minutes * 60):
            return None
        self._fired_at = used_seconds
        detail = ", ".join(f"{DEVICE_NAMES[a]} {fmt_duration(s)}" for a, s in (used_by or {}).items() if s > 0)
        if computer_by_agent and using == [COMPUTER]:
            tail = "máy tính vẫn đang bật"
        else:
            pc_phrase = "bật máy tính" if computer_by_agent else "ngồi chơi máy tính"
            doing = " và ".join("xem TV" if a == TV else pc_phrase for a in using)
            tail = f"vẫn đang {doing}"
        message = (f"Đã hết quỹ giờ chơi {fmt_limit(minutes)} hôm nay của TV + máy tính"
                   f"{f' ({detail})' if detail else ''} - {tail}")
        alert = make_alert(minutes, used_seconds, people, message, COMPUTER if COMPUTER in using else TV)
        return {**alert, "type": "SCREEN_TIME_BUDGET", "kind": SHARED_KIND, "devices": list(using)}


class ActivityCounter:
    """Đếm thời gian 1 hoạt động (xem TV / máy tính) khi đang giám sát + quyết định báo cáo (logic thuần,
    có test). Bật giám sát -> bắt đầu đếm từ 0 (đang xem / đang bật từ trước cũng chỉ tính từ lúc bật).
    Tắt -> dừng, xoá lượt."""

    def __init__(self, activity: str = TV, grace_seconds: float = 15.0, min_session_seconds: float = 30.0):
        self.activity = activity
        self.grace_seconds, self.min_session_seconds = grace_seconds, min_session_seconds
        self.tracker = StudyTracker(grace_seconds, min_session_seconds)
        self.alerter = WatchAlerter(activity)
        self._active = False
        self._session: float | None = None

    def _reset(self) -> None:
        self.tracker = StudyTracker(self.grace_seconds, self.min_session_seconds)
        self.alerter.reset()
        self._session = None

    def restore(self, settings: MonitorSettings, continuous_seconds: float, fired_at: float | None,
                now: float) -> None:
        """Khôi phục lượt đang đếm khi bàn giao giữa API (chạy nền) và tiến trình Camera giám sát."""
        self._active = settings.active
        if not settings.active or continuous_seconds <= 0:
            self._reset()
            return
        self.tracker = StudyTracker(self.grace_seconds, self.min_session_seconds)
        self.tracker.session_start = now - continuous_seconds
        self.tracker.last_seen = now
        self.tracker.counted_until = now
        self.tracker.session_seconds = continuous_seconds
        self._session = self.tracker.session_start
        self.alerter._fired_at = fired_at

    @property
    def continuous(self) -> float:
        """Đã liên tục bao lâu (giây) trong lượt hiện tại; 0 khi chưa đủ ``min_session_seconds``."""
        t = self.tracker
        if not t.counting or t.session_start is None or t.last_seen is None:
            return 0.0
        return t.last_seen - t.session_start

    def update(self, settings: MonitorSettings, doing: bool, people: int, now: float,
               by_agent: bool = False, device_label: str = ""
               ) -> tuple[float, dict[str, Any] | None]:
        """Một nhịp / khung hình -> (số giây được cộng thêm, báo cáo hoặc None)."""
        if settings.active != self._active:
            self._active = settings.active
            self._reset()
        if not settings.active:
            return 0.0, None
        # Giới hạn ngắn hơn min_session_seconds (VD 15 giây < 30 giây) -> bắt đầu đếm sớm hơn để báo đúng lúc.
        limit = settings.minutes_for(self.activity) * 60 or self.min_session_seconds
        self.tracker.min_session_seconds = min(self.min_session_seconds, limit)
        # grace_seconds <= 0 (chế độ máy tính qua agent): khi còn đang bật vẫn nối các nhịp 1-15 giây liên tiếp
        # (tránh coi khoảng nghỉ 1 giây giữa 2 lần tick là ngắt lượt), còn khi tắt (doing=False) thì dừng ngay.
        if self.grace_seconds <= 0:
            if not doing:
                self.tracker._close()
                added = 0.0
            else:
                self.tracker.grace_seconds = 15.0
                added = self.tracker.update(True, now)
        else:
            self.tracker.grace_seconds = self.grace_seconds
            added = self.tracker.update(doing, now)
        if self.tracker.session_start != self._session:  # lượt mới / lượt cũ kết thúc
            self._session = self.tracker.session_start
            self.alerter.reset()
        alert = (self.alerter.check(settings, self.continuous, people, by_agent=by_agent, device_label=device_label)
                 if self.tracker.counting else None)
        return added, alert


class SharedBudgetCounter:
    """Quỹ giờ chơi chung của TV + máy tính (logic thuần, có test). Thời gian trừ vào quỹ = thời gian có người xem
    TV HOẶC máy tính đang bật / có người ngồi: cùng lúc cả hai chỉ trừ 1 lần, đổi từ TV sang máy tính vẫn là cùng
    một lượt. Số giây đã dùng trong ngày nằm ở watch_log.json -> tắt / bật lại giám sát hay camera không làm đầy
    lại quỹ. ``instant_activities`` (vd ``(COMPUTER,)`` khi dùng agent) đếm ngay từ giây đầu và dừng ngay khi tắt."""

    def __init__(self, grace_seconds: float = 15.0, min_session_seconds: float = 30.0,
                 instant_activities: tuple[str, ...] = ()):
        self.grace_seconds, self.min_session_seconds = grace_seconds, min_session_seconds
        self.instant_activities = tuple(instant_activities)
        self.tracker = StudyTracker(grace_seconds, min_session_seconds)
        self.alerter = SharedBudgetAlerter()
        self._session: float | None = None
        self._last_instant = False

    def restore(self, settings: MonitorSettings, active_session: bool, fired_at: float | None, now: float) -> None:
        """Khôi phục trạng thái báo quỹ chung khi bàn giao giữa API (chạy nền) và tiến trình Camera giám sát."""
        if not settings.active or not active_session:
            self.alerter._fired_at = fired_at if settings.active else None
            return
        self.tracker = StudyTracker(self.grace_seconds, 0.0)
        self.tracker.session_start = now
        self.tracker.last_seen = now
        self.tracker.counted_until = now
        self._session = now
        self._last_instant = True
        self.alerter._fired_at = fired_at

    def update(self, settings: MonitorSettings, doing: dict[str, bool], now: float) -> float:
        """Một nhịp / khung hình -> số giây cần trừ vào quỹ (tính cả khi chưa gộp, để bật gộp giữa ngày vẫn đúng)."""
        if not settings.active:
            self.tracker = StudyTracker(self.grace_seconds, self.min_session_seconds)
            self.alerter.reset()
            self._session = None
            self._last_instant = False
            return 0.0
        instant_now = any(doing.get(a) for a in self.instant_activities)
        active_now = any(doing.values())
        if instant_now:
            self.tracker.min_session_seconds = 0.0
            self.tracker.grace_seconds = self.grace_seconds
        elif active_now:
            self.tracker.min_session_seconds = min(
                self.min_session_seconds,
                settings.shared_minutes * 60 or self.min_session_seconds,
            )
            self.tracker.grace_seconds = self.grace_seconds
        elif self._last_instant:
            # Hoạt động tức thời (máy tính qua agent) vừa tắt và không còn hoạt động nào khác -> dừng ngay.
            self.tracker._close()
            self._last_instant = False
            if self.tracker.session_start != self._session:
                self._session = self.tracker.session_start
                self.alerter.reset()
            return 0.0
        else:
            self.tracker.grace_seconds = self.grace_seconds
        added = self.tracker.update(active_now, now)
        if active_now:
            self._last_instant = instant_now
        elif not self.tracker.studying:
            self._last_instant = False
        if self.tracker.session_start != self._session:
            self._session = self.tracker.session_start
            self.alerter.reset()
        return added

    def check(self, settings: MonitorSettings, used_seconds: float, doing: dict[str, bool], people: int,
              used_by: dict[str, float], computer_by_agent: bool = False) -> dict[str, Any] | None:
        if not self.tracker.counting:
            return None
        return self.alerter.check(settings, used_seconds, [a for a in ACTIVITIES if doing.get(a)], people, used_by,
                                  computer_by_agent=computer_by_agent)


def alert_title(alert: dict[str, Any]) -> str:
    if alert.get("kind") == SHARED_KIND:
        return "Con đã hết quỹ giờ chơi"
    return "Con chơi máy tính quá giờ" if alert.get("device") == COMPUTER else "Con xem TV quá giờ"


def make_alert(threshold_minutes: float, watched_seconds: float, people: int, message: str,
               activity: str = TV) -> dict[str, Any]:
    """Báo cáo: ``device`` + ``actions`` để cửa sổ trung tâm / app hiện nút tắt thiết bị đó."""
    return {"time": time.time(), "type": "TV_WATCH_TIME" if activity == TV else "COMPUTER_USE_TIME",
            "kind": "MONITOR_CONTINUOUS", "device": activity, "actions": ["POWER_OFF"], "people": people,
            "threshold_minutes": threshold_minutes, "watched_seconds": round(watched_seconds, 1),
            "message": message}


def append_alert(path: Path, alert: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(alert, ensure_ascii=False) + "\n")


def read_alerts_since(path: Path, offset: int) -> tuple[list[dict[str, Any]], int]:
    """Các báo cáo mới từ vị trí ``offset`` (byte) -> (báo cáo, offset mới). File bị xoá -> đọc lại từ đầu."""
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return [], 0
    if size < offset:
        offset = 0
    alerts = []
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    end = data.rfind(b"\n") + 1  # chỉ đọc các dòng đã ghi xong
    for line in data[:end].splitlines():
        try:
            alerts.append(json.loads(line.decode("utf-8")))
        except ValueError:
            continue
    return alerts, offset + end


def write_live(path: Path, status: dict[str, Any]) -> None:
    _write_json(path, {**status, "updated_at": time.time()})


def clear_live(path: Path) -> None:
    """Camera tắt -> cửa sổ trung tâm không hiện trạng thái cũ."""
    _write_json(path, {"updated_at": 0})


def read_live(path: Path, max_age_seconds: float = 10.0) -> dict[str, Any]:
    """Trạng thái camera giám sát; {} nếu camera đã tắt (file cũ)."""
    data = _read_json(path)
    if time.time() - float(data.get("updated_at", 0)) > max_age_seconds:
        return {}
    return data


def is_camera_live_fresh(path: Path, max_age_seconds: float = 8.0) -> bool:
    """True nếu tiến trình Camera giám sát (``run_tv``) đang cập nhật ``live.json``."""
    data = read_live(path, max_age_seconds=max_age_seconds)
    return bool(data) and data.get("camera_running", True) is True


def save_session_state(path: Path, monitor_since: float, computer_continuous: float,
                       computer_fired_at: float | None, shared_fired_at: float | None,
                       now: float | None = None) -> None:
    """Lưu trạng thái lượt đếm máy tính để bàn giao liền mạch khi bật / tắt Camera giám sát."""
    _write_json(path, {
        "monitor_since": float(monitor_since),
        "saved_at": time.time() if now is None else float(now),
        "computer_continuous": round(max(0.0, float(computer_continuous)), 2),
        "computer_fired_at": None if computer_fired_at is None else round(float(computer_fired_at), 2),
        "shared_fired_at": None if shared_fired_at is None else round(float(shared_fired_at), 2),
    })


def load_session_state(path: Path, monitor_since: float, max_age_seconds: float = 60.0,
                       now: float | None = None) -> dict[str, Any] | None:
    """Đọc trạng thái bàn giao nếu khớp cùng phiên giám sát (``monitor_since``) và chưa quá hạn."""
    if monitor_since <= 0:
        return None
    data = _read_json(path)
    if not data:
        return None
    if abs(float(data.get("monitor_since", 0.0)) - float(monitor_since)) > 1e-3:
        return None
    cur = time.time() if now is None else float(now)
    age = cur - float(data.get("saved_at", 0.0))
    if age < -5.0 or age > max_age_seconds:
        return None
    return data


def clear_session_state(path: Path) -> None:
    _write_json(path, {"monitor_since": 0.0, "saved_at": 0.0})
