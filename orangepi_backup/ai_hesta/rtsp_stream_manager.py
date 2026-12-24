#!/usr/bin/env python3
"""
HESTA RTSP & Camera Stream Manager (Production-Grade v4.0)
=========================================================
Enhanced Production Pipeline:
- Dedicated capture thread with single-element queue (Bufferless, zero frame drift).
- Watchdog thread for frame staleness detection (> 3.5s timeout).
- Health status callback (ONLINE, OFFLINE, RECONNECTING).
- Freeze-frame failover with explicit HUD watermark (avoids black screen & AI blindness).
- Exponential backoff auto-reconnect (1s -> 2s -> 4s -> 8s -> 15s cap).
- Real-time FPS & network latency metrics.
"""

import os
import time
import threading
from typing import Tuple, Optional, Union, Callable, Dict, Any
import cv2
import numpy as np


# Cameras this webcam reader must never take when it searches for the webcam after a USB re-enumeration.
# The RealSense D455 on the Orange Pi belongs to the perception service (gesture / face / garage cameras):
# grabbing it there leaves the perception camera with "Device or resource busy".
# Env HESTA_WEBCAM_EXCLUDE: comma-separated name fragments (case-insensitive), "" = exclude nothing.
WEBCAM_EXCLUDE = [p.strip().lower() for p in os.getenv("HESTA_WEBCAM_EXCLUDE", "RealSense").split(",") if p.strip()]


def _video_device_name(device_index: int) -> str:
    """V4L2 device name of /dev/video<index> (Linux), "" if unknown."""
    try:
        with open(f"/sys/class/video4linux/video{device_index}/name", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _is_excluded_camera(device_index: int) -> bool:
    name = _video_device_name(device_index).lower()
    return bool(name) and any(part in name for part in WEBCAM_EXCLUDE)


class RTSPStreamManager:
    """
    Production-grade threaded camera reader for both IP Camera (RTSP) and Webcam.
    Includes active watchdog, freeze-frame caching, and health telemetry.
    """
    def __init__(
        self,
        source: Union[int, str],
        name: str = "HestaCamera",
        stale_timeout_sec: float = 3.5,
        health_callback: Optional[Callable[[Dict[str, Any]], None]] = None
    ):
        self.source = source
        self.name = name
        self.is_rtsp = isinstance(source, str) and ("rtsp://" in source or "http://" in source)
        self.stale_timeout_sec = stale_timeout_sec
        self.health_callback = health_callback

        self.cap: Optional[cv2.VideoCapture] = None
        self.frame: Optional[np.ndarray] = None
        self.last_valid_frame: Optional[np.ndarray] = None
        self.last_read_ts = 0.0
        
        # Connection status: CONNECTING | ONLINE | RECONNECTING | OFFLINE
        self.status = "CONNECTING"
        self.is_connected = False
        self.is_running = False
        self.reconnect_count = 0
        self.measured_fps = 0.0
        self.fps_frame_counter = 0
        self.fps_calc_ts = time.time()
        self._cap_generation = 0

        self.lock = threading.Lock()
        self.frame_seq = 0
        self.frame_cond = threading.Condition(self.lock)
        self.worker_thread: Optional[threading.Thread] = None
        self.watchdog_thread: Optional[threading.Thread] = None

    def start(self) -> "RTSPStreamManager":
        self.is_running = True
        self.worker_thread = threading.Thread(
            target=self._capture_loop,
            name=f"RTSPWorker_{self.name}",
            daemon=True
        )
        self.worker_thread.start()

        self.watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name=f"RTSPWatchdog_{self.name}",
            daemon=True
        )
        self.watchdog_thread.start()

        print(f"[StreamManager v4] Started capture & watchdog threads for {self.name} (Source: {self.source})")
        return self

    def switch_source(self, new_source) -> None:
        """Dynamically switches camera/video source without stopping background worker threads."""
        with self.lock:
            self.source = new_source
            self.is_rtsp = isinstance(new_source, str) and ("rtsp://" in new_source or "http://" in new_source)
            if self.cap is not None:
                try:
                    self.cap.release()
                except Exception:
                    pass
                self.cap = None
            self.is_connected = False
            self.status = "CONNECTING"
            self.reconnect_count = 0
            self.frame = None
            self.last_valid_frame = None
        print(f"[StreamManager] Switched source to: {new_source}")

    def _set_status(self, new_status: str, reason: str = ""):
        with self.lock:
            prev_status = self.status
            self.status = new_status
            self.is_connected = (new_status == "ONLINE")

        if prev_status != new_status:
            print(f"[StreamManager] Status changed: {prev_status} -> {new_status} (Reason: {reason})")
            if self.health_callback:
                try:
                    self.health_callback(self.get_health())
                except Exception as e:
                    print(f"[StreamManager] Error invoking health callback: {e}")

    def _try_open_usb_index(self, device_index: int) -> Tuple[Optional[cv2.VideoCapture], Optional[np.ndarray]]:
        """Open a V4L2/USB webcam index with low-latency MJPG settings and verify 1st frame."""
        if _is_excluded_camera(device_index):
            return None, None
        if os.environ.get("HESTA_USB_RESOLUTION") == "1280x720":
            cap, frame = self._open_usb_mode(device_index, 1280, 720)
            if cap is not None:
                return cap, frame
            print(f"[StreamManager] USB {device_index}: 720p unavailable, retrying at 640x480")
        return self._open_usb_mode(device_index, 640, 480)

    def _open_usb_mode(self, device_index: int, width: int, height: int) -> Tuple[Optional[cv2.VideoCapture], Optional[np.ndarray]]:
        # Linux: force V4L2 so index N is exactly /dev/videoN (the name checked above); other backends
        # (e.g. OpenCV's Orbbec/obsensor probe) may number cameras differently.
        cap = cv2.VideoCapture(device_index, cv2.CAP_V4L2) if os.path.isdir("/sys/class/video4linux") else cv2.VideoCapture(device_index)
        try:
            # At 720p, let V4L2 capture the next frame during MJPEG decoding.
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            cap.set(cv2.CAP_PROP_FPS, 30)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 2 if width == 1280 else 1)
        except Exception:
            pass

        if cap is not None and cap.isOpened():
            ret, test_frame = cap.read()
            # Drivers may accept set() yet silently negotiate a different USB mode.
            if ret and test_frame is not None and (
                width == 640 or test_frame.shape[:2] == (height, width)
            ):
                return cap, test_frame

        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        return None, None

    def _open_capture(self) -> bool:
        with self.lock:
            self._cap_generation += 1
            gen = self._cap_generation
            old_cap = self.cap
            self.cap = None
        if old_cap is not None:
            try:
                old_cap.release()
            except Exception:
                pass

        new_cap = None
        test_frame = None
        if self.is_rtsp:
            # Low-latency RTSP flags for OpenCV FFMPEG backend with 2s socket timeout to prevent hang
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|buffer_size;1024000|max_delay;500000|stimeout;2000000"
            new_cap = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
            new_cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            # Guard timeout properties if supported by OpenCV backend
            try:
                new_cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 3000)
                new_cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 2000)
            except Exception:
                pass
            if new_cap is not None and new_cap.isOpened():
                ret, candidate_frame = new_cap.read()
                if ret and candidate_frame is not None:
                    test_frame = candidate_frame
                else:
                    try:
                        new_cap.release()
                    except Exception:
                        pass
                    new_cap = None
        elif isinstance(self.source, int):
            candidates = [self.source] + [idx for idx in range(5) if idx != self.source]
            candidates = [idx for idx in candidates if not _is_excluded_camera(idx)]
            for idx in candidates:
                cand_cap, cand_frame = self._try_open_usb_index(idx)
                if cand_cap is not None and cand_frame is not None:
                    if idx != self.source:
                        print(f"[StreamManager] USB camera re-enumerated: switched index {self.source} -> {idx}")
                        self.source = idx
                    new_cap = cand_cap
                    test_frame = cand_frame
                    break
        else:
            new_cap = cv2.VideoCapture(self.source)
            try:
                new_cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            if new_cap is not None and new_cap.isOpened():
                ret, candidate_frame = new_cap.read()
                if ret and candidate_frame is not None:
                    test_frame = candidate_frame
                else:
                    try:
                        new_cap.release()
                    except Exception:
                        pass
                    new_cap = None

        if new_cap is not None and test_frame is not None:
            with self.lock:
                if self._cap_generation != gen:
                    # Watchdog intervened during connect; release and abort to prevent desync
                    try:
                        new_cap.release()
                    except Exception:
                        pass
                    return False
                self.cap = new_cap
                self.frame = test_frame
                self.last_valid_frame = test_frame
                self.last_read_ts = time.time()
                self.frame_seq += 1
                self.frame_cond.notify_all()
            self._set_status("ONLINE", "Capture connection opened successfully")
            self.reconnect_count = 0
            return True

        self._set_status("RECONNECTING", "Could not open camera stream")
        return False

    def _capture_loop(self):
        reconnect_delay = 1.0
        while self.is_running:
            with self.lock:
                cap_ref = self.cap
                is_conn = self.is_connected

            if not is_conn or cap_ref is None or not cap_ref.isOpened():
                self.reconnect_count += 1
                success = self._open_capture()
                if not success:
                    time.sleep(reconnect_delay)
                    reconnect_delay = min(reconnect_delay * 1.5, 15.0)
                    continue
                else:
                    reconnect_delay = 1.0
                    with self.lock:
                        cap_ref = self.cap

            if cap_ref is None:
                time.sleep(0.1)
                continue

            try:
                ret, new_frame = cap_ref.read()
            except Exception as e:
                ret, new_frame = False, None

            now = time.time()
            if not ret or new_frame is None:
                # If source is a video file, rewind to start so it loops seamlessly for presentation!
                if isinstance(self.source, str) and os.path.isfile(self.source) and cap_ref is not None:
                    cap_ref.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    time.sleep(0.03)
                    continue
                print(f"[StreamManager] Stream packet lost / EOF from {self.name}. Reconnecting...")
                self._set_status("RECONNECTING", "Empty frame or read error")
                time.sleep(1.0)
                continue

            with self.lock:
                self.frame = new_frame
                self.last_valid_frame = new_frame
                self.last_read_ts = now
                self.frame_seq += 1
                self.frame_cond.notify_all()
                self.fps_frame_counter += 1
                
                # Update FPS every 1.5s
                if now - self.fps_calc_ts >= 1.5:
                    self.measured_fps = round(self.fps_frame_counter / (now - self.fps_calc_ts), 1)
                    self.fps_frame_counter = 0
                    self.fps_calc_ts = now

            is_video_file = isinstance(self.source, str) and os.path.isfile(self.source)
            if is_video_file:
                target_fps = 25.0
                if cap_ref is not None:
                    prop_fps = cap_ref.get(cv2.CAP_PROP_FPS)
                    if prop_fps and 5.0 <= prop_fps <= 60.0:
                        target_fps = prop_fps
                time.sleep(1.0 / target_fps)

        with self.lock:
            old_cap = self.cap
            self.cap = None
        if old_cap is not None:
            try:
                old_cap.release()
            except Exception:
                pass

    def _watchdog_loop(self):
        """Active watchdog detecting frozen streams even if read() doesn't fail"""
        while self.is_running:
            time.sleep(1.0)
            now = time.time()
            with self.lock:
                last_ts = self.last_read_ts
                is_online = self.is_connected

            if is_online and last_ts > 0 and (now - last_ts > self.stale_timeout_sec):
                print(f"[StreamManager Watchdog] Warning: Camera stream frozen! No frame received for {now - last_ts:.1f}s")
                self._set_status("OFFLINE", f"Frame staleness exceeded {self.stale_timeout_sec}s")
                # Force reconnect safely under lock with generation increment (Defect #14 Fix)
                with self.lock:
                    self._cap_generation += 1
                    old_cap = self.cap
                    self.cap = None
                if old_cap is not None:
                    try:
                        old_cap.release()
                    except Exception:
                        pass

    def _format_output_frame(
        self,
        status: str,
        is_live: bool,
        raw_frame: Optional[np.ndarray],
        reconnect_count: int
    ) -> Tuple[bool, np.ndarray]:
        if raw_frame is not None:
            frame_out = raw_frame.copy()
        else:
            # Fallback black canvas if no frame has ever arrived
            frame_out = np.zeros((480, 640, 3), dtype=np.uint8)

        # Overlay clear status banner if disconnected
        if not is_live:
            h, w = frame_out.shape[:2]
            # Dim the background
            overlay = frame_out.copy()
            cv2.rectangle(overlay, (0, 0), (w, h), (0, 0, 0), -1)
            cv2.addWeighted(overlay, 0.55, frame_out, 0.45, 0, frame_out)

            # Prominent warning banner
            banner_color = (0, 0, 220) if status == "OFFLINE" else (0, 165, 255)
            cv2.rectangle(frame_out, (30, h // 2 - 60), (w - 30, h // 2 + 60), (20, 20, 20), -1)
            cv2.rectangle(frame_out, (30, h // 2 - 60), (w - 30, h // 2 + 60), banner_color, 2)

            title_text = "CAMERA MAT TIN HIEU (OFFLINE)" if status == "OFFLINE" else "DANG KET NOI LAI CAMERA..."
            cv2.putText(frame_out, title_text, (50, h // 2 - 15),
                        cv2.FONT_HERSHEY_DUPLEX, 0.7, (0, 255, 255), 2)
            cv2.putText(frame_out, f"Nguon: {self.source} | Luot thu: {reconnect_count}",
                        (50, h // 2 + 15), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (220, 220, 220), 1)
            cv2.putText(frame_out, "HESTA dang tu dong reconnect (Bufferless Auto-Failover)",
                        (50, h // 2 + 40), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (100, 255, 100), 1)

        return is_live, frame_out

    def read(self) -> Tuple[bool, np.ndarray]:
        """
        Returns (is_live: bool, frame: np.ndarray)
        - When camera is ONLINE: returns (True, live_frame)
        - When camera is OFFLINE / RECONNECTING: returns (False, freeze_frame_with_warning)
        """
        with self.lock:
            status = self.status
            is_live = (status == "ONLINE")
            raw_frame = self.frame if is_live else self.last_valid_frame
            reconnect_count = self.reconnect_count

        return self._format_output_frame(status, is_live, raw_frame, reconnect_count)

    def read_next(self, last_seq: int, timeout: float = 0.5) -> Tuple[bool, np.ndarray, int]:
        """Waits for a newer frame sequence than last_seq (up to timeout) to avoid busy-spinning."""
        with self.frame_cond:
            self.frame_cond.wait_for(
                lambda: self.frame_seq != last_seq or not self.is_running,
                timeout=timeout
            )
            status = self.status
            is_live = (status == "ONLINE")
            raw_frame = self.frame if is_live else self.last_valid_frame
            reconnect_count = self.reconnect_count
            seq = self.frame_seq

        live, frame_out = self._format_output_frame(status, is_live, raw_frame, reconnect_count)
        return live, frame_out, seq

    def get_health(self) -> Dict[str, Any]:
        with self.lock:
            now = time.time()
            age = round(now - self.last_read_ts, 1) if self.last_read_ts > 0 else 999.0
            return {
                "name": self.name,
                "source": str(self.source),
                "is_rtsp": self.is_rtsp,
                "status": self.status,
                "is_online": self.is_connected,
                "measured_fps": self.measured_fps,
                "last_frame_age_sec": age,
                "reconnect_count": self.reconnect_count,
                "timestamp": int(now * 1000)
            }

    def stop(self):
        with self.lock:
            self.is_running = False
            self.frame_cond.notify_all()
        if self.worker_thread and self.worker_thread.is_alive():
            self.worker_thread.join(timeout=2.0)
        if self.watchdog_thread and self.watchdog_thread.is_alive():
            self.watchdog_thread.join(timeout=1.0)
