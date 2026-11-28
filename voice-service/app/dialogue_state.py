"""
HESTA Voice Service — Dialogue State (Mục 2.2)
Quản lý context multi-turn (đa lượt hội thoại).

Cơ chế:
- Lưu tạm last_device_id, last_room, last_device_type, expires_at trong dict Python
- TTL mặc định 45 giây
- Tham chiếu khi câu nói thiếu chủ ngữ (VD: "tắt đi" sau khi vừa "bật đèn phòng khách")
- Hết hạn → xóa context, không suy luận sai
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class DialogueEntry:
    """Bản ghi của một hành động thành công trong ngữ cảnh gần nhất."""
    room: str | None = None
    device_type: str | None = None
    device_ids: list[str] = field(default_factory=list)
    action: str | None = None
    device_name_hint: str = ""
    home_id: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class PendingClarification:
    """Trạng thái chờ người dùng trả lời làm rõ (VD: chọn phòng khi có nhiều thiết bị cùng loại)."""
    action: str
    device_type: str
    parameters: dict[str, Any] = field(default_factory=dict)
    device_name_hint: str = ""
    candidate_rooms: list[str] = field(default_factory=list)
    raw_text: str = ""
    home_id: str = ""
    expires_at: float = 0.0

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at


@dataclass
class DialogueContext:
    """Context của 1 lượt hội thoại (hỗ trợ cả truy cập đơn lẻ và danh sách đa tương tác)."""
    last_room: str | None = None
    last_device_type: str | None = None
    last_device_ids: list[str] = field(default_factory=list)
    last_action: str | None = None
    last_home_id: str = ""
    last_device_name_hint: str = ""
    expires_at: float = 0.0  # timestamp UNIX
    entries: list[DialogueEntry] = field(default_factory=list)

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at

    @property
    def is_valid(self) -> bool:
        return not self.is_expired and (
            self.last_room is not None or self.last_device_type is not None or bool(self.entries)
        )


class DialogueState:
    """
    Quản lý context multi-turn hội thoại.

    Sử dụng:
        state = DialogueState(ttl_seconds=45)

        # Sau khi xử lý "bật đèn phòng khách"
        state.update(room="phòng khách", device_type="light",
                     device_ids=["dev-001", "dev-002"], action="TURN_ON")

        # Khi xử lý "tắt đi" (thiếu room + device_type)
        ctx = state.get_context()
        if ctx.is_valid:
            # Dùng ctx.last_room, ctx.last_device_type, ctx.last_device_ids
    """

    def __init__(self, ttl_seconds: int = 45):
        self.ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        # Cô lập ngữ cảnh theo từng phiên (home_id:user_id), mặc định "" cho single-session / unit test
        self._sessions: dict[str, DialogueContext] = {"": DialogueContext()}
        self._pending_clarifications: dict[str, PendingClarification] = {}

    @property
    def _context(self) -> DialogueContext:
        return self._sessions.get("", DialogueContext())

    @_context.setter
    def _context(self, value: DialogueContext) -> None:
        self._sessions[""] = value

    @staticmethod
    def _resolve_key(session_key: str = "", home_id: str = "") -> str:
        # Chỉ phân vùng theo session_key tường minh (pipeline luôn truyền f"{home_id}:{user_id}");
        # khi caller không truyền session_key (single-session / legacy), giữ chung bucket "" để tương thích ngược.
        return session_key or ""

    def update(
        self,
        room: str | None = None,
        device_type: str | None = None,
        device_ids: list[str] | None = None,
        action: str | None = None,
        home_id: str = "",
        device_name_hint: str = "",
        session_key: str = "",
    ) -> None:
        """Cập nhật context sau khi xử lý thành công 1 lệnh (cô lập theo phiên home/user)."""
        now = time.time()
        key = self._resolve_key(session_key, home_id)
        with self._lock:
            # Dọn các phiên đã hết hạn để tránh phình RAM
            expired_keys = [k for k, c in self._sessions.items() if k != "" and k != key and c.is_expired]
            for ek in expired_keys:
                self._sessions.pop(ek, None)

            prev = self._sessions.get(key, DialogueContext())
            valid_entries = [
                e for e in prev.entries
                if (now - e.timestamp) <= self.ttl_seconds
            ]
            new_entry = DialogueEntry(
                room=room,
                device_type=device_type,
                device_ids=device_ids or [],
                action=action,
                device_name_hint=device_name_hint,
                home_id=home_id,
                timestamp=now,
            )
            valid_entries.append(new_entry)

            self._sessions[key] = DialogueContext(
                last_room=room,
                last_device_type=device_type,
                last_device_ids=device_ids or [],
                last_action=action,
                last_home_id=home_id,
                last_device_name_hint=device_name_hint,
                expires_at=now + self.ttl_seconds,
                entries=valid_entries,
            )
        logger.info(
            "Dialogue context updated [%s]: room=%s, type=%s, hint=%s, devices=%s (TTL=%ds, total_entries=%d)",
            key or "default", room, device_type, device_name_hint, device_ids, self.ttl_seconds, len(valid_entries),
        )

    def get_context(self, session_key: str = "", home_id: str = "") -> DialogueContext:
        """Lấy context hiện tại theo phiên. Kiểm tra is_valid trước khi dùng."""
        key = self._resolve_key(session_key, home_id)
        with self._lock:
            ctx = self._sessions.get(key)
            if ctx is None or ctx.is_expired:
                logger.debug("Dialogue context [%s] đã hết hạn hoặc chưa có.", key or "default")
                return DialogueContext()
            return ctx

    def clear(self, session_key: str = "", home_id: str = "") -> None:
        """Xóa context thủ công và trạng thái chờ làm rõ của phiên hiện tại."""
        key = self._resolve_key(session_key, home_id)
        with self._lock:
            self._sessions[key] = DialogueContext()
            self._pending_clarifications.pop(key, None)
        logger.debug("Dialogue context cleared [%s].", key or "default")

    def set_pending_clarification(
        self,
        action: str,
        device_type: str,
        candidate_rooms: list[str],
        parameters: dict[str, Any] | None = None,
        device_name_hint: str = "",
        raw_text: str = "",
        home_id: str = "",
        session_key: str = "",
        ttl_seconds: int = 30,
    ) -> None:
        """Lưu trạng thái chờ người dùng trả lời làm rõ phòng/phạm vi cho lượt kế tiếp."""
        key = self._resolve_key(session_key, home_id)
        now = time.time()
        with self._lock:
            expired = [k for k, p in self._pending_clarifications.items() if p.is_expired]
            for ek in expired:
                self._pending_clarifications.pop(ek, None)
            self._pending_clarifications[key] = PendingClarification(
                action=action,
                device_type=device_type,
                parameters=dict(parameters or {}),
                device_name_hint=device_name_hint,
                candidate_rooms=list(candidate_rooms),
                raw_text=raw_text,
                home_id=home_id,
                expires_at=now + ttl_seconds,
            )
        logger.info(
            "Pending clarification saved [%s]: action=%s type=%s rooms=%s (TTL=%ds)",
            key or "default", action, device_type, candidate_rooms, ttl_seconds,
        )

    def get_pending_clarification(self, session_key: str = "", home_id: str = "") -> PendingClarification | None:
        """Lấy trạng thái chờ làm rõ hiện tại nếu chưa hết hạn."""
        key = self._resolve_key(session_key, home_id)
        with self._lock:
            pending = self._pending_clarifications.get(key)
            if pending is None:
                return None
            if pending.is_expired:
                self._pending_clarifications.pop(key, None)
                return None
            return pending

    def clear_pending_clarification(self, session_key: str = "", home_id: str = "") -> None:
        """Xóa trạng thái chờ làm rõ của phiên hiện tại."""
        key = self._resolve_key(session_key, home_id)
        with self._lock:
            self._pending_clarifications.pop(key, None)

    def fill_missing(
        self,
        room: str | None,
        device_type: str | None,
        home_id: str = "",
        action: str | None = None,
        device_name_hint: str = "",
        session_key: str = "",
    ) -> tuple[str | None, str | None, str]:
        """Bổ sung thông tin thiếu từ context trước đó (cô lập theo phiên home/user)."""
        ctx = self.get_context(session_key=session_key, home_id=home_id)
        filled_room = room
        filled_device_type = device_type
        filled_home_id = home_id

        if not ctx.is_valid:
            return filled_room, filled_device_type, filled_home_id

        now = time.time()
        valid_entries = [
            e for e in ctx.entries
            if (now - e.timestamp) <= self.ttl_seconds
        ]

        # -------------------------------------------------------------
        # Tình huống 1: Câu mới ĐÃ CÓ device_type nhưng THIẾU room
        # Ví dụ: "tắt đèn đi", "bật quạt lên", "đóng rèm lại"
        # -------------------------------------------------------------
        if filled_device_type is not None and filled_room is None:
            if filled_device_type not in {"gate", "water_pump", "all", "scene"}:
                # 1.1. Ưu tiên tìm entry khớp cùng device_type mà có room
                match_entry = next(
                    (e for e in reversed(valid_entries) if e.device_type == filled_device_type and e.room is not None),
                    None,
                )
                if match_entry:
                    filled_room = match_entry.room
                    logger.info("Dùng room từ context khớp device_type '%s': '%s'", filled_device_type, filled_room)
                elif ctx.last_room is not None:
                    # 1.2. Fallback sang last_room gần nhất (nếu có)
                    filled_room = ctx.last_room
                    logger.info("Dùng room từ context gần nhất: '%s'", filled_room)

        # -------------------------------------------------------------
        # Tình huống 2: Câu mới THIẾU CẢ device_type và room
        # Ví dụ: "tắt đi", "bật đi", "mở ra", "đóng lại", "dừng lại"
        # -------------------------------------------------------------
        elif filled_device_type is None and filled_room is None:
            target_entry = None
            if valid_entries:
                if action in {"OPEN", "CLOSE"}:
                    target_entry = next(
                        (e for e in reversed(valid_entries) if e.device_type in {"curtain", "gate", "door_lock"}),
                        None,
                    )
                elif action in {"TURN_ON", "TURN_OFF"}:
                    target_entry = next(
                        (e for e in reversed(valid_entries) if e.device_type in {"light", "led_rgb", "fan", "air_conditioner", "water_pump", "water_heater", "tv", "socket", "scene"}),
                        None,
                    )
                elif action == "STOP":
                    target_entry = next(
                        (e for e in reversed(valid_entries) if e.device_type in {"curtain", "gate", "scene"}),
                        None,
                    )

                if target_entry is None:
                    target_entry = valid_entries[-1]

            if target_entry:
                filled_device_type = target_entry.device_type
                if target_entry.device_type not in {"gate", "water_pump", "all", "scene"}:
                    filled_room = target_entry.room
                logger.info(
                    "Dùng device_type '%s' và room '%s' từ context entry (action=%s)",
                    filled_device_type, filled_room, action,
                )
            else:
                # Fallback sang snapshot đơn
                if ctx.last_device_type is not None:
                    filled_device_type = ctx.last_device_type
                    logger.info("Dùng device_type từ context trước: '%s'", filled_device_type)
                if filled_device_type not in {"gate", "water_pump", "all"} and ctx.last_room is not None:
                    filled_room = ctx.last_room
                    logger.info("Dùng room từ context trước: '%s'", filled_room)

        # -------------------------------------------------------------
        # Tình huống 3: Câu mới ĐÃ CÓ room nhưng THIẾU device_type
        # Ví dụ: "ở phòng ngủ master tắt đi", "tắt phòng khách đi"
        # -------------------------------------------------------------
        elif filled_device_type is None and filled_room is not None:
            match_entry = next(
                (e for e in reversed(valid_entries) if e.room == filled_room and e.device_type is not None),
                None,
            )
            if match_entry:
                filled_device_type = match_entry.device_type
                logger.info("Dùng device_type '%s' từ entry khớp room '%s'", filled_device_type, filled_room)
            elif ctx.last_device_type is not None:
                filled_device_type = ctx.last_device_type
                logger.info("Dùng device_type từ context gần nhất: '%s'", filled_device_type)

        if not filled_home_id and ctx.last_home_id:
            filled_home_id = ctx.last_home_id

        return filled_room, filled_device_type, filled_home_id

    def get_hint_for(
        self,
        room: str | None,
        device_type: str | None,
        session_key: str = "",
        home_id: str = "",
    ) -> str:
        """Lấy device_name_hint gần nhất phù hợp với room và device_type trong cùng phiên."""
        ctx = self.get_context(session_key=session_key, home_id=home_id)
        if not ctx.is_valid:
            return ""

        now = time.time()
        valid_entries = [
            e for e in ctx.entries
            if (now - e.timestamp) <= self.ttl_seconds
        ]

        # 1. Khớp cả room và device_type
        for e in reversed(valid_entries):
            if e.device_type == device_type and (room is None or e.room == room) and e.device_name_hint:
                return e.device_name_hint

        # 2. Khớp device_type
        for e in reversed(valid_entries):
            if e.device_type == device_type and e.device_name_hint:
                return e.device_name_hint

        if ctx.last_device_type == device_type and ctx.last_device_name_hint:
            return ctx.last_device_name_hint

        return ""

    @property
    def has_context(self) -> bool:
        """Kiểm tra có context valid hay không."""
        return self._context.is_valid
