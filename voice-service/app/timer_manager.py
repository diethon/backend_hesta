"""
HESTA Voice Service — Voice Timer & Delayed Action Manager (Mục 7).
Quản lý các lệnh hẹn giờ / đếm ngược bằng giọng nói:
  - "Tắt đèn phòng ngủ sau 15 phút"
  - "Bật máy bơm trong 10 phút rồi tắt"
  - "Xem các hẹn giờ đang chạy"
  - "Hủy hẹn giờ tắt đèn phòng ngủ" / "Hủy tất cả hẹn giờ"
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from app.text_normalize import strip_vietnamese_tones

logger = logging.getLogger(__name__)

MAX_TIMER_SECONDS = 24 * 3600  # Tối đa 24 giờ
MAX_TIMERS_PER_HOME = 20       # Chống spam tốn luồng trên Orange Pi


def format_duration_vi(seconds: int) -> str:
    """Định dạng số giây sang chuỗi tiếng Việt tự nhiên (VD: '15 phút', '1 giờ 30 phút', '45 giây')."""
    secs = max(1, int(round(seconds)))
    hours, rem = divmod(secs, 3600)
    minutes, sec = divmod(rem, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} giờ")
    if minutes:
        parts.append(f"{minutes} phút")
    if sec and not hours:
        parts.append(f"{sec} giây")
    return " ".join(parts) if parts else f"{secs} giây"


@dataclass
class VoiceTimerEntry:
    """Thông tin 1 hẹn giờ giọng nói đang chạy."""
    timer_id: str
    home_id: str
    user_id: str
    command_text: str
    description: str
    delay_seconds: int
    created_at: float
    execute_at: float
    _timer: threading.Timer | None = field(default=None, repr=False)

    @property
    def remaining_seconds(self) -> int:
        return max(0, int(round(self.execute_at - time.time())))


class VoiceTimerManager:
    """Quản lý hẹn giờ chạy lệnh nền, thread-safe và cô lập theo home_id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timers: dict[str, VoiceTimerEntry] = {}

    def schedule(
        self,
        home_id: str,
        user_id: str,
        delay_seconds: int,
        command_text: str,
        description: str,
        callback: Callable[[], None],
    ) -> VoiceTimerEntry:
        """Lên lịch chạy `callback` sau `delay_seconds` giây."""
        if delay_seconds < 1 or delay_seconds > MAX_TIMER_SECONDS:
            raise ValueError(f"Thời gian hẹn giờ phải từ 1 giây đến 24 giờ (nhận {delay_seconds}s).")

        now = time.time()
        timer_id = uuid.uuid4().hex[:10]

        with self._lock:
            home_active = [t for t in self._timers.values() if t.home_id == home_id]
            if len(home_active) >= MAX_TIMERS_PER_HOME:
                raise RuntimeError(f"Nhà đã đạt giới hạn tối đa {MAX_TIMERS_PER_HOME} hẹn giờ đang chạy.")

            def _runner() -> None:
                with self._lock:
                    self._timers.pop(timer_id, None)
                try:
                    logger.info("Executing scheduled voice timer %s: '%s' (home=%s)", timer_id, command_text, home_id)
                    callback()
                except Exception as exc:
                    logger.error("Scheduled voice timer %s failed: %s", timer_id, exc)

            t = threading.Timer(float(delay_seconds), _runner)
            t.daemon = True
            entry = VoiceTimerEntry(
                timer_id=timer_id,
                home_id=home_id,
                user_id=user_id,
                command_text=command_text,
                description=description,
                delay_seconds=delay_seconds,
                created_at=now,
                execute_at=now + delay_seconds,
                _timer=t,
            )
            self._timers[timer_id] = entry
            t.start()

        logger.info(
            "Voice timer scheduled [%s]: '%s' in %ds (home=%s)",
            timer_id, description, delay_seconds, home_id,
        )
        return entry

    def list_timers(self, home_id: str = "") -> list[VoiceTimerEntry]:
        """Trả về danh sách hẹn giờ đang chạy (lọc theo home_id nếu có), sắp xếp theo thời gian còn lại."""
        with self._lock:
            items = [
                t for t in self._timers.values()
                if not home_id or not t.home_id or t.home_id == home_id
            ]
        items.sort(key=lambda t: t.execute_at)
        return items

    def cancel(self, home_id: str = "", keyword: str = "") -> list[VoiceTimerEntry]:
        """Hủy hẹn giờ khớp từ khóa (hoặc hủy tất cả của nhà nếu keyword rỗng / 'tất cả')."""
        kw_norm = strip_vietnamese_tones((keyword or "").strip().lower())
        cancel_all = (not kw_norm) or kw_norm in {"tat ca", "het", "toan bo", "moi"}
        cancelled: list[VoiceTimerEntry] = []

        with self._lock:
            to_remove: list[str] = []
            for tid, entry in self._timers.items():
                if home_id and entry.home_id and entry.home_id != home_id:
                    continue
                if cancel_all:
                    to_remove.append(tid)
                else:
                    desc_norm = strip_vietnamese_tones(f"{entry.description} {entry.command_text}".lower())
                    if kw_norm in desc_norm or all(tok in desc_norm for tok in kw_norm.split() if len(tok) >= 2):
                        to_remove.append(tid)

            for tid in to_remove:
                entry = self._timers.pop(tid, None)
                if entry is not None:
                    if entry._timer is not None:
                        entry._timer.cancel()
                    cancelled.append(entry)

        if cancelled:
            logger.info("Cancelled %d voice timer(s) (home=%s, keyword='%s')", len(cancelled), home_id, keyword)
        return cancelled

    def stop_all(self) -> None:
        """Hủy toàn bộ hẹn giờ khi tắt voice-service."""
        with self._lock:
            for entry in self._timers.values():
                if entry._timer is not None:
                    entry._timer.cancel()
            self._timers.clear()
