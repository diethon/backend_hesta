"""Phân quyền theo giọng nói: mỗi giọng chủ nhà đã đăng ký được dùng những thiết bị nào.

Cùng mô hình với phân quyền tài khoản ở backend (AccessLevel NONE / VIEW / CONTROL):
- scope ALL: điều khiển được mọi thiết bị (mặc định, giọng chưa phân quyền cũng vậy).
- scope CUSTOM: mức của thiết bị = mức riêng của thiết bị nếu có, không thì mức của phòng, không thì NONE.
  NONE: không xem, không điều khiển. VIEW: chỉ hỏi trạng thái. CONTROL: điều khiển được.

Lưu ở data/voice_access.json trên Pi (cạnh voiceprints.json), không đụng database.
Web ghi qua /api/voice/speaker/access; server đọc lại khi file đổi (so mtime).

Giọng đang ra lệnh được đặt vào `current_speaker` (ContextVar) trong lúc pipeline xử lý một câu,
nên mọi chỗ kiểm tra quyền chỉ cần gọi `level_for_current(...)`.
"""
from __future__ import annotations

import contextvars
import json
import os
import threading
from pathlib import Path
from typing import Any

LEVELS = ("NONE", "VIEW", "CONTROL")
SCOPES = ("ALL", "CUSTOM")
_ORDER = {lv: i for i, lv in enumerate(LEVELS)}

# Tên giọng đã xác thực của câu lệnh đang xử lý. None = lệnh không đến từ giọng đã xác thực
# (nút lệnh nhanh trên web, xác thực giọng tắt) → không áp phân quyền giọng.
current_speaker: contextvars.ContextVar[str | None] = contextvars.ContextVar("voice_speaker", default=None)

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "voice_access.json"


def at_least(level: str, need: str) -> bool:
    return _ORDER.get(level, 0) >= _ORDER[need]


def normalize(payload: dict[str, Any]) -> dict[str, Any]:
    """Kiểm tra và chuẩn hóa dữ liệu phân quyền từ web. Sai định dạng → ValueError."""
    scope = str(payload.get("scope") or "ALL").upper()
    if scope not in SCOPES:
        raise ValueError(f"scope không hợp lệ: {scope}")
    rooms: dict[str, str] = {}
    for r in payload.get("rooms") or []:
        rid, lv = str(r.get("roomId") or "").strip(), str(r.get("level") or "").upper()
        if not rid or lv not in LEVELS:
            raise ValueError("Quyền phòng không hợp lệ")
        rooms[rid] = lv
    devices: dict[str, str] = {}
    for d in payload.get("devices") or []:
        did, lv = str(d.get("deviceId") or "").strip(), str(d.get("level") or "").upper()
        if not did or lv not in LEVELS:
            raise ValueError("Quyền thiết bị không hợp lệ")
        devices[did] = lv
    return {"scope": scope, "rooms": rooms, "devices": devices}


def level_of(entry: dict[str, Any] | None, device_id: str, room_id: str = "") -> str:
    """Mức quyền của một giọng với một thiết bị (giống AccessEditor ở web)."""
    if not entry or entry.get("scope", "ALL") == "ALL":
        return "CONTROL"
    dev = (entry.get("devices") or {}).get(str(device_id))
    if dev:
        return dev
    if room_id:
        room = (entry.get("rooms") or {}).get(str(room_id))
        if room:
            return room
    return "NONE"


class VoiceAccessStore:
    def __init__(self, path: Path | str = DEFAULT_PATH):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {}
        self._mtime: float | None = None

    def _reload(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            self._data, self._mtime = {}, None
            return
        if mtime == self._mtime:
            return
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            self._data = {}
        self._mtime = mtime

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        self._mtime = self.path.stat().st_mtime

    def get(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            self._reload()
            entry = self._data.get(name)
            return json.loads(json.dumps(entry)) if entry else None

    def set(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        entry = normalize(payload)
        with self._lock:
            self._reload()
            if entry["scope"] == "ALL":
                self._data.pop(name, None)       # ALL = mặc định, khỏi lưu
            else:
                self._data[name] = entry
            self._write()
        return entry

    def remove(self, name: str) -> None:
        with self._lock:
            self._reload()
            if self._data.pop(name, None) is not None:
                self._write()

    def level(self, name: str | None, device_id: str, room_id: str = "") -> str:
        if not name:
            return "CONTROL"
        with self._lock:
            self._reload()
            return level_of(self._data.get(name), device_id, room_id)


_default_store: VoiceAccessStore | None = None


def default_store() -> VoiceAccessStore:
    global _default_store
    if _default_store is None:
        _default_store = VoiceAccessStore()
    return _default_store


def level_for_current(device_id: str, room_id: str = "", store: VoiceAccessStore | None = None) -> str:
    """Mức quyền của giọng đang ra lệnh với thiết bị (không có giọng → CONTROL)."""
    return (store or default_store()).level(current_speaker.get(), device_id, room_id)
