"""Chế độ ban đêm: nhận cử chỉ đơn giản CHỈ bằng độ sâu của RealSense D455 (không cần ánh sáng).

Khi phòng tối, camera màu không thấy tay nên MediaPipe không chạy được. D455 có máy chiếu laser hồng
ngoại riêng nên vẫn đo được độ sâu trong bóng tối hoàn toàn. Vòng cử chỉ (recognizer.run_gesture_loop)
dùng ``DarknessMonitor`` để tự chuyển:

    phòng sáng -> ảnh màu + MediaPipe (như cũ), tắt máy chiếu laser
    phòng tối  -> bật máy chiếu laser, nhận cử chỉ bằng ``DepthGestureRecognizer``

Cử chỉ ban đêm (chỉ 1 tay, coi là tay phải -> điều khiển thiết bị ĐANG chọn):
    tĩnh : OPEN_PALM (xòe tay), FIST (nắm tay)  - giữ yên tay
    động : SWIPE_LEFT / SWIPE_RIGHT, MOVE_UP / MOVE_DOWN, PUSH_FORWARD / PULL_BACK, WAVE (vẫy tay)
WAVE là cử chỉ bật / tắt điều khiển ban đêm (thay cho 2 tay SHAKA, vì độ sâu không đọc được SHAKA).

Cách tìm bàn tay:
1. Học nền độ sâu (phòng, đồ đạc, người ngồi yên lâu) -> chỉ xét điểm GẦN hơn nền (vật mới / đang động).
2. Bàn tay = cụm điểm gần camera nhất trong vùng đó, cắt còn ~1 bàn tay tính từ đỉnh (bỏ cẳng tay).
3. Bàn tay phải đưa ra TRƯỚC người ít nhất ``hand_ahead_m`` (loại đầu / vai của người đi lại gần).
4. Đếm ngón (vòng tròn quanh lòng bàn tay) + khe giữa các ngón (convexity defects) -> xòe / nắm tay.
5. Quỹ đạo tâm bàn tay theo mét (X, Y, Z) -> vuốt, đưa lên / xuống, đẩy / kéo, vẫy.
"""

from __future__ import annotations

import collections
import dataclasses
import logging
import math
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from ...intent.models import GestureResult, TwoHandFrame

log = logging.getLogger("perception.gesture.night")

NIGHT_STATIC = ("OPEN_PALM", "FIST")
NIGHT_DYNAMIC = ("SWIPE_LEFT", "SWIPE_RIGHT", "MOVE_UP", "MOVE_DOWN", "PUSH_FORWARD", "PULL_BACK", "WAVE")


@dataclass
class NightConfig:
    """config.yaml -> gesture.night (mọi khoá đều tùy chọn)."""

    mode: str = "auto"  # auto (tự bật khi tối) | on (luôn dùng độ sâu) | off (không bao giờ)
    # --- Phát hiện phòng tối: độ sáng trung bình ảnh màu (0-255), có trễ để không bật / tắt liên tục ---
    dark_below: float = 30.0  # sáng < N  liên tục switch_seconds -> chuyển sang ban đêm
    light_above: float = 55.0  # sáng > N liên tục switch_seconds -> về ban ngày
    switch_seconds: float = 2.0
    laser_power: float | None = None  # công suất máy chiếu khi ban đêm (mW), None = mặc định
    # --- Vùng tìm bàn tay ---
    min_distance: float = 0.5  # m (D455 không đo được gần hơn ~0.5 m)
    max_distance: float = 2.5  # m
    static_max_distance: float = 1.8  # xa hơn: ngón tay quá nhỏ -> chỉ nhận cử chỉ động
    hand_band_m: float = 0.12  # độ dày bàn tay tính từ điểm gần nhất
    hand_length_m: float = 0.22  # cắt bàn tay dài tối đa N m từ đỉnh (bỏ cẳng tay)
    hand_ahead_m: float = 0.12  # tay phải đưa ra trước người ít nhất N m
    fg_margin_m: float = 0.10  # điểm gần hơn nền ít nhất N m mới là vật mới
    background_seconds: float = 20.0  # thời gian học nền (vật đứng yên lâu hơn -> thành nền)
    min_hand_area_m2: float = 0.004
    max_hand_area_m2: float = 0.045
    # --- Cử chỉ tĩnh ---
    finger_gap_m: float = 0.02  # khe giữa 2 ngón sâu tối thiểu
    fist_solidity: float = 0.85  # nắm tay: diện tích / bao lồi >= N
    still_speed: float = 0.35  # m/s: tay nhanh hơn -> không đọc hình dạng tay
    # --- Cử chỉ động ---
    swipe_m: float = 0.25
    move_m: float = 0.22
    push_m: float = 0.18
    stroke_seconds: float = 0.7  # quãng đi phải xong trong N giây
    settle_seconds: float = 0.25  # tay mới xuất hiện (vừa giơ lên) chưa tính vuốt trong N giây
    wave_reversals: int = 3  # số lần đổi chiều trái <-> phải
    wave_amplitude_m: float = 0.05
    wave_seconds: float = 1.6
    dynamic_cooldown_seconds: float = 0.6
    lost_seconds: float = 0.3  # mất tay lâu hơn -> xoá quỹ đạo
    activation_gesture: str = "WAVE"  # cử chỉ bật / tắt điều khiển ban đêm

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "NightConfig":
        data = data or {}
        known = {f.name: f for f in dataclasses.fields(cls)}
        kwargs: dict[str, Any] = {}
        for key, value in data.items():
            if key not in known or value is None and key != "laser_power":
                continue
            default = known[key].default
            if isinstance(default, bool):
                kwargs[key] = bool(value)
            elif isinstance(default, int) and not isinstance(default, bool):
                kwargs[key] = int(value)
            elif isinstance(default, float):
                kwargs[key] = float(value)
            elif key == "laser_power":
                kwargs[key] = None if value is None else float(value)
            else:
                kwargs[key] = str(value)
        cfg = cls(**kwargs)
        cfg.mode = cfg.mode.lower()
        cfg.activation_gesture = cfg.activation_gesture.upper()
        return cfg


class DarknessMonitor:
    """Phòng tối hay sáng, theo độ sáng ảnh màu, có trễ (hysteresis) + thời gian giữ."""

    def __init__(self, cfg: NightConfig):
        self._cfg = cfg
        self.is_dark = cfg.mode == "on"
        self.brightness = 0.0
        self._since: float | None = None

    def update(self, frame_bgr: np.ndarray, now: float) -> bool:
        if self._cfg.mode in ("on", "off"):
            self.is_dark = self._cfg.mode == "on"
            return self.is_dark
        small = cv2.resize(frame_bgr, (64, 36), interpolation=cv2.INTER_AREA)
        gray = small if small.ndim == 2 else cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        self.brightness = float(gray.mean())
        want = (self.brightness <= self._cfg.light_above) if self.is_dark else (self.brightness < self._cfg.dark_below)
        if want == self.is_dark:
            self._since = None
        elif self._since is None:
            self._since = now
        elif now - self._since >= self._cfg.switch_seconds:
            self.is_dark, self._since = want, None
        return self.is_dark


@dataclass
class DepthHand:
    contour: np.ndarray | None  # đường viền ở toạ độ ảnh gốc (None khi chỉ đo ở ảnh thu nhỏ)
    bbox: tuple[int, int, int, int]  # x, y, w, h ở ảnh gốc
    top_px: tuple[int, int]  # đỉnh bàn tay (đầu ngón) ở ảnh gốc
    position_m: tuple[float, float, float]  # tâm bàn tay X (phải +), Y (xuống +), Z (xa +)
    area_m2: float
    gaps: int = 0  # khe giữa các ngón (convexity defects)
    fingers: int = 0  # ngón cắt qua vòng tròn quanh lòng bàn tay
    solidity: float = 0.0


def count_reversals(xs: list[float], amplitude: float) -> int:
    """Số lần đổi chiều của dãy toạ độ, chỉ tính khi đi ngược lại ít nhất ``amplitude``."""
    if len(xs) < 3:
        return 0
    direction, reversals = 0, 0
    lo = hi = ext = xs[0]
    for x in xs[1:]:
        if direction == 0:
            lo, hi = min(lo, x), max(hi, x)
            if x - lo >= amplitude:
                direction, ext = 1, x
            elif hi - x >= amplitude:
                direction, ext = -1, x
        elif direction > 0:
            if x > ext:
                ext = x
            elif ext - x >= amplitude:
                direction, ext, reversals = -1, x, reversals + 1
        else:
            if x < ext:
                ext = x
            elif x - ext >= amplitude:
                direction, ext, reversals = 1, x, reversals + 1
    return reversals


class DepthMotion:
    """Quỹ đạo tâm bàn tay (mét) -> cử chỉ động. Mỗi cử chỉ báo 1 lần rồi nghỉ ``dynamic_cooldown_seconds``."""

    def __init__(self, cfg: NightConfig):
        self._cfg = cfg
        self._pts: collections.deque[tuple[float, float, float, float]] = collections.deque()
        self._first_seen: float | None = None
        self._last_seen: float | None = None
        self._cooldown_until = 0.0
        self.speed = 0.0

    def reset(self) -> None:
        self._pts.clear()
        self._first_seen = self._last_seen = None
        self.speed = 0.0

    def update(self, pos: tuple[float, float, float] | None, t: float) -> tuple[str | None, float]:
        cfg = self._cfg
        if pos is None:
            if self._last_seen is not None and t - self._last_seen > cfg.lost_seconds:
                self.reset()
            self.speed = 0.0
            return None, 0.0
        if self._first_seen is None:
            self._first_seen = t
        self._last_seen = t
        self._pts.append((t, *pos))
        horizon = max(cfg.wave_seconds, cfg.stroke_seconds)
        while self._pts and t - self._pts[0][0] > horizon:
            self._pts.popleft()

        recent = [p for p in self._pts if t - p[0] <= 0.15]
        if len(recent) >= 2 and recent[-1][0] > recent[0][0]:
            a, b = recent[0], recent[-1]
            self.speed = math.dist(a[1:], b[1:]) / (b[0] - a[0])
        else:
            self.speed = 0.0

        if t < self._cooldown_until:
            return None, 0.0
        gesture = self._wave(t) or self._stroke(t)
        if gesture:
            self._cooldown_until = t + cfg.dynamic_cooldown_seconds
            last = self._pts[-1]
            self._pts.clear()
            self._pts.append(last)
            return gesture, 0.9
        return None, 0.0

    def _wave(self, t: float) -> str | None:
        xs = [p[1] for p in self._pts if t - p[0] <= self._cfg.wave_seconds]
        if count_reversals(xs, self._cfg.wave_amplitude_m) >= self._cfg.wave_reversals:
            return "WAVE"
        return None

    def _stroke(self, t: float) -> str | None:
        cfg = self._cfg
        now = self._pts[-1]
        settled = (self._first_seen or t) + cfg.settle_seconds
        for p in self._pts:
            if t - p[0] > cfg.stroke_seconds or p[0] < settled:
                continue
            dx, dy, dz = now[1] - p[1], now[2] - p[2], now[3] - p[3]
            ax, ay, az = abs(dx), abs(dy), abs(dz)
            if ax >= cfg.swipe_m and ax >= 2 * ay and ax >= 1.5 * az:
                return "SWIPE_RIGHT" if dx > 0 else "SWIPE_LEFT"
            if ay >= cfg.move_m and ay >= 2 * ax and ay >= 1.5 * az:
                return "MOVE_UP" if dy < 0 else "MOVE_DOWN"
            if az >= cfg.push_m and az >= 1.5 * max(ax, ay):
                return "PUSH_FORWARD" if dz < 0 else "PULL_BACK"
        return None


class DepthGestureRecognizer:
    """Một khung độ sâu (mét, đã lật như gương, căn theo ảnh màu) -> cử chỉ + thông tin để vẽ."""

    SCALE = 4  # tìm tay trên ảnh độ sâu thu nhỏ 4 lần (nhanh), đọc ngón tay trên ảnh gốc

    def __init__(self, cfg: NightConfig | None = None):
        self.cfg = cfg or NightConfig()
        self._motion = DepthMotion(self.cfg)
        self._bg: np.ndarray | None = None
        self._last_t: float | None = None

    def reset(self) -> None:
        """Gọi khi vừa chuyển sang ban đêm: học lại nền, xoá quỹ đạo."""
        self._bg = None
        self._last_t = None
        self._motion.reset()

    # ------------------------------------------------------------------ nền
    def _foreground(self, small: np.ndarray, t: float) -> np.ndarray | None:
        cfg = self.cfg
        has = small > 0
        if self._bg is None or self._bg.shape != small.shape:
            self._bg = small.copy()
            self._last_t = t
            return None  # khung đầu chỉ để học nền
        dt = max(0.0, min(1.0, t - (self._last_t or t)))
        self._last_t = t
        bg = self._bg
        fg = (has & (small >= cfg.min_distance) & (small <= cfg.max_distance)
              & (bg > 0) & (bg - small > cfg.fg_margin_m))
        # Học nền: vật ra xa (lộ phần phía sau) học nhanh; vật lại gần học chậm (tay không bị nuốt vào nền)
        empty = has & (bg <= 0)
        bg[empty] = small[empty]
        slow = min(1.0, dt / max(cfg.background_seconds, 0.1))
        fast = min(1.0, dt / 0.3)
        farther = has & (small > bg)
        nearer = has & (small < bg)
        bg[farther] += fast * (small[farther] - bg[farther])
        bg[nearer] += slow * (small[nearer] - bg[nearer])
        mask = fg.astype(np.uint8)
        # Kernel 2x2 (chẵn) làm phép mở lệch 1 điểm ảnh -> giao lại với mask gốc để không lấy điểm ngoài
        return cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)) & mask

    # ------------------------------------------------------------------ tìm tay
    def find_hand(self, depth: np.ndarray, fx: float, t: float) -> DepthHand | None:
        cfg, s = self.cfg, self.SCALE
        small = np.ascontiguousarray(depth[::s, ::s], dtype=np.float32)
        fg = self._foreground(small, t)
        if fg is None or int(fg.sum()) < 6:
            return None
        fg_vals = small[fg > 0]
        near = float(np.percentile(fg_vals, 3))
        band = ((fg > 0) & (small <= near + cfg.hand_band_m)).astype(np.uint8)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(band, connectivity=8)
        best, best_area = 0, 0
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if area > best_area and float(small[labels == i].min()) <= near + 0.03:
                best, best_area = i, area
        if not best:
            return None
        comp = (labels == best) & (small > 0)
        z = float(np.median(small[comp]))
        if z <= 0:
            return None
        px_per_m = fx / (s * z)  # điểm ảnh (ảnh thu nhỏ) trên 1 mét ở khoảng cách z

        # Cắt còn 1 bàn tay tính từ đỉnh (tay giơ lên: ngón ở trên, cẳng tay ở dưới)
        ys = np.nonzero(comp.any(axis=1))[0]
        top = int(ys[0])
        bottom = min(int(ys[-1]), top + max(2, int(round(cfg.hand_length_m * px_per_m))))
        comp[bottom + 1:, :] = False
        count = int(comp.sum())
        area_m2 = count / (px_per_m ** 2)
        if not cfg.min_hand_area_m2 <= area_m2 <= cfg.max_hand_area_m2:
            return None

        # Tay phải ở trước người: phần còn lại của người (vùng mới khác) phải xa hơn tay ít nhất hand_ahead_m
        grown = cv2.dilate(comp.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        rest = (fg > 0) & ~grown & (band == 0)
        rest_vals = small[rest]
        if rest_vals.size >= 40 and float(np.median(rest_vals)) - z < cfg.hand_ahead_m:
            return None

        yy, xx = np.nonzero(comp)
        cy, cx = float(yy.mean()) * s, float(xx.mean()) * s
        h_full, w_full = depth.shape[:2]
        pos = ((cx - w_full / 2) * z / fx, (cy - h_full / 2) * z / fx, z)
        x0, x1 = int(xx.min()) * s, (int(xx.max()) + 1) * s
        y0, y1 = int(yy.min()) * s, (int(yy.max()) + 1) * s
        top_x = int(xx[yy == yy.min()].mean()) * s
        hand = DepthHand(None, (x0, y0, x1 - x0, y1 - y0), (top_x, y0), pos, area_m2)
        if z <= cfg.static_max_distance:
            self._read_shape(depth, fx, near, hand)
        return hand

    def _read_shape(self, depth: np.ndarray, fx: float, near: float, hand: DepthHand) -> None:
        """Đường viền bàn tay ở ảnh gốc -> số khe giữa các ngón + độ đặc (nắm tay)."""
        cfg = self.cfg
        x, y, w, h = hand.bbox
        # Ảnh thu nhỏ (sau khi lọc nhiễu) làm mất ngón mảnh / ngón cái: nới vùng ~6 cm mỗi bên và phía trên
        pad = max(2 * self.SCALE, int(0.06 * fx / hand.position_m[2]))
        H, W = depth.shape[:2]
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(W, x + w + pad), min(H, y + h)  # không nới xuống dưới (cẳng tay)
        sub = depth[y0:y1, x0:x1]
        mask = ((sub > max(0.0, near - 0.05)) & (sub <= near + cfg.hand_band_m)).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not contours:
            return
        cnt = max(contours, key=cv2.contourArea)
        area = cv2.contourArea(cnt)
        if area < 30:
            return
        hull_pts = cv2.convexHull(cnt)
        hull_area = cv2.contourArea(hull_pts)
        hand.solidity = float(area / hull_area) if hull_area > 0 else 0.0
        hand.contour = cnt + np.array([[x0, y0]], dtype=cnt.dtype)

        z = hand.position_m[2]
        m_per_px = z / fx
        _, cy_top, _, ch = cv2.boundingRect(cnt)
        gaps = 0
        try:
            hull_idx = cv2.convexHull(cnt, returnPoints=False)
            defects = cv2.convexityDefects(cnt, hull_idx) if hull_idx is not None and len(hull_idx) > 3 else None
        except cv2.error:  # bao lồi không đơn điệu (đường viền tự cắt): bỏ qua khung này
            defects = None
        if defects is not None:
            for s_i, e_i, f_i, d in np.asarray(defects).reshape(-1, 4):
                if d / 256.0 * m_per_px < cfg.finger_gap_m:
                    continue
                sp, ep, fp = cnt[s_i][0], cnt[e_i][0], cnt[f_i][0]
                if fp[1] > cy_top + 0.8 * ch:  # khe ở cổ tay, không phải giữa 2 ngón
                    continue
                a = math.dist(sp, ep)
                b = math.dist(sp, fp)
                c = math.dist(ep, fp)
                if b * c == 0:
                    continue
                cos_angle = max(-1.0, min(1.0, (b * b + c * c - a * a) / (2 * b * c)))
                if math.degrees(math.acos(cos_angle)) <= 90:
                    gaps += 1
        hand.gaps = gaps
        hand.fingers = self._count_fingers(mask, cnt, m_per_px)

    @staticmethod
    def _count_fingers(mask: np.ndarray, cnt: np.ndarray, m_per_px: float) -> int:
        """Đếm ngón: vòng tròn tâm lòng bàn tay, bán kính 1.6 lần bán kính lòng bàn tay; mỗi đoạn tay cắt
        qua vòng (rộng như 1 ngón) = 1 ngón. Bỏ đoạn phía dưới (cổ tay). Không phụ thuộc đầu ngón thẳng hàng."""
        only = np.zeros_like(mask)
        cv2.drawContours(only, [cnt], -1, 1, thickness=-1)
        dist = cv2.distanceTransform(only, cv2.DIST_L2, 5)
        _, r, _, (pcx, pcy) = cv2.minMaxLoc(dist)
        if r < 2:
            return 0
        radius = 1.6 * r
        n = max(90, int(2 * math.pi * radius))
        ang = np.linspace(0, 2 * math.pi, n, endpoint=False)
        xs = np.round(pcx + radius * np.cos(ang)).astype(int)
        ys = np.round(pcy + radius * np.sin(ang)).astype(int)  # y xuống dưới: sin > 0 = phía dưới
        inside = (xs >= 0) & (xs < only.shape[1]) & (ys >= 0) & (ys < only.shape[0])
        on = np.zeros(n, bool)
        on[inside] = only[ys[inside], xs[inside]] > 0
        if on.all() or not on.any():
            return 0
        start = int(np.argmin(on))  # bắt đầu ở 1 điểm trống để đoạn không bị cắt đôi ở 0 độ
        on, ang = np.roll(on, -start), np.roll(ang, -start)
        arc_m = radius * (2 * math.pi / n) * m_per_px
        fingers, run = 0, []
        for i in range(n + 1):
            if i < n and on[i]:
                run.append(i)
                continue
            if run:
                width_m = len(run) * arc_m
                mid = ang[run[len(run) // 2]]
                wrist = math.sin(mid) > math.cos(math.radians(45))  # trong ±45° quanh hướng thẳng xuống
                if not wrist and 0.006 <= width_m <= 0.035:
                    fingers += 1
                run = []
        return fingers

    def classify(self, hand: DepthHand) -> tuple[str | None, float]:
        if hand.contour is None:
            return None, 0.0
        if hand.fingers >= 4 or hand.gaps >= 3:
            return "OPEN_PALM", 0.90 if hand.fingers >= 4 and hand.gaps >= 3 else 0.80
        if hand.fingers == 0 and hand.gaps == 0 and hand.solidity >= self.cfg.fist_solidity:
            return "FIST", 0.80
        return None, 0.0

    # ------------------------------------------------------------------ 1 khung
    def process(self, depth: np.ndarray, fx: float, timestamp_ms: int) -> tuple[GestureResult | None, dict[str, Any]]:
        t = timestamp_ms / 1000.0
        hand = self.find_hand(depth, fx, t)
        dynamic, dyn_conf = self._motion.update(hand.position_m if hand else None, t)
        moving = self._motion.speed > self.cfg.still_speed
        static, st_conf = (None, 0.0)
        if hand is not None and not moving:
            static, st_conf = self.classify(hand)

        h, w = depth.shape[:2]
        gesture = dynamic or static
        fingers = 5 if static == "OPEN_PALM" else 0
        meta: dict[str, Any] = {
            "night_hand": hand,
            "night_moving": moving,
            "hand_landmarks": None,
            "left_hand_landmarks": None,
            "right_hand_landmarks": None,
            "left_hand_fingers": 0,
            "right_hand_fingers": fingers,
            "left_hand_gesture": None,
            "right_hand_gesture": gesture,
            "left_hand_relaxed": False,
            "right_hand_relaxed": False,
            "left_hand_moving": False,
            "right_hand_moving": bool(hand is not None and moving and not dynamic),
            "two_hand_gesture": None,
            "right_index_x": hand.top_px[0] / w if hand else None,
            "right_index_y": hand.top_px[1] / h if hand else None,
        }
        if dynamic:
            meta["dynamic_gesture"] = (dynamic, dyn_conf)
        meta["two_hand_frame"] = TwoHandFrame(
            right_hand_gesture=gesture,
            right_hand_fingers=fingers,
            right_index_x=meta["right_index_x"],
            right_index_y=meta["right_index_y"],
        )
        if dynamic:
            return GestureResult(gesture=dynamic, confidence=dyn_conf, source="GESTURE_AI_DEPTH"), meta
        if static:
            return GestureResult(gesture=static, confidence=st_conf, source="GESTURE_AI_DEPTH"), meta
        return None, meta

    # ------------------------------------------------------------------ hiển thị
    def render(self, depth: np.ndarray, meta: dict[str, Any]) -> np.ndarray:
        """Ảnh độ sâu tô màu (gần = sáng) + đường viền bàn tay, cùng kích thước ảnh màu."""
        cfg = self.cfg
        valid = depth > 0
        norm = np.clip((cfg.max_distance + 0.5 - depth) / (cfg.max_distance + 0.5 - cfg.min_distance * 0.6), 0, 1)
        gray = (norm * 255).astype(np.uint8)
        gray[~valid] = 0
        cmap = getattr(cv2, "COLORMAP_TURBO", cv2.COLORMAP_JET)
        view = cv2.applyColorMap(gray, cmap)
        view[~valid] = (0, 0, 0)
        view = cv2.addWeighted(view, 0.55, np.zeros_like(view), 0.45, 0)  # tối bớt cho chữ HUD dễ đọc
        hand: DepthHand | None = meta.get("night_hand")
        if hand is not None:
            x, y, w, h = hand.bbox
            color = (0, 255, 255) if meta.get("night_moving") else (0, 255, 0)
            if hand.contour is not None:
                cv2.drawContours(view, [hand.contour], -1, color, 2)
            else:
                cv2.rectangle(view, (x, y), (x + w, y + h), color, 2)
            cv2.circle(view, hand.top_px, 6, (255, 0, 0), -1)
        return view
