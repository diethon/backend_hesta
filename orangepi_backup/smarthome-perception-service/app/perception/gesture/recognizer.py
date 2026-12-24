"""Unified Gesture AI Pipeline: Static Hand, Dynamic Motion, and Body Pose.

Supports:
- Multi-hand recognition (Left Hand device selection, Right Hand action commands).
- Static Hand Gestures: OPEN_PALM, FIST, THUMBS_UP, THUMBS_DOWN, THUMB_LEFT, THUMB_RIGHT, POINTING, ONE_FINGER,
  TWO_FINGERS, THREE_FINGERS, FOUR_FINGERS, OK_SIGN, PINCH, SHAKA, ROCK, ILOVEYOU, FINGER_GUN, PINKY_UP.
- Dynamic Hand Gestures: SWIPE_LEFT, SWIPE_RIGHT, MOVE_UP, MOVE_DOWN, WAVE, DOUBLE_WAVE, PUSH_FORWARD, PULL_BACK, CIRCLE_CW, CIRCLE_CCW.
- Two-Hand Gestures: HAND_HEART (static), HANDS_APART / HANDS_TOGETHER (dynamic).
- Full catalog with metadata: app/intent/catalog.py
- No body-pose gesture: ARMS_CROSSED was removed and arm raises are disabled, so the pose model is not run.
- Start gesture: nothing is sent until both hands show SHAKA (held ~stable_frames); the same gesture turns
  control off again (config gesture.require_activation, default on). No recognized gesture for
  idle_timeout_seconds (set in the SYNA app; config gesture.idle_timeout_seconds) also turns it off.
- Point at a lamp with the index finger (either hand) to select it, besides the left-hand finger count: the lamps
  are found in the picture by an object detector, see pointing.py (config gesture.pointing).
- Night mode (RealSense D455 only, config gesture.night): when the room goes dark the laser projector is
  switched on and simple gestures are read from depth alone (night_depth.py); WAVE toggles control.
"""

from __future__ import annotations

import dataclasses
import logging
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision as mp_vision

from ...config import normalize_gesture_name
from ...intent.catalog import (
    ACTIVATION_GESTURE,
    DEVICE_TYPE_NAMES_VI,
    GLOBAL_CONTEXT,
    HAND_BOTH,
    HAND_COMBO,
    HAND_LEFT,
    HAND_RIGHT,
    split_binding_key,
)
from ...intent.gesture_intent import IMMEDIATE_LEFT_ACTIONS
from ...intent.models import GestureResult, Intent, TwoHandFrame
from .debounce import DYNAMIC_GESTURES, GestureDebouncer, HoldToggle, IdleTimer, MajorityFilter
from .dynamic_detector import DynamicGestureDetector
from .hand_features import HandMotion, classify_static_hand_gesture, extract_finger_states, is_relaxed_hand
from .night_depth import DarknessMonitor, DepthGestureRecognizer, NightConfig
from .pointing import EMPTY as NOT_POINTING
from .pointing import LampPointer, PointingResult, build_lamp_pointer, draw_pointing
from .two_hand_detector import TwoHandGestureDetector

log = logging.getLogger("perception.gesture")

GestureCallback = Callable[[GestureResult], None]
IntentCallback = Callable[[Intent], None]


@dataclass
class HandObservation:
    landmarks: Any
    canned: str | None = None
    canned_score: float = 0.0
    label: str | None = None  # MediaPipe handedness: "Left" / "Right"
    label_score: float = 0.0


def _position_is_left(lms: Any) -> bool:
    """Fallback when handedness is unknown: screen position + anatomy (mirrored frame, palm to camera)."""
    wrist_x = lms[0].x
    is_anatomical_left = len(lms) >= 18 and lms[2].x > lms[17].x
    return wrist_x < 0.48 or (wrist_x <= 0.55 and is_anatomical_left)


def assign_hands(hands: list[HandObservation]) -> tuple[HandObservation | None, HandObservation | None]:
    """(left, right) hand of the user.

    `label` is the user's real hand ("Left" / "Right"), already corrected by the pipeline for the
    MediaPipe Tasks convention (see UnifiedGesturePipeline._user_hand_label). It is used first because
    it does not depend on where the hand is, so a right
    hand swiping left across the middle of the image stays the right hand (the old position rule turned
    it into the left hand mid-swipe, which wiped the swipe and changed the selected device).
    """
    labelled = [h for h in hands if h.label in ("Left", "Right") and h.label_score >= 0.6]
    if len(hands) == 1:
        h = hands[0]
        if labelled:
            return (h, None) if h.label == "Left" else (None, h)
        return (h, None) if _position_is_left(h.landmarks) else (None, h)
    if len(hands) >= 2:
        a, b = hands[0], hands[1]
        if len(labelled) == 2 and a.label != b.label:
            return (a, b) if a.label == "Left" else (b, a)
        a, b = sorted((a, b), key=lambda h: h.landmarks[0].x)
        return a, b
    return None, None


class UnifiedGesturePipeline:
    def __init__(
        self,
        hand_model_path: Path,
        min_confidence: float = 0.60,
        handedness: str = "mediapipe",  # "mediapipe" (labels) or "position" (screen side)
        swap_handedness: bool = True,
        relaxed_down_deg: float = 40.0,
        max_still_speed: float = 2.0,
    ):
        self._min_confidence = min_confidence
        # A hand pointing more than this many degrees below horizontal hangs relaxed: it is ignored
        # (config gesture.relaxed_hand_down_deg, 90 = never).
        self._relaxed_down_deg = relaxed_down_deg
        # A hand moving faster than this (hand lengths per second) is on its way somewhere (raised from the
        # hip, lowered): its shape is not a gesture (config gesture.max_still_speed, 0 = off).
        self._max_still_speed = max_still_speed
        self._left_motion = HandMotion()
        self._right_motion = HandMotion()
        self._handedness = handedness
        # MediaPipe Tasks labels the hands of the mirrored (selfie) frame the other way round from the
        # user's real hands: its "Left" was the user's right hand. Swap them so LEFT/RIGHT are the user's.
        self._swap_handedness = swap_handedness

        if not hand_model_path.exists():
            raise FileNotFoundError(f"Hand gesture model missing: {hand_model_path}")

        # MediaPipe Gesture Recognizer with num_hands=2 for two-hand interaction
        hand_options = mp_vision.GestureRecognizerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(hand_model_path)),
            running_mode=mp_vision.RunningMode.VIDEO,
            num_hands=2,
            min_hand_detection_confidence=min_confidence,
            min_hand_presence_confidence=min_confidence,
            # Fast swipes blur the hand: a lower tracking threshold keeps it tracked during the motion
            min_tracking_confidence=min(min_confidence, 0.5),
        )
        self._hand_recognizer = mp_vision.GestureRecognizer.create_from_options(hand_options)

        # Dynamic Gesture Detector (Temporal buffer for swipe, wave, push/pull, circle, move)
        self._dynamic_detector = DynamicGestureDetector()

        # Two-hand detector (HAND_HEART, HANDS_APART, HANDS_TOGETHER)
        self._two_hand_detector = TwoHandGestureDetector()

    def _user_hand_label(self, mp_label: str | None) -> str | None:
        """MediaPipe handedness label -> the user's real hand."""
        if getattr(self, "_swap_handedness", False) and mp_label in ("Left", "Right"):
            return "Right" if mp_label == "Left" else "Left"
        return mp_label

    def process_frame(
        self, frame_bgr: Any, timestamp_ms: int
    ) -> tuple[GestureResult | None, dict[str, Any]]:
        """Run perception across hand, dynamic, and pose pipelines for a single frame."""
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)

        debug_meta: dict[str, Any] = {
            "hand_landmarks": None,
            "left_hand_landmarks": None,
            "right_hand_landmarks": None,
            "left_hand_fingers": 0,
            "right_hand_fingers": 0,
            "left_hand_gesture": None,
            "right_hand_gesture": None,
            "pose_landmarks": None,
            "pose_gesture": None,
            "right_index_x": None,
            "right_index_y": None,
            "two_hand_frame": None,
            "two_hand_gesture": None,
            "left_hand_relaxed": False,
            "right_hand_relaxed": False,
            "left_hand_moving": False,
            "right_hand_moving": False,
        }

        # 1. MediaPipe Hand Tracking (up to 2 hands)
        hand_result = self._hand_recognizer.recognize_for_video(mp_image, timestamp_ms)

        left_lms = None
        right_lms = None
        left_canned_name, left_canned_score = None, 0.0
        right_canned_name, right_canned_score = None, 0.0

        if hand_result.hand_landmarks:
            hands = []
            for i, lms in enumerate(hand_result.hand_landmarks[:2]):
                c_name, c_score = None, 0.0
                if len(hand_result.gestures) > i and hand_result.gestures[i]:
                    c_name = hand_result.gestures[i][0].category_name
                    c_score = hand_result.gestures[i][0].score
                label, label_score = None, 0.0
                handedness = getattr(hand_result, "handedness", None) or []
                if self._handedness == "mediapipe" and len(handedness) > i and handedness[i]:
                    label = self._user_hand_label(handedness[i][0].category_name)
                    label_score = handedness[i][0].score
                hands.append(HandObservation(lms, c_name, c_score, label, label_score))
            left_obs, right_obs = assign_hands(hands)
            if left_obs:
                left_lms, left_canned_name, left_canned_score = left_obs.landmarks, left_obs.canned, left_obs.canned_score
            if right_obs:
                right_lms, right_canned_name, right_canned_score = right_obs.landmarks, right_obs.canned, right_obs.canned_score

        debug_meta["left_hand_landmarks"] = left_lms
        debug_meta["right_hand_landmarks"] = right_lms
        debug_meta["hand_landmarks"] = right_lms or left_lms

        # 1b. A hand hanging down (fingers pointing to the floor) is resting, not making a gesture: it is
        #     still drawn, but takes no part in recognition (no command, no device selection, no motion).
        img_h, img_w = frame_bgr.shape[:2]
        aspect = img_w / img_h if img_h else 1.0
        relaxed_deg = getattr(self, "_relaxed_down_deg", 40.0)
        if left_lms and is_relaxed_hand(left_lms, relaxed_deg, aspect):
            debug_meta["left_hand_relaxed"] = True
            left_lms = None
        if right_lms and is_relaxed_hand(right_lms, relaxed_deg, aspect):
            debug_meta["right_hand_relaxed"] = True
            right_lms = None

        # 1c. Static gestures only count while the hand is held still: raising the hand from the hip or
        #     lowering it passes through shapes read as FIST / THUMBS_UP / PINCH (= power off) or a finger
        #     count. The finger position still feeds the realtime modes and the swipe / move detector.
        max_still = getattr(self, "_max_still_speed", 0.0)
        left_moving = right_moving = False
        if hasattr(self, "_left_motion"):
            left_speed = self._left_motion.update(left_lms, timestamp_ms, aspect)
            right_speed = self._right_motion.update(right_lms, timestamp_ms, aspect)
            left_moving = max_still > 0 and left_speed > max_still
            right_moving = max_still > 0 and right_speed > max_still
            debug_meta["left_hand_moving"], debug_meta["right_hand_moving"] = left_moving, right_moving

        # 2. Extract Left Hand Features (Device Selection ONLY)
        left_fingers_count = 0
        left_gesture_name = None
        if left_lms:
            l_state = extract_finger_states(left_lms, is_right_hand=False)
            left_fingers_count = l_state.count
            l_gest, _ = classify_static_hand_gesture(
                left_lms,
                canned_name=left_canned_name,
                canned_score=left_canned_score,
                is_right_hand=False,
            )
            left_gesture_name = l_gest
            if left_moving:
                left_fingers_count, left_gesture_name = 0, None
            debug_meta["left_hand_fingers"] = left_fingers_count
            debug_meta["left_hand_gesture"] = left_gesture_name

        # 3. Extract Right Hand Features (Action Dispatch ONLY)
        right_fingers_count = 0
        right_static_name = None
        right_static_conf = 0.0
        right_index_x = None
        right_index_y = None

        if right_lms:
            r_state = extract_finger_states(right_lms, is_right_hand=True)
            right_fingers_count = r_state.count
            right_static_name, right_static_conf = classify_static_hand_gesture(
                right_lms,
                canned_name=right_canned_name,
                canned_score=right_canned_score,
                is_right_hand=True,
            )
            if right_moving:
                right_fingers_count, right_static_name, right_static_conf = 0, None, 0.0
            right_index_x = right_lms[8].x  # Index finger tip x
            right_index_y = right_lms[8].y  # Index finger tip y
            debug_meta["right_hand_fingers"] = right_fingers_count
            debug_meta["right_hand_gesture"] = right_static_name
            debug_meta["right_index_x"] = right_index_x
            debug_meta["right_index_y"] = right_index_y

        # 4. Dynamic Gesture Recognition (Circle, Swipe, Wave, Move, Push/Pull) - strictly on RIGHT hand
        dynamic_name, dynamic_conf = None, 0.0
        if right_lms:
            dynamic_name, dynamic_conf = self._dynamic_detector.update(right_lms, timestamp_ms)
            if dynamic_name:
                debug_meta["dynamic_gesture"] = (dynamic_name, dynamic_conf)
        else:
            # A hand missed for a frame or two (motion blur) must not wipe the trajectory;
            # update(None) clears it only after a real gap.
            self._dynamic_detector.update(None, timestamp_ms)

        # If hand is moving fast across frames, suppress static OPEN_PALM / FOUR_FINGERS to prevent SWIPE from being confused
        if self._dynamic_detector.is_hand_moving_fast():
            if right_static_name in ("OPEN_PALM", "FOUR_FINGERS"):
                right_static_name = None

        # 4b. Two-hand gestures (both hands must be visible)
        two_hand_name, two_hand_conf = self._two_hand_detector.update(left_lms, right_lms, timestamp_ms)
        if two_hand_name:
            debug_meta["two_hand_gesture"] = (two_hand_name, two_hand_conf)
            # The right hand's own trajectory was part of the two-hand motion; do not also read it as a swipe.
            self._dynamic_detector.reset()
            dynamic_name, dynamic_conf = None, 0.0

        # Construct TwoHandFrame
        two_hand_frame = TwoHandFrame(
            left_hand_gesture=left_gesture_name,
            left_hand_fingers=left_fingers_count,
            right_hand_gesture=dynamic_name or right_static_name,
            right_hand_fingers=right_fingers_count,
            right_index_x=right_index_x,
            right_index_y=right_index_y,
            two_hand_gesture=two_hand_name,
            timestamp=time.time(),
        )
        debug_meta["two_hand_frame"] = two_hand_frame

        # Top candidate: two-hand gesture, then the right hand.
        # The left hand is handled by the gesture loop (selection + left-hand shortcuts + combos).
        if two_hand_name:
            return GestureResult(
                gesture=two_hand_name, confidence=two_hand_conf, source="GESTURE_AI", hand=HAND_BOTH
            ), debug_meta
        if dynamic_name:
            return GestureResult(gesture=dynamic_name, confidence=dynamic_conf, source="GESTURE_AI"), debug_meta
        if right_static_name and right_static_conf >= self._min_confidence:
            return GestureResult(gesture=right_static_name, confidence=right_static_conf, source="GESTURE_AI"), debug_meta

        return None, debug_meta

    def close(self) -> None:
        try:
            self._hand_recognizer.close()
        except Exception:
            pass


_NO_GESTURE = {"", "NONE", "UNKNOWN"}


def gesture_seen(candidate: GestureResult | None, two_hand: TwoHandFrame | None) -> bool:
    """A hand gesture was recognized this frame (keeps gesture control from timing out)."""
    names = [candidate.gesture if candidate else None]
    if two_hand:
        names += [two_hand.left_hand_gesture, two_hand.right_hand_gesture, two_hand.two_hand_gesture]
    return any(n and normalize_gesture_name(str(n)) not in _NO_GESTURE for n in names)


def _ascii(text: str) -> str:
    """OpenCV Hershey fonts are ASCII only: strip Vietnamese diacritics for the HUD."""
    text = text.replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


_FINGER_LABELS = {
    "POINTING": "1 ngon",
    "TWO_FINGERS": "2 ngon",
    "THREE_FINGERS": "3 ngon",
    "FOUR_FINGERS": "4 ngon",
    "OPEN_PALM": "5 ngon",
}


def _left_hand_shortcuts(state_mgr: Any) -> list[tuple[str, bool]]:
    """HUD rows: default left-hand device selection + left-hand device shortcuts (label, is_active)."""
    active_type = state_mgr.active_device.value
    target = state_mgr.active_target()
    shortcuts = state_mgr.bindings.shortcuts()
    rows: list[tuple[str, bool]] = []
    for key, binding in state_mgr.bindings.default_table(GLOBAL_CONTEXT).items():
        hand, gesture = split_binding_key(key)
        if hand != HAND_LEFT or binding.action != "SELECT_TYPE":
            continue
        if key in shortcuts:
            continue  # overridden by a user SELECT_DEVICE shortcut below
        count = len(state_mgr.devices.candidates(binding.target))
        name = DEVICE_TYPE_NAMES_VI.get(binding.target, binding.target)
        label = f"{_FINGER_LABELS.get(gesture, gesture)}: {name}" + (f" ({count})" if count > 1 else "")
        rows.append((label, binding.target == active_type))
    for key, binding in shortcuts.items():
        hand, gesture = split_binding_key(key)
        if hand != HAND_LEFT or binding.action != "SELECT_DEVICE":
            continue
        device = state_mgr.devices.get(binding.target)
        prefix = _FINGER_LABELS.get(gesture, gesture)
        rows.append((f"{prefix}: {device.name if device else '?'}", bool(device and target and device.id == target.id)))
    return rows


def _device_line(state_mgr: Any) -> str:
    """'Dang dieu khien: <name> (i/n)'; with lights, every light with the selected one in [brackets]."""
    dtype = state_mgr.active_device.value
    target = state_mgr.active_target()
    if target is None:
        return f"Chua co {DEVICE_TYPE_NAMES_VI.get(dtype, dtype)}"
    pos, total = state_mgr.active_position()
    if dtype == "LIGHT" and total > 1:
        lights = state_mgr.devices.candidates(dtype)
        names = [f"[{d.name}]" if d.id == target.id else d.name for d in lights]
        line = f"Den {pos}/{total}: " + " | ".join(names) + "  (vuot trai/phai: doi den)"
        if len(line) <= 95 or not pos:
            return line
        # Too long for the camera window: previous < [selected] > next
        prev, nxt = lights[(pos - 2) % total], lights[pos % total]
        return f"Den {pos}/{total}: {prev.name} < [{target.name}] > {nxt.name}"
    return f"Dang dieu khien: {target.name}" + (f" ({pos}/{total})" if total > 1 and pos else "")


class _CaptureAdapter:
    """Cho RealSense D455 (pyrealsense2) dùng như cv2.VideoCapture: read() -> (ok, frame BGR)."""

    def __init__(self, source: Any):
        self._source = source
        self.last: Any = None  # Frame vừa đọc (màu + độ sâu) - chế độ ban đêm dùng độ sâu

    def isOpened(self) -> bool:  # noqa: N802 - giống API của OpenCV
        return True

    def read(self) -> tuple[bool, Any]:
        frame = self._source.read()
        self.last = frame
        return (frame is not None), (None if frame is None else frame.color)

    def set_night(self, on: bool, laser_power: float | None = None) -> bool:
        """Ban đêm: bật máy chiếu laser (đo độ sâu khi tối) + giữ FPS. Ban ngày: tắt laser, như cũ."""
        setter = getattr(self._source, "set_emitter", None)
        ok = bool(setter and setter(on, laser_power if on else None))
        keep_fps = getattr(self._source, "set_keep_fps", None)
        if keep_fps:
            keep_fps(on)
        return ok

    def release(self) -> None:
        self._source.close()

    @property
    def name(self) -> str:
        return str(getattr(self._source, "name", "RealSense D455"))


def open_gesture_camera(camera: str, camera_index: int, realsense: dict[str, Any] | None = None) -> Any:
    """camera: webcam | realsense | auto. D455 mở ảnh màu + độ sâu (không hồng ngoại); máy chiếu laser tắt,
    chỉ bật khi phòng tối (chế độ ban đêm nhận cử chỉ bằng độ sâu)."""
    kind = (camera or "webcam").lower()
    if kind in ("realsense", "auto"):
        from ..face.camera_source import RealSenseSource

        rs_cfg = realsense or {}
        try:
            return _CaptureAdapter(RealSenseSource(
                width=int(rs_cfg.get("width", 848)), height=int(rs_cfg.get("height", 480)),
                fps=int(rs_cfg.get("fps", 30)), enable_ir=False, emitter=False, temporal_filter=False))
        except RuntimeError as exc:
            if kind == "realsense":
                raise
            log.info("Không dùng được RealSense cho cử chỉ (%s) -> dùng webcam", exc)
    return cv2.VideoCapture(camera_index)


def _mark_lamp(frame: Any, pointer: LampPointer, state_mgr: Any) -> str:
    """Key L: draw a box around a lamp the detector misses (or cannot tell apart) and tie it to the selected light."""
    target = state_mgr.active_target()
    if target is None or target.type != "LIGHT":
        return "Chon den can gan truoc (tay trai 1 ngon), roi bam L"
    title = _ascii(f"Khoanh {target.name}: keo chuot quanh den, Enter = luu, C = huy")
    x, y, bw, bh = cv2.selectROI(title, frame, showCrosshair=False)
    cv2.destroyWindow(title)
    if bw < 8 or bh < 8:
        return "Da huy khoanh den"
    h, w = frame.shape[:2]
    pointer.marks.set(target.id, [x / w, y / h, (x + bw) / w, (y + bh) / h])
    log.info("Đã khoanh vị trí %s", target.name)
    return f"Da gan vi tri: {target.name}"


def run_gesture_loop(
    camera_index: int,
    model_path: Path,
    min_confidence: float = 0.60,
    stable_frames: int = 8,
    cooldown_seconds: float = 2.0,
    on_gesture: GestureCallback | None = None,
    on_intent: IntentCallback | None = None,
    settings: Any | None = None,
    feedback_provider: Callable[[], tuple[str, tuple[int, int, int]] | None] | None = None,
    window_title: str = "Hesta SmartHome OS - Gesture AI (q to quit)",
    camera: str = "webcam",
) -> None:
    """Capture webcam stream, run real-time perception, display rich HUD overlay, and dispatch intents."""
    from ...config import PROJECT_ROOT, load_settings
    from ...intent.gesture_intent import GestureStateManager, get_default_state_manager
    from ...live_frames import app_ui

    settings = settings or load_settings()
    state_mgr = get_default_state_manager(settings)

    realsense_cfg = ((getattr(settings, "face", {}) or {}).get("local") or {}).get("realsense") or {}
    cap = open_gesture_camera(camera, camera_index, realsense_cfg)
    if not cap.isOpened():
        raise RuntimeError(
            f"Cannot open camera index {camera_index}. "
            "Please verify webcam permissions or change CAMERA_INDEX in .env."
        )

    gesture_cfg = getattr(settings, "gesture", {}) or {}
    pipeline = UnifiedGesturePipeline(
        hand_model_path=model_path,
        min_confidence=min_confidence,
        handedness=str(gesture_cfg.get("handedness", "mediapipe")),
        swap_handedness=bool(gesture_cfg.get("swap_handedness", True)),
        relaxed_down_deg=float(gesture_cfg.get("relaxed_hand_down_deg", 40)),
        max_still_speed=float(gesture_cfg.get("max_still_speed", 2.0)),
    )
    debouncer = GestureDebouncer(
        stable_frames=stable_frames,
        cooldown_seconds=cooldown_seconds,
        dynamic_cooldown_seconds=float(gesture_cfg.get("dynamic_cooldown_seconds", 0.8)),
    )
    left_debouncer = GestureDebouncer(stable_frames=stable_frames, cooldown_seconds=cooldown_seconds)
    # The left hand selects the device every frame: a one-frame misread (5 fingers read as 4) must not
    # switch the device just as the right hand fires a command, so it is smoothed by a majority vote.
    left_filter = MajorityFilter(
        window=int(gesture_cfg.get("left_hand_window", 7)),
        min_votes=int(gesture_cfg.get("left_hand_votes", 5)),
    )
    # Start gesture: SHAKA on both hands turns gesture control on (and off again). Required or not is
    # state_mgr.require_activation (config gesture.require_activation, overridden by the SYNA app setting).
    require_activation = state_mgr.require_activation
    activation = HoldToggle(stable_frames=int(gesture_cfg.get("activation_frames", stable_frames)))
    state_mgr.set_control_active(not require_activation, reason="startup")
    # No gesture for idle_timeout_seconds (set in the SYNA app, 0 = never) -> back to "not activated".
    idle = IdleTimer(state_mgr.idle_timeout_seconds)

    # Chế độ ban đêm (gesture.night): phòng tối -> bật laser D455, nhận cử chỉ đơn giản chỉ bằng độ sâu.
    night_cfg = NightConfig.from_dict(gesture_cfg.get("night"))
    darkness = DarknessMonitor(night_cfg)
    night_rec: DepthGestureRecognizer | None = None
    if night_cfg.mode != "off":
        if isinstance(cap, _CaptureAdapter):
            night_rec = DepthGestureRecognizer(night_cfg)
        else:
            log.info("Chế độ ban đêm cần RealSense D455 (webcam không có độ sâu) -> tắt")
    night_on = False

    # Chỉ tay vào đèn để chọn (gesture.pointing), song song với chọn bằng số ngón tay trái.
    pointer = build_lamp_pointer(gesture_cfg.get("pointing"), state_mgr.devices, PROJECT_ROOT)

    start_mono = time.monotonic()
    last_fired_gesture: str | None = None
    last_fired_time: float = 0.0

    current_preview_rgb: tuple[int, int, int] = (255, 255, 255)
    current_preview_brightness: int = 50

    def _color_cb(r: int, g: int, b: int) -> None:
        nonlocal current_preview_rgb
        current_preview_rgb = (r, g, b)

    def _brightness_cb(br: int) -> None:
        nonlocal current_preview_brightness
        current_preview_brightness = br

    fps, fps_t0, fps_n = 0.0, time.monotonic(), 0
    log.info("Gesture perception loop started (camera=%s, min_conf=%.2f)",
             "RealSense D455" if isinstance(cap, _CaptureAdapter) else f"webcam #{camera_index}", min_confidence)
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                log.warning("Webcam frame read failed; exiting loop")
                break

            # Mirror frame horizontally for intuitive interaction
            frame = cv2.flip(frame, 1)
            h, w = frame.shape[:2]
            fps_n += 1
            now_fps = time.monotonic()
            if now_fps - fps_t0 >= 1.0:
                fps, fps_t0, fps_n = fps_n / (now_fps - fps_t0), now_fps, 0
            timestamp_ms = int((time.monotonic() - start_mono) * 1000)

            # Phòng tối / sáng -> đổi giữa độ sâu (ban đêm) và ảnh màu + MediaPipe (ban ngày)
            if night_rec is not None and darkness.update(frame, time.monotonic()) != night_on:
                night_on = darkness.is_dark
                cap.set_night(night_on, night_cfg.laser_power)
                night_rec.reset()
                pipeline._dynamic_detector.reset()
                debouncer.reset()
                left_debouncer.reset()
                left_filter.reset()
                activation.reset()
                last_fired_gesture = ("CHE DO BAN DEM (do sau): xoe/nam tay, vuot, vay tay" if night_on
                                      else "CHE DO BAN NGAY (anh mau)")
                last_fired_time = time.monotonic()
                log.info("Độ sáng %.0f -> %s", darkness.brightness,
                         "CHẾ ĐỘ BAN ĐÊM: bật laser, nhận cử chỉ bằng độ sâu" if night_on
                         else "chế độ ban ngày: ảnh màu + MediaPipe")

            rs_frame = cap.last if night_on else None
            if rs_frame is not None and rs_frame.depth is not None:
                depth = np.ascontiguousarray(rs_frame.depth[:, ::-1])  # lật như ảnh màu
                candidate, debug_meta = night_rec.process(depth, float(rs_frame.fx or 0.6 * w), timestamp_ms)
                frame = night_rec.render(depth, debug_meta)
            else:
                candidate, debug_meta = pipeline.process_frame(frame, timestamp_ms)
            two_hand: TwoHandFrame = debug_meta.get("two_hand_frame")

            # 0a. Pointing at a lamp: needs the colour picture and control on; a mode (colour, brightness, TV
            #     keys, timer) uses the index finger itself, so pointing is off meanwhile.
            aim: PointingResult = NOT_POINTING
            if pointer is not None and not night_on:
                now_aim = time.monotonic()
                pointer.look_for_lamps(frame, now_aim, active=state_mgr.control_active)
                can_point = (state_mgr.control_active and not state_mgr.is_in_continuous_mode()
                             and not (two_hand and two_hand.two_hand_gesture))
                current = state_mgr.active_target()
                aim = pointer.update(
                    {side: None if not can_point or debug_meta.get(f"{side.lower()}_hand_moving")
                     else debug_meta.get(f"{side.lower()}_hand_landmarks") for side in (HAND_LEFT, HAND_RIGHT)},
                    (w, h), now_aim, current.id if current else None)
                if aim.owns_gesture and aim.hand == HAND_RIGHT and candidate and normalize_gesture_name(
                        candidate.gesture) in ("POINTING", "ONE_FINGER"):
                    candidate = None  # 1 finger of the right hand is aimed at a lamp: not a command
                if aim.selected is not None and state_mgr.select_device(aim.selected.id):
                    last_fired_gesture, last_fired_time = _ascii(f"CHI TAY CHON: {aim.selected.name}"), now_aim

            # The owner turned the start gesture on / off in the SYNA app: off -> control on right away,
            # on -> back to "not activated" until both hands show SHAKA.
            if state_mgr.require_activation != require_activation:
                require_activation = state_mgr.require_activation
                state_mgr.set_control_active(not require_activation, reason="setting")
                activation.reset()
                debouncer.reset()
                left_debouncer.reset()
                left_filter.reset()
                idle.reset(time.monotonic())
                log.info("Start gesture (2 tay SHAKA) %s", "required" if require_activation else "not required")

            # 0. Start gesture: SHAKA on both hands toggles gesture control. It is not also a right-hand
            #    command (SHAKA = AC swing), so the candidate is dropped while both hands show it.
            #    Ban đêm (độ sâu không đọc được SHAKA): vẫy tay (night.activation_gesture) bật / tắt.
            start_gesture = not night_on and require_activation and all(
                normalize_gesture_name(debug_meta.get(k) or "") == ACTIVATION_GESTURE
                for k in ("left_hand_gesture", "right_hand_gesture")
            )
            night_toggle = bool(night_on and require_activation and candidate
                                and normalize_gesture_name(candidate.gesture) == night_cfg.activation_gesture)
            if start_gesture or night_toggle:
                candidate = None
            now_mono = time.monotonic()
            if activation.update(start_gesture) or night_toggle:
                state_mgr.set_control_active(not state_mgr.control_active)
                debouncer.reset()
                left_debouncer.reset()
                left_filter.reset()
                idle.reset(now_mono)
                last_fired_gesture = "KICH HOAT DIEU KHIEN" if state_mgr.control_active else "TAT DIEU KHIEN"
                last_fired_time = now_mono
            # 0b. Idle timeout: no recognized gesture for a while -> control goes back to "not activated"
            idle.timeout = state_mgr.idle_timeout_seconds if require_activation else 0.0
            if state_mgr.control_active and idle.update(gesture_seen(candidate, two_hand) or start_gesture
                                                        or aim.aimed is not None, now_mono):
                state_mgr.set_control_active(False, reason="idle")
                debouncer.reset()
                left_debouncer.reset()
                left_filter.reset()
                log.info("Gesture control turned off: no gesture for %.0fs", idle.timeout)
                last_fired_gesture = f"TU TAT: {idle.timeout:.0f}s khong thay cu chi"
                last_fired_time = now_mono
                candidate = None
            control_on = state_mgr.control_active

            # 1. Left hand (smoothed): selection gestures apply at once; other left-hand shortcuts are debounced
            raw_left = None
            if control_on and two_hand and two_hand.left_hand_gesture and not two_hand.two_hand_gesture:
                raw_left = normalize_gesture_name(two_hand.left_hand_gesture)
            if aim.owns_gesture and aim.hand == HAND_LEFT:
                raw_left = None  # aimed at a lamp: not the "1 finger = lights" selection
            left_gesture = left_filter.update(raw_left)
            if left_gesture:
                state_mgr.handle_left_hand(left_gesture)
            if two_hand:
                two_hand = dataclasses.replace(
                    two_hand,
                    left_hand_gesture=left_gesture,
                    left_hand_fingers=two_hand.left_hand_fingers if left_gesture else 0,
                )

            # 1b. Left + right static gestures held together may form a user combo shortcut
            if left_gesture and two_hand.right_hand_gesture and two_hand.right_hand_gesture not in DYNAMIC_GESTURES:
                combo = state_mgr.bindings.combo_for(left_gesture, normalize_gesture_name(two_hand.right_hand_gesture))
                if combo:
                    candidate = GestureResult(gesture=combo, confidence=1.0, source="GESTURE_AI", hand=HAND_COMBO)
            left_binding = (
                state_mgr.bindings.resolve(state_mgr.active_device.value, left_gesture, HAND_LEFT)
                if left_gesture else None
            )
            left_fired = left_debouncer.update(
                left_gesture if left_binding and left_binding.action not in IMMEDIATE_LEFT_ACTIONS else None
            )
            if left_fired and on_gesture:
                last_fired_gesture, last_fired_time = f"LEFT {left_fired}", time.monotonic()
                log.info("LEFT-HAND GESTURE EVENT TRIGGERED: %s", left_fired)
                on_gesture(GestureResult(
                    gesture=left_fired,
                    confidence=1.0,
                    source="GESTURE_AI",
                    target_device_type=state_mgr.active_device.value,
                    hand=HAND_LEFT,
                ))

            # 2. Check for continuous / stateful events in state_mgr (realtime RGB, Brightness, Timer)
            # Discrete commands (OPEN_PALM, FIST, etc.) are strictly handled via debouncer below.
            if control_on and two_hand and state_mgr.is_in_continuous_mode():
                frame_intent = state_mgr.process_continuous_frame(
                    two_hand,
                    realtime_color_callback=_color_cb,
                    realtime_brightness_callback=_brightness_cb,
                )
                if frame_intent and on_intent:
                    on_intent(frame_intent)

            # 3. Debounce and fire discrete gestures
            fired_gesture_name: str | None = None
            if candidate and control_on:
                fired_gesture_name = debouncer.update(candidate.gesture)
            else:
                debouncer.update(None)

            if fired_gesture_name:
                last_fired_gesture = fired_gesture_name
                last_fired_time = time.monotonic()
                log.info("GESTURE EVENT TRIGGERED: %s", fired_gesture_name)

                res = GestureResult(
                    gesture=fired_gesture_name,
                    confidence=candidate.confidence if candidate else 1.0,
                    source="GESTURE_AI",
                    target_device_type=state_mgr.active_device.value,
                    hand=candidate.hand if candidate and candidate.gesture == fired_gesture_name else HAND_RIGHT,
                )

                if on_gesture:
                    on_gesture(res)

            # ================= MINIMAL OVERLAY (FPS + CAMERA ONLY) =================
            clean_frame = frame.copy() if pointer is not None else frame  # for marking a lamp (key L)
            if pointer is not None:
                draw_pointing(frame, aim, _ascii)
            # Chỉ giữ FPS + tên camera / độ phân giải ở góc phải trên (bỏ hết chữ HUD trên khung hình)
            cam_name = (cap.name.split(",")[0] if isinstance(cap, _CaptureAdapter)
                        else f"Webcam #{camera_index} {w}x{h}")  # tên RealSense đã có độ phân giải
            info = _ascii(f"{fps:.0f} FPS | {cam_name}")
            (tw, th), _ = cv2.getTextSize(info, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
            cv2.rectangle(frame, (w - tw - 22, 10), (w - 8, 20 + th + 8), (30, 30, 30), -1)
            cv2.putText(frame, info, (w - tw - 15, 20 + th), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                        (255, 255, 255), 1, cv2.LINE_AA)

            cv2.imshow(window_title, frame)
            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            if pointer is not None and not night_on and not app_ui():
                if key in (ord("l"), ord("L")):
                    last_fired_gesture = _mark_lamp(clean_frame, pointer, state_mgr)
                    last_fired_time = time.monotonic()
                elif key in (ord("k"), ord("K")):
                    pointer.marks.clear()
                    last_fired_gesture, last_fired_time = "Da xoa cac den khoanh tay", time.monotonic()
    finally:
        pipeline.close()
        cap.release()
        cv2.destroyAllWindows()
        log.info("Gesture perception loop stopped")
