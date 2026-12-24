"""Chỉ tay chọn thiết bị: chỉ thẳng ngón trỏ vào ĐÈN trong phòng -> chọn đèn đó (không cần nhớ số ngón tay).

Cách cũ (tay trái giơ 1-5 ngón) vẫn giữ nguyên; đây là cách chọn thêm. Chọn xong thì tay phải điều khiển như cũ
(xòe tay = bật, nắm tay = tắt, ...).

1. Tìm đèn (``LampDetector``): D-FINE small học trên Objects365, lớp "Lamp" (có đèn bàn tay gập như đèn học). Model
   COCO đang dùng cho TV / sách không có lớp đèn. Đèn đứng yên nên chỉ tìm vài giây / lần ở luồng nền và NHỚ vị trí
   (``LampMemory``) khi bị tay / người che. Model không thấy đèn thì khoanh tay bằng phím L trên cửa sổ camera
   (``LampMarks``, lưu ở data/gesture/lamps.json).
2. Đèn nào là thiết bị nào (``assign_devices``): đèn đã khoanh tay -> thiết bị lúc khoanh; không thì theo
   ``gesture.pointing.device``, hoặc đèn DUY NHẤT của phòng đặt camera (``gesture.pointing.room``). Không chắc -> không
   chọn gì, HUD nhắc bấm L.
3. Hướng chỉ (``pointing_ray``): từ gốc ngón trỏ tới đầu ngón, tính trên ảnh. Tia lệch khỏi hộp đèn không quá
   ``max_angle_deg`` -> đang chỉ vào đèn (``aimed_lamp``).
4. Giữ ``dwell_seconds`` -> chọn (``PointingSelector``).

Giới hạn: tính trên ảnh 2D nên đèn phải nằm trong khung hình, và không đoán được khi chỉ thẳng về phía camera
(ngón tay ngắn lại trên ảnh) -> bỏ qua.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ...intent.devices import DeviceRegistry, GestureDevice
from ...tv.scene import TvBox, TvDetector, _intersection, _iou, decode_tv
from .hand_features import classify_static_hand_gesture

log = logging.getLogger("perception.gesture.pointing")

LAMP_MODEL = "models/lamp_detector_dfine_s_obj365.onnx"
LAMP_CLASS = 7  # chỉ số lớp "Lamp" trong đầu ra của D-FINE Objects365
LAMP_INPUT = 640
MARKS_FILE = "data/gesture/lamps.json"
HANDS = ("LEFT", "RIGHT")


@dataclass(frozen=True)
class PointingConfig:
    enabled: bool = False
    hand: str = "any"  # any | left | right
    device: str = ""  # id hoặc tên của đèn; trống = đèn duy nhất của ``room``
    room: str = ""  # phòng đặt camera (tên phòng trong app)
    detect_conf: float = 0.40
    detect_interval: float = 5.0  # giây giữa 2 lần tìm đèn
    remember_seconds: float = 60.0  # không thấy lại đèn (bị che) trong N giây -> quên vị trí
    max_angle_deg: float = 12.0  # tia ngón tay được lệch khỏi hộp đèn tối đa N độ
    dwell_seconds: float = 0.6  # giữ ngón tay chỉ vào đèn N giây -> chọn
    release_seconds: float = 0.4  # mất dấu ngắn hơn N giây vẫn tính là đang chỉ

    @classmethod
    def from_dict(cls, cfg: dict[str, Any] | None) -> "PointingConfig":
        kwargs: dict[str, Any] = {}
        for name, f in cls.__dataclass_fields__.items():
            value = (cfg or {}).get(name)
            if value is None:
                continue
            if isinstance(f.default, bool):
                kwargs[name] = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
            else:
                kwargs[name] = type(f.default)(value)
        return cls(**kwargs)

    def allows(self, hand: str) -> bool:
        return self.hand.lower() == "any" or self.hand.upper() == hand


# ====================================================================== hướng chỉ tay

@dataclass(frozen=True)
class Ray:
    """Tia chỉ tay trên ảnh, đơn vị pixel: gốc = đầu ngón trỏ."""
    x: float
    y: float
    dx: float  # vector đơn vị
    dy: float


def pointing_ray(landmarks: Any, width: int, height: int, min_planar: float = 0.5) -> Ray | None:
    """Tia từ gốc ngón trỏ qua đầu ngón; None nếu tay không ở dáng chỉ (chỉ ngón trỏ duỗi), hoặc ngón tay chĩa về
    phía camera / ra sau (phần nằm trong mặt phẳng ảnh < ``min_planar``) nên hướng trên ảnh không đáng tin.

    Không xét "tay thả lỏng" (is_relaxed_hand): đèn bàn thường thấp hơn vai, chỉ vào là bàn tay chúc xuống."""
    if not landmarks or len(landmarks) < 21 or classify_static_hand_gesture(landmarks)[0] not in ("POINTING",
                                                                                                  "ONE_FINGER"):
        return None
    mcp, tip = landmarks[5], landmarks[8]
    dx, dy = (tip.x - mcp.x) * width, (tip.y - mcp.y) * height
    dz = float(getattr(tip, "z", 0.0) or 0.0) - float(getattr(mcp, "z", 0.0) or 0.0)
    planar = math.hypot(dx, dy)
    if planar < 4 or planar / math.hypot(planar, dz * width) < min_planar:  # z của MediaPipe cùng tỉ lệ với x
        return None
    return Ray(tip.x * width, tip.y * height, dx / planar, dy / planar)


def ray_deviation_deg(ray: Ray, box: TvBox) -> float:
    """Góc nhỏ nhất (độ) giữa tia và hộp: 0 = tia đi qua hộp (hoặc đầu ngón nằm trong hộp)."""
    if box.x1 <= ray.x <= box.x2 and box.y1 <= ray.y <= box.y2:
        return 0.0
    # góc có dấu từ tia tới 4 góc hộp: hai phía khác dấu và đều ở nửa trước -> tia cắt hộp
    angles = []
    for cx, cy in ((box.x1, box.y1), (box.x2, box.y1), (box.x2, box.y2), (box.x1, box.y2)):
        vx, vy = cx - ray.x, cy - ray.y
        angles.append(math.degrees(math.atan2(ray.dx * vy - ray.dy * vx, ray.dx * vx + ray.dy * vy)))
    if min(angles) <= 0 <= max(angles) and max(angles) - min(angles) < 180:
        return 0.0
    return min(abs(a) for a in angles)


def aimed_lamp(ray: Ray, lamps: "list[Lamp]", max_angle_deg: float) -> "Lamp | None":
    """Đèn đang được chỉ vào; nhiều đèn cùng trúng thì lấy đèn có tâm gần tia nhất."""
    hits = []
    for lamp in lamps:
        deviation = ray_deviation_deg(ray, lamp.box)
        if deviation <= max_angle_deg:
            cx, cy = lamp.box.center
            to_center = abs(math.degrees(math.atan2(ray.dx * (cy - ray.y) - ray.dy * (cx - ray.x),
                                                    ray.dx * (cx - ray.x) + ray.dy * (cy - ray.y))))
            hits.append((deviation, to_center, lamp))
    return min(hits, key=lambda h: h[:2])[2] if hits else None


# ====================================================================== tìm đèn + nhớ vị trí

@dataclass(frozen=True)
class Lamp:
    box: TvBox  # pixel, trên khung hình đã lật gương
    device: GestureDevice | None = None
    marked: bool = False  # khoanh tay


def merge_parts(boxes: list[TvBox]) -> list[TvBox]:
    """Model hay thấy cả cây đèn lẫn riêng cái chao đèn -> chỉ giữ hộp to."""
    kept: list[TvBox] = []
    for b in sorted(boxes, key=lambda b: b.width * b.height, reverse=True):
        if all(_intersection(b, k) < 0.7 * b.width * b.height for k in kept):
            kept.append(b)
    return kept


class LampDetector(TvDetector):
    """D-FINE small Objects365 (Apache-2.0). Đầu ra cùng dạng RF-DETR; ảnh vào chỉ chia 255, không chuẩn hoá."""

    def __init__(self, model_path: Path, conf: float):
        super().__init__(model_path, conf, LAMP_CLASS)
        self.size = (LAMP_INPUT, LAMP_INPUT)

    def detect(self, frame_bgr: np.ndarray) -> list[TvBox]:
        rgb = cv2.cvtColor(cv2.resize(frame_bgr, self.size), cv2.COLOR_BGR2RGB)
        x = np.ascontiguousarray((rgb.astype(np.float32) / 255.0).transpose(2, 0, 1)[None])
        logits, boxes = self._sess.run(["logits", "pred_boxes"], {self._input: x})
        return merge_parts(decode_tv(boxes, logits, frame_bgr.shape[:2], self.conf, self.class_id))


class LampMemory:
    """Nhớ các đèn đã thấy. Thấy lại đúng chỗ -> cập nhật; bị che -> giữ ``remember_seconds``."""

    def __init__(self, remember_seconds: float):
        self.remember_seconds = remember_seconds
        self._items: list[tuple[TvBox, float]] = []

    def update(self, found: list[TvBox], now: float) -> None:
        kept = [(b, t) for b, t in self._items
                if now - t <= self.remember_seconds and all(_iou(b, f) < 0.3 for f in found)]
        self._items = kept + [(f, now) for f in found]

    def current(self, now: float) -> list[TvBox]:
        return [b for b, t in self._items if now - t <= self.remember_seconds]


class LampMarks:
    """Đèn khoanh tay: {device_id: [x1, y1, x2, y2]} (0-1, khung hình đã lật gương) -> đổi độ phân giải vẫn đúng."""

    def __init__(self, path: Path | None):
        self.path = path
        self.boxes: dict[str, list[float]] = {}
        if path and Path(path).exists():
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
                self.boxes = {str(k): [float(x) for x in v] for k, v in data.items() if len(v) == 4}
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                log.warning("Không đọc được %s: %s", path, exc)

    def set(self, device_id: str, box: list[float]) -> None:
        self.boxes[device_id] = [round(min(1.0, max(0.0, float(v))), 4) for v in box]
        self._save()

    def clear(self) -> None:
        self.boxes = {}
        self._save()

    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.boxes, indent=2), encoding="utf-8")


def default_lamp_device(cfg: PointingConfig, devices: DeviceRegistry) -> GestureDevice | None:
    """Thiết bị của cây đèn mà model tìm thấy; None = không chắc (nhiều đèn trong phòng, chưa cấu hình)."""
    lights = devices.candidates("LIGHT")
    if cfg.device:
        key = cfg.device.strip().casefold()
        return next((d for d in lights if key in (d.id.casefold(), d.name.casefold())), None)
    if cfg.room:
        in_room = [d for d in lights if (d.room_name or "").strip().casefold() == cfg.room.strip().casefold()]
        lights = in_room or [d for d in lights if not d.room_name]  # cấu hình tĩnh (.env): không có tên phòng
    return lights[0] if len(lights) == 1 else None


def assign_devices(found: list[TvBox], marks: dict[str, list[float]], default: GestureDevice | None,
                   devices: DeviceRegistry, width: int, height: int) -> list[Lamp]:
    """Gán thiết bị cho từng đèn. Đèn khoanh tay được ưu tiên. Thiết bị mặc định chỉ gán cho 1 cây đèn (điểm cao
    nhất), để chỉ vào cây đèn thường khác trong phòng không bật nhầm."""
    lamps = []
    for device_id, (x1, y1, x2, y2) in marks.items():
        device = devices.get(device_id)
        if device is not None:
            lamps.append(Lamp(TvBox(x1 * width, y1 * height, x2 * width, y2 * height, 1.0), device, True))
    rest = [b for b in found if all(_iou(b, m.box) < 0.3 and _intersection(b, m.box) < 0.7 * b.width * b.height
                                    for m in lamps)]
    if default is not None and any(m.device.id == default.id for m in lamps):
        default = None
    for b in sorted(rest, key=lambda b: b.score, reverse=True):
        lamps.append(Lamp(b, default))
        default = None
    return lamps


# ====================================================================== giữ ngón tay -> chọn

class PointingSelector:
    """Giữ ngón tay chỉ vào 1 đèn đủ lâu -> trả về đèn đó đúng 1 lần; chỉ đi chỗ khác / hạ tay rồi chỉ lại mới
    chọn lại."""

    def __init__(self, dwell_seconds: float = 0.6, release_seconds: float = 0.4):
        self.dwell_seconds, self.release_seconds = dwell_seconds, release_seconds
        self.reset()

    def reset(self) -> None:
        self.device_id: str | None = None
        self._since = self._last = 0.0
        self._fired = False
        self.already_selected = False  # đèn đã được chọn từ trước khi bắt đầu chỉ

    def update(self, device_id: str | None, now: float, selected_id: str | None = None) -> str | None:
        if device_id is None:
            if self.device_id is not None and now - self._last > self.release_seconds:
                self.reset()
            return None
        if device_id != self.device_id or now - self._last > self.release_seconds:
            self.reset()
            self.device_id, self._since = device_id, now
            self.already_selected = device_id == selected_id
        self._last = now
        if not self._fired and now - self._since >= self.dwell_seconds:
            self._fired = True
            return device_id
        return None

    def progress(self, now: float) -> float:
        if self.device_id is None:
            return 0.0
        return 1.0 if self._fired else min(1.0, (now - self._since) / max(1e-6, self.dwell_seconds))


@dataclass(frozen=True)
class PointingResult:
    lamps: list[Lamp]
    rays: dict[str, Ray]  # tay đang ở dáng chỉ
    aimed: Lamp | None = None
    hand: str | None = None  # tay đang chỉ vào ``aimed``
    selected: GestureDevice | None = None  # vừa chọn ở khung hình này
    progress: float = 0.0
    owns_gesture: bool = False  # dáng "1 ngón" của ``hand`` là để chỉ đèn, không phải lệnh cử chỉ


EMPTY = PointingResult([], {})


class LampPointer:
    """Ghép các bước cho vòng lặp cử chỉ: ``update`` mỗi khung hình (nhẹ), tìm đèn chạy ở luồng nền."""

    def __init__(self, cfg: PointingConfig, devices: DeviceRegistry, detector: Any | None,
                 marks_path: Path | None = None):
        self.cfg, self.devices, self.detector = cfg, devices, detector
        self.marks = LampMarks(marks_path)
        self.memory = LampMemory(cfg.remember_seconds)
        self.selector = PointingSelector(cfg.dwell_seconds, cfg.release_seconds)
        self._lock = threading.Lock()
        self._busy = False
        self._last_submit = -1e9
        self._size: tuple[int, int] | None = None
        self.detect_ms = 0.0

    # ---------------------------------------------------------------- tìm đèn
    def _detect(self, frame: np.ndarray, now: float) -> None:
        t0 = time.perf_counter()
        try:
            found = self.detector.detect(frame)
        except Exception:  # noqa: BLE001 - không làm chết camera
            log.exception("Lỗi tìm đèn")
            found = []
        self.detect_ms = (time.perf_counter() - t0) * 1000
        with self._lock:
            first = bool(found) and not self.memory.current(now)
            self.memory.update(found, now)
            self._busy = False
        if first:
            log.info("Chỉ tay chọn đèn: thấy %d đèn (%.0f ms)", len(found), self.detect_ms)

    def look_for_lamps(self, frame: np.ndarray, now: float, active: bool = True) -> None:
        """Chưa bật điều khiển và đã biết chỗ đèn thì thôi tìm (đỡ tốn CPU)."""
        if self.detector is None:
            return
        with self._lock:
            if self._busy or now - self._last_submit < self.cfg.detect_interval:
                return
            if not active and self.memory.current(now):
                return
            self._busy, self._last_submit = True, now
        threading.Thread(target=self._detect, args=(frame.copy(), now), name="lamp-detector", daemon=True).start()

    def lamps(self, now: float, width: int, height: int) -> list[Lamp]:
        with self._lock:
            found = self.memory.current(now)
        return assign_devices(found, self.marks.boxes, default_lamp_device(self.cfg, self.devices), self.devices,
                              width, height)

    # ---------------------------------------------------------------- mỗi khung hình
    def update(self, hands: dict[str, Any], size: tuple[int, int], now: float,
               selected_id: str | None = None) -> PointingResult:
        """``hands``: {"LEFT" / "RIGHT": 21 điểm bàn tay đang đứng yên, hoặc None}; ``size`` = (rộng, cao) khung hình;
        ``selected_id``: thiết bị đang điều khiển."""
        width, height = size
        lamps = self.lamps(now, width, height)
        targets = [lamp for lamp in lamps if lamp.device is not None]
        rays: dict[str, Ray] = {}
        aimed, hand = None, None
        for name in HANDS:
            ray = pointing_ray(hands.get(name), width, height) if self.cfg.allows(name) else None
            if ray is None:
                continue
            rays[name] = ray
            if aimed is None:
                aimed = aimed_lamp(ray, targets, self.cfg.max_angle_deg)
                hand = name if aimed else None
        fired = self.selector.update(aimed.device.id if aimed else None, now, selected_id)
        return PointingResult(
            lamps, rays, aimed, hand, aimed.device if fired and aimed else None, self.selector.progress(now),
            # Đèn đã chọn sẵn thì 1 ngón tay phải vẫn là lệnh như cũ (vào chế độ chỉnh màu) dù tay hướng về phía đèn
            owns_gesture=aimed is not None and (hand == "LEFT" or not self.selector.already_selected))


def build_lamp_pointer(raw_cfg: dict[str, Any] | None, devices: DeviceRegistry, root: Path) -> LampPointer | None:
    cfg = PointingConfig.from_dict(raw_cfg)
    if not cfg.enabled:
        return None
    detector = None
    try:
        detector = LampDetector(Path(root) / LAMP_MODEL, cfg.detect_conf)
    except FileNotFoundError:
        log.warning("Thiếu model tìm đèn %s -> chạy: python scripts/download_models.py. Tạm thời chỉ chọn được đèn "
                    "đã khoanh tay (phím L).", LAMP_MODEL)
    pointer = LampPointer(cfg, devices, detector, Path(root) / MARKS_FILE)
    target = default_lamp_device(cfg, devices)
    log.info("Chỉ tay chọn đèn: BẬT -> %s", target.name if target else
             f"{len(pointer.marks.boxes)} đèn đã khoanh tay (nhiều đèn: khoanh bằng phím L hoặc đặt gesture.pointing.device)")
    return pointer


# ====================================================================== vẽ

def draw_pointing(view: np.ndarray, result: PointingResult, ascii_fn: Any = str) -> None:
    for lamp in result.lamps:
        x1, y1, x2, y2 = lamp.box.as_int()
        on_target = result.aimed is not None and lamp.box == result.aimed.box
        color = (0, 255, 255) if on_target else (0, 200, 0) if lamp.device else (150, 150, 150)
        cv2.rectangle(view, (x1, y1), (x2, y2), color, 3 if on_target else 1)
        label = ascii_fn(lamp.device.name) if lamp.device else "Den ? (chon den roi bam L de gan)"
        cv2.putText(view, label, (x1, max(14, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
        if on_target:
            cv2.rectangle(view, (x1, y2 + 4), (x1 + int((x2 - x1) * result.progress), y2 + 10), color, -1)
    reach = max(view.shape[:2]) * 2
    for hand, ray in result.rays.items():
        color = (0, 255, 255) if hand == result.hand else (200, 200, 200)
        start = (int(ray.x), int(ray.y))
        inside, _, end = cv2.clipLine((0, 0, view.shape[1], view.shape[0]), start,
                                      (int(ray.x + ray.dx * reach), int(ray.y + ray.dy * reach)))
        if inside:
            cv2.line(view, start, end, color, 2 if hand == result.hand else 1, cv2.LINE_AA)
