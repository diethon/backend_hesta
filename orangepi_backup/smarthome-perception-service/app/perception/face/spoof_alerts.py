"""Cảnh báo GIẢ MẠO khuôn mặt (ảnh in / màn hình trước camera có chống giả mạo RealSense D455).

Chỉ báo khi lý do là KHÔNG ĐO ĐƯỢC ĐỘ SÂU (``NOTIFY_REASONS``): lúc này thường là màn hình điện thoại đưa trước
camera. Các lý do khác (quá xa, quá gần, mặt phẳng...) chỉ hiện trên camera, không thông báo.

Mỗi lần (tối đa 1 lần / ``cooldown_seconds`` cho mỗi camera):
- ghi 1 dòng vào data/face/spoof_alerts.jsonl -> API ``/notifications`` trả cho app -> app hiện lên thanh
  thông báo của điện thoại / tablet;
- hiện thông báo Windows trên máy đang chạy camera.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

from ...config import PROJECT_ROOT

log = logging.getLogger("perception.face.spoof")

ALERTS_FILE = "data/face/spoof_alerts.jsonl"
SPOOF_TITLE = "Phát hiện giả mạo khuôn mặt"
# Lý do chống giả mạo (anti_spoof.LivenessResult.reason) được gửi lên thanh thông báo
NOTIFY_REASONS = frozenset({"NO_DEPTH"})

# camera -> tên hiển thị trong thông báo
CAMERA_NAMES = {
    "front_door": "Camera cửa chính",
    "kid_room": "Camera phòng con",
    "enroll": "Camera đăng ký khuôn mặt",
}


def camera_display_name(camera: str | None) -> str:
    return CAMERA_NAMES.get(camera or "", "Camera nhận diện khuôn mặt")


def spoof_alert(camera: str | None, now: float | None = None) -> dict[str, Any]:
    t = time.time() if now is None else now
    name = camera_display_name(camera)
    return {"time": t, "type": "FACE_SPOOF", "camera": camera or "face",
            "title": SPOOF_TITLE,
            "message": f"{name} phát hiện khuôn mặt giả mạo (nghi dùng màn hình điện thoại) lúc "
                       f"{time.strftime('%H:%M:%S', time.localtime(t))}"}


def append_alert(path: Path, alert: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(alert, ensure_ascii=False) + "\n")


class SpoofNotifier:
    """Gọi mỗi khi run_recognition báo giả mạo; tự giãn cách theo camera để không spam thanh thông báo."""

    def __init__(self, camera: str | None, cooldown_seconds: float = 30.0, root: Path = PROJECT_ROOT,
                 toast: bool = True, clock: Callable[[], float] = time.monotonic):
        self.camera = camera
        self.cooldown = max(0.0, float(cooldown_seconds))
        self.path = Path(root) / ALERTS_FILE
        self.toast = toast
        self._clock = clock
        self._last = -1e18

    def __call__(self, key: str = "", liveness: Any = None) -> bool:
        if getattr(liveness, "reason", None) not in NOTIFY_REASONS:
            return False
        now = self._clock()
        if now - self._last < self.cooldown:
            return False
        self._last = now
        alert = spoof_alert(self.camera)
        try:
            append_alert(self.path, alert)
        except OSError as exc:
            log.warning("Không ghi được cảnh báo giả mạo: %s", exc)
        if self.toast:
            from ...notify import windows_toast

            windows_toast(alert["title"], alert["message"])
        log.warning("%s: %s", alert["title"], alert["message"])
        return True
