#!/usr/bin/env python3
"""
HESTA Smart Home - Live Web Demo Server & Fall Streamer v3.0
===========================================================
Serves:
- Real-time MJPEG Video Feed with YOLOv8-Pose overlay & HUD
- REST API Telemetry metrics for Web & Mobile Dashboard
- Interactive Demo 1-Click Fall Simulator
- Automatic Snapshot Capture in ai_hesta/snapshots/
- Local Audible Alarm (via winsound on Windows)
"""

import os
import sys
import time
import json
import threading
from functools import wraps
from typing import Generator, Optional

import cv2
import numpy as np
from flask import Flask, render_template, Response, jsonify, request

# Try winsound for local PC beep
try:
    import winsound
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False

# Ensure parent directory is in sys.path
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
import config
from rtsp_stream_manager import RTSPStreamManager
from fall_detector import STATE_CONFIRMED_FALL, STATE_IMPACT, STATE_STANDING
from fall_detector_hybrid import HybridFallDetectorEngine

app = Flask(__name__)

# ==============================================================================
# SECURITY: CORS & API KEY AUTHENTICATION
# ==============================================================================


def require_edge_api_key(f):
    """Decorator: yêu cầu API key cho các endpoint nhạy cảm (khi HESTA_EDGE_API_KEY được cấu hình)."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if config.EDGE_API_KEY:
            key = request.headers.get("X-API-Key") or request.args.get("api_key")
            if key != config.EDGE_API_KEY:
                return jsonify({"error": "Unauthorized: invalid or missing X-API-Key header"}), 401
        return f(*args, **kwargs)
    return decorated


@app.after_request
def add_cors_headers(response):
    """CORS: chỉ cho phép origins được cấu hình trong HESTA_CORS_ORIGINS."""
    origin = request.headers.get("Origin", "")
    if origin in config.CORS_ORIGINS:
        response.headers["Access-Control-Allow-Origin"] = origin
    elif not origin:
        response.headers["Access-Control-Allow-Origin"] = config.CORS_ORIGINS[0] if config.CORS_ORIGINS else ""
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-API-Key"
    return response


# Global state
SNAPSHOT_DIR = os.path.join(os.path.dirname(__file__), "snapshots")
os.makedirs(SNAPSHOT_DIR, exist_ok=True)
STREAM_JPEG_QUALITY = max(30, min(85, int(os.environ.get("HESTA_STREAM_JPEG_QUALITY", "55"))))

latest_metrics = {
    "v_norm": 0.0,
    "accel_g": 1.0,
    "jerk_g_per_sec": 0.0,
    "spine_angle": 90.0,
    "ptt_sec": 0.0
}
current_state = STATE_STANDING
current_zone = "Khu Vực Camera (Toàn Cảnh)"
current_incident_type = "NONE"
is_alert_active = False
demo_override_until = 0.0
fps_val = 30.0
last_log_message = None

# Initialize Fall Engine with config values (lazy-safe: Flask server starts even if model/camera fail)
engine = None
try:
    engine = HybridFallDetectorEngine(
        model_path=config.YOLO_MODEL_PATH,
        mqtt_host=config.MQTT_HOST,
        mqtt_port=config.MQTT_PORT,
        device_id=config.DEVICE_ID,
        enable_mqtt=True
    )
except Exception as _init_err:
    print(f"[HESTA] CRITICAL: HybridFallDetectorEngine init failed: {_init_err}. Server will start in degraded mode.")

# Initialize Stream Manager (RTSP or Webcam based on config.py)
SAMPLE_VIDEOS = {
    "webcam": {
        "id": "webcam",
        "name": "Webcam USB UGREEN 4K (Camera Ngoài - Live)",
        "source": config.WEBCAM_INDEX,
        "type": "LIVE"
    },
    "urfd_fall_01": {
        "id": "urfd_fall_01",
        "name": "URFD Fall-01 (Ngã đứng đập sàn)",
        "source": os.path.join(os.path.dirname(__file__), "eval", "data", "urfd_rgb", "fall-01.mp4"),
        "type": "FALL"
    },
    "urfd_fall_03": {
        "id": "urfd_fall_03",
        "name": "URFD Fall-03 (Ngã ngửa va đập mạnh)",
        "source": os.path.join(os.path.dirname(__file__), "eval", "data", "urfd_rgb", "fall-03.mp4"),
        "type": "FALL"
    },
    "urfd_fall_07": {
        "id": "urfd_fall_07",
        "name": "URFD Fall-07 (Ngã trượt chân đập hông)",
        "source": os.path.join(os.path.dirname(__file__), "eval", "data", "urfd_rgb", "fall-07.mp4"),
        "type": "FALL"
    },
    "gmdcsa_fall": {
        "id": "gmdcsa_fall",
        "name": "GMDCSA24 (Ngã từ ghế xuống sàn)",
        "source": os.path.join(os.path.dirname(__file__), "eval", "data_public", "gmdcsa24", "subject1", "fall", "02.mp4"),
        "type": "FALL"
    },
    "fallvision_bed": {
        "id": "fallvision_bed",
        "name": "FallVision (Ngã từ giường bệnh)",
        "source": os.path.join(os.path.dirname(__file__), "eval", "data_public", "fallvision_sample", "fall_bed", "B_N_149_resized.mp4"),
        "type": "FALL"
    },
    "urfd_adl_walk": {
        "id": "urfd_adl_walk",
        "name": "URFD ADL-01 (Đi lại sinh hoạt an toàn)",
        "source": os.path.join(os.path.dirname(__file__), "eval", "data", "urfd_rgb", "adl-01.mp4"),
        "type": "ADL"
    },
    "urfd_adl_bend": {
        "id": "urfd_adl_bend",
        "name": "URFD ADL-25 (Cúi người nhặt đồ an toàn)",
        "source": os.path.join(os.path.dirname(__file__), "eval", "data", "urfd_rgb", "adl-25.mp4"),
        "type": "ADL"
    }
}
current_video_id = "webcam"

# Thread lock for global mutable state shared between Flask request threads and inference thread
state_lock = threading.Lock()

active_source = config.RTSP_URL if config.CAMERA_MODE == "IP_CAMERA" else config.WEBCAM_INDEX
source_label = "Camera IP RTSP" if config.CAMERA_MODE == "IP_CAMERA" else f"Webcam USB UGREEN 4K (Camera {active_source})"
print(f"[HESTA AppServer] Khởi động nguồn video: {source_label} ({active_source})")

def on_stream_health(health_info):
    if engine is not None:
        engine.publish_camera_health(health_info)

stream_manager = None
try:
    stream_manager = RTSPStreamManager(
        source=active_source,
        name="HestaCamera",
        health_callback=on_stream_health
    ).start()
except Exception as _stream_err:
    print(f"[HESTA] WARNING: Stream init failed: {_stream_err}. Video feed unavailable.")

def play_audio_siren():
    """Plays audible beep on Windows without blocking video loop"""
    if HAS_WINSOUND:
        try:
            for _ in range(3):
                winsound.Beep(1200, 250)
                winsound.Beep(800, 250)
        except Exception:
            pass

class VideoInferencePipeline:
    """
    Dedicated single-producer inference thread (Defect #19 Fix).
    Ensures YOLOv8 inference runs exactly once per frame regardless of client count,
    preventing GPU/CPU thread contention, frame drops, and duplicate snapshots.
    """
    def __init__(self, eng: Optional[HybridFallDetectorEngine], stream_mgr: Optional[RTSPStreamManager]):
        self.engine = eng
        self.stream_mgr = stream_mgr
        self.lock = state_lock
        self.latest_jpeg: Optional[bytes] = None
        self.viewers = 0
        self.is_running = False
        self.frame_seq = 0
        self.frame_cond = threading.Condition(self.lock)
        self.thread: Optional[threading.Thread] = None

    def start(self) -> "VideoInferencePipeline":
        self.is_running = True
        self.thread = threading.Thread(target=self._loop, name="InferenceWorker", daemon=True)
        self.thread.start()
        print("[HESTA AppServer] Started single-producer VideoInferencePipeline worker thread")
        return self

    def _loop(self):
        global latest_metrics, current_state, current_zone, current_incident_type, is_alert_active, demo_override_until, fps_val, last_log_message
        prev_time = time.time()
        snapshot_saved = False
        last_cam_seq = -1

        while self.is_running:
            if self.stream_mgr is None:
                time.sleep(0.1)
                continue

            is_live, frame, new_seq = self.stream_mgr.read_next(last_cam_seq, timeout=0.5)
            if frame is None:
                time.sleep(0.02)
                continue
            if new_seq == last_cam_seq and is_live:
                continue
            last_cam_seq = new_seq

            now = time.time()
            with self.lock:
                is_demo_active = now < demo_override_until

            if is_live and self.engine is not None:
                processed_frame, status_info = self.engine.process_frame(frame)
                with self.lock:
                    if not is_demo_active:
                        latest_metrics = {
                            "v_norm": status_info.get("v_norm", 0.0),
                            "accel_g": status_info.get("accel_g", 1.0),
                            "jerk_g_per_sec": status_info.get("jerk", 0.0),
                            "spine_angle": status_info.get("spine_angle", 90.0),
                            "ptt_sec": status_info.get("ptt_sec", 0.0)
                        }
                        current_state = self.engine.current_state
                        current_zone = status_info.get("zone", "Toàn Cảnh Camera (Omnipresent)")
                        if status_info.get("incident_type") and status_info["incident_type"] != "NONE":
                            current_incident_type = status_info["incident_type"]
                        elif self.engine.current_state == STATE_STANDING:
                            is_alert_active = False
                            current_incident_type = "NONE"
            else:
                processed_frame = frame
                with self.lock:
                    if not is_demo_active:
                        status_str = self.stream_mgr.status if self.stream_mgr else "OFFLINE"
                        current_state = f"CAMERA_{status_str}"
                        status_info = {"zone": "OFFLINE"}
                        is_alert_active = False
                        current_incident_type = "NONE"

            # Calculate smoothed end-to-end AI pipeline FPS
            curr_time = time.time()
            inst_fps = 1.0 / max(curr_time - prev_time, 0.001)
            fps_val = inst_fps if fps_val <= 0 else (0.8 * fps_val + 0.2 * inst_fps)
            prev_time = curr_time

            # Check alert state (never latch live AI alert when stream is offline/reconnecting)
            engine_has_fall = (
                is_live
                and self.engine is not None
                and self.engine.current_state == STATE_CONFIRMED_FALL
            )
            if engine_has_fall or is_demo_active:
                with self.lock:
                    is_alert_active = True
                if not snapshot_saved:
                    snapshot_path = os.path.join(SNAPSHOT_DIR, f"fall_{int(time.time())}.jpg")
                    cv2.imwrite(snapshot_path, processed_frame)
                    with self.lock:
                        last_log_message = f"Đã lưu ảnh bằng chứng cứu hộ: {snapshot_path}"
                    snapshot_saved = True
                    threading.Thread(target=play_audio_siren, daemon=True).start()
            else:
                snapshot_saved = False

            self.publish_preview(processed_frame)

    def publish_preview(self, processed_frame):
        # Inference and SOS snapshots run even when the web relay is disconnected.
        with self.frame_cond:
            if not self.viewers:
                return
        # Encode single shared JPEG buffer for all connected web clients
        # Lower default quality reduces WAN tunnel bitrate while keeping overlay readable
        ret, buffer = cv2.imencode('.jpg', processed_frame, [int(cv2.IMWRITE_JPEG_QUALITY), STREAM_JPEG_QUALITY])
        if ret:
            with self.frame_cond:
                if self.viewers:
                    self.latest_jpeg = buffer.tobytes()
                    self.frame_seq += 1
                    self.frame_cond.notify_all()

pipeline = VideoInferencePipeline(engine, stream_manager).start()

def generate_video_stream() -> Generator[bytes, None, None]:
    with pipeline.frame_cond:
        pipeline.viewers += 1
        last_seq = pipeline.frame_seq
    try:
        while True:
            with pipeline.frame_cond:
                if not pipeline.frame_cond.wait_for(lambda: pipeline.frame_seq != last_seq, timeout=0.5):
                    continue
                frame_bytes = pipeline.latest_jpeg
                last_seq = pipeline.frame_seq
            if frame_bytes is not None:
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + frame_bytes + b'\r\n')
    finally:
        with pipeline.frame_cond:
            pipeline.viewers -= 1
            if not pipeline.viewers:
                pipeline.latest_jpeg = None


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/video_feed')
def video_feed():
    resp = Response(generate_video_stream(),
                    mimetype='multipart/x-mixed-replace; boundary=frame')
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['X-Accel-Buffering'] = 'no'
    return resp


@app.route('/api/status')
def api_status():
    global last_log_message
    with state_lock:
        msg = last_log_message
        last_log_message = None
        health = stream_manager.get_health() if stream_manager else {"status": "OFFLINE"}
        inc_type = current_incident_type if current_incident_type != "NONE" else ("ACCIDENTAL_FALL" if is_alert_active else "NONE")
        return jsonify({
            "state": current_state,
            "zone": current_zone,
            "safe_zone": current_zone,
            "incident_type": inc_type,
            "metrics": latest_metrics,
            "alert": is_alert_active,
            "fps": round(fps_val, 1),
            "camera_fps": stream_manager.measured_fps if stream_manager else 0.0,
            "camera_health": health,
            "is_camera_online": stream_manager.is_connected if stream_manager else False,
            "new_log": msg
        })


@app.route('/api/trigger_demo_fall', methods=['POST', 'OPTIONS'])
@require_edge_api_key
def trigger_demo_fall():
    if request.method == 'OPTIONS':
        return jsonify({"status": "ok"}), 200
    global is_alert_active, current_state, current_incident_type, latest_metrics, demo_override_until
    metrics_fake = {
        "v_norm": 2.14,
        "accel_g": 3.8,
        "jerk_g_per_sec": 62.4,
        "spine_angle": 12.5,
        "ptt_sec": 0.65
    }
    with pipeline.lock:
        demo_override_until = time.time() + 60.0
        is_alert_active = True
        current_state = STATE_CONFIRMED_FALL
        if engine is not None:
            engine.current_state = STATE_CONFIRMED_FALL
        current_incident_type = "ACCIDENTAL_FALL"
        latest_metrics = metrics_fake

    # Send simulated MQTT event
    if engine is not None:
        engine.publish_event("FALL_DETECTED", "ACCIDENTAL_FALL", 0.98, metrics_fake, None)
    threading.Thread(target=play_audio_siren, daemon=True).start()
    return jsonify({"success": True, "status": "ok", "message": "Demo fall triggered successfully"})


@app.route('/api/dismiss', methods=['POST', 'OPTIONS'])
@require_edge_api_key
def api_dismiss():
    if request.method == 'OPTIONS':
        return jsonify({"status": "ok"}), 200
    global is_alert_active, current_state, current_incident_type, demo_override_until
    with pipeline.lock:
        demo_override_until = 0.0
        is_alert_active = False
        if engine is not None:
            engine.dismiss()
        current_state = STATE_STANDING
        current_incident_type = "NONE"
    if engine is not None and engine.enable_mqtt and engine.mqtt_client:
        try:
            engine.mqtt_client.publish(config.MQTT_TOPIC_SIREN_CMD, json.dumps({"command": "STOP"}), qos=1)
        except Exception:
            pass
    return jsonify({"success": True, "status": "ok", "message": "Alert dismissed"})


@app.route('/api/video/list', methods=['GET'])
def api_video_list():
    global current_video_id
    items = []
    for vid, info in SAMPLE_VIDEOS.items():
        items.append({
            "id": vid,
            "name": info["name"],
            "type": info["type"],
            "active": (vid == current_video_id)
        })
    return jsonify({"success": True, "videos": items, "active_id": current_video_id})


@app.route('/api/video/select', methods=['POST', 'OPTIONS'])
def api_video_select():
    if request.method == 'OPTIONS':
        return jsonify({"status": "ok"}), 200
    global current_video_id, source_label, current_state, current_incident_type, is_alert_active, demo_override_until
    data = request.get_json(silent=True) or {}
    video_id = data.get("video_id")
    if video_id not in SAMPLE_VIDEOS:
        return jsonify({"success": False, "error": "Invalid video_id"}), 400

    info = SAMPLE_VIDEOS[video_id]
    target_source = info["source"]
    source_label = info["name"]
    current_video_id = video_id

    # Reset engine and alert state
    with pipeline.lock:
        demo_override_until = 0.0
        is_alert_active = False
        if engine is not None:
            engine.reset()
            engine.current_state = STATE_STANDING
        current_state = STATE_STANDING
        current_incident_type = "NONE"

    if stream_manager is not None:
        stream_manager.switch_source(target_source)
    return jsonify({
        "success": True,
        "active_id": video_id,
        "name": info["name"],
        "message": f"Switched stream source to {info['name']}"
    })


def run_server():
    print("\n" + "="*70)
    print(" HESTA AI FALL DETECTION - LIVE WEB DASHBOARD SERVER")
    print(" Listening on http://localhost:5000")
    print(" Open http://localhost:5000 in your browser for client presentation!")
    print("="*70 + "\n")
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)


if __name__ == '__main__':
    run_server()
