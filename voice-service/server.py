"""
HESTA Voice Service — HTTP Server (FastAPI)
Expose voice pipeline via REST API cho frontend web.

Endpoint:
  POST /api/voice/process  →  nhận text command + homeId, trả kết quả pipeline

Chạy: uvicorn server:app --host 0.0.0.0 --port 8001
Hoặc: python server.py
"""

import asyncio
import base64
import io
import logging
import os
import threading
import time
import urllib.parse
import wave
from contextlib import asynccontextmanager
from pathlib import Path

from typing import Any

import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel

from app.tts_manager import clean_tts_text, detect_audio_mime, tts_manager


# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("voice-server")

# Load environment
load_dotenv()


def _configure_tts_engine() -> None:
    """Chọn engine TTS: biến môi trường TTS_PRIMARY_ENGINE > voice_config.yaml (tts.primary_engine).
    tts_manager được tạo lúc import (trước load_dotenv) nên phải đặt lại ở đây."""
    engine = os.environ.get("TTS_PRIMARY_ENGINE", "").strip()
    if not engine:
        try:
            import yaml
            with open(Path(__file__).parent / "config" / "voice_config.yaml", encoding="utf-8") as f:
                engine = str(((yaml.safe_load(f) or {}).get("tts") or {}).get("primary_engine") or "").strip()
        except Exception as e:  # config lỗi không được làm sập server
            logger.debug("Không đọc được tts.primary_engine: %s", e)
    if engine:
        tts_manager.primary_engine = engine.lower()
    logger.info("TTS engine: %s", tts_manager.primary_engine)


_configure_tts_engine()

# --- Global pipeline & local Edge STT instances ---
_pipeline = None
_web_stt = None
_web_stt_lock = threading.Lock()


def _get_pipeline():
    """Lazy-init pipeline."""
    global _pipeline
    if _pipeline is None:
        from app.pipeline import VoicePipeline
        config_path = Path("config/voice_config.yaml")
        logger.info("Khởi tạo Voice Pipeline từ %s ...", config_path)
        _pipeline = VoicePipeline.from_config(config_path=config_path)
        _pipeline.start()
        logger.info("✅ Voice Pipeline sẵn sàng (HTTP mode)")
    return _pipeline


def _get_web_stt():
    """Lazy-init local STT (Sherpa-ONNX Zipformer VI INT8 theo mục edge.command_stt trong voice_config.yaml)."""
    global _web_stt
    if _web_stt is not None and _web_stt.is_loaded:
        return _web_stt
    with _web_stt_lock:
        if _web_stt is not None and _web_stt.is_loaded:
            return _web_stt
        import yaml
        from app.edge_runner import build_configs
        from app.stt import SpeechToText

        cfg_path = Path(__file__).parent / "config" / "voice_config.yaml"
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        cfgs = build_configs(raw)
        stt = SpeechToText(cfgs["command_stt"])
        stt.load_model()
        _web_stt = stt
        logger.info("✅ Local Web STT sẵn sàng (engine=%s)", stt.config.engine)
        return _web_stt


def _decode_wav_bytes_to_16k(audio_bytes: bytes) -> np.ndarray:
    """Giải mã WAV PCM (mono/stereo, bất kỳ sample rate) về mảng int16 16kHz mono."""
    if not audio_bytes:
        return np.zeros(0, dtype=np.int16)
    with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sr = wf.getframerate()
        raw_frames = wf.readframes(wf.getnframes())

    if sampwidth != 2:
        raise ValueError(f"Chỉ hỗ trợ WAV 16-bit PCM (nhận {sampwidth * 8}-bit)")
    pcm = np.frombuffer(raw_frames, dtype=np.int16)
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1).astype(np.int16)
    if sr != 16000 and pcm.size > 0:
        target_len = max(1, int(round(pcm.size * 16000 / sr)))
        x_old = np.linspace(0.0, 1.0, pcm.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
        pcm = np.interp(x_new, x_old, pcm.astype(np.float32)).astype(np.int16)
    return pcm


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup/shutdown lifecycle."""
    pipeline = _get_pipeline()

    # 1. Nạp danh sách phòng, thiết bị và kịch bản thực tế từ Backend đồng bộ ngay khi khởi động
    try:
        if pipeline and pipeline.device_directory:
            pipeline.device_directory.refresh(home_id=pipeline.home_id)
            logger.info("✅ Initial device directory refreshed on startup")
        if pipeline and getattr(pipeline, "scene_directory", None):
            pipeline.scene_directory.refresh(home_id=pipeline.home_id)
            logger.info("✅ Initial scene directory refreshed on startup")
    except Exception as e:
        logger.warning("Could not do initial directory refresh: %s", e)

    # 2. Nạp sẵn model STT cục bộ (Sherpa-ONNX Zipformer VI INT8, ~73MB) để lệnh Web đầu tiên phản hồi tức thì
    try:
        await asyncio.to_thread(_get_web_stt)
    except Exception as e:
        logger.warning("Local Web STT chưa nạp sẵn lúc khởi động (sẽ thử lại khi nhận audio): %s", e)

    # 3. Nạp toàn bộ file giọng nói có sẵn từ disk cache và assets vào RAM (0ms latency, 0 network calls)
    try:
        tts_manager.preload_disk_cache()
    except Exception as e:
        logger.debug("Could not preload disk cache on startup: %s", e)

    # Pre-warm kết nối HTTP Keep-Alive tới Backend & Database pool (chống khựng lệnh đầu tiên)
    try:
        if pipeline and hasattr(pipeline, "dispatcher") and pipeline.dispatcher:
            client = pipeline.dispatcher._get_client()
            client.get(
                "/internal/devices",
                headers={"X-Internal-Api-Key": pipeline.dispatcher._get_api_key()},
                timeout=1.5,
            )
            logger.info("✅ Pre-warmed connection to Backend & Database pool")
    except Exception as e:
        logger.debug("Backend pre-ping warning: %s", e)

    yield
    global _pipeline, _web_stt
    if _web_stt:
        _web_stt.unload_model()
        _web_stt = None
    if _pipeline:
        _pipeline.stop()
        _pipeline = None
        logger.info("Voice Pipeline stopped.")


app = FastAPI(
    title="HESTA Voice Service",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS — cho phép frontend gọi trực tiếp (hỗ trợ localhost, LAN IP và Public VPS domain)
cors_kwargs: dict[str, Any] = {
    "allow_methods": ["*"],
    "allow_headers": ["*"],
    "allow_credentials": True,
    "allow_origin_regex": r"^https?://.*$",
}
try:
    # Hỗ trợ Chrome Private Network Access (PNA): gọi từ Public HTTPS domain (hesta.homes) -> Private LAN IP
    app.add_middleware(CORSMiddleware, allow_private_network=True, **cors_kwargs)
except TypeError:
    app.add_middleware(CORSMiddleware, **cors_kwargs)

# --- Giọng chủ nhà (bật/tắt xác thực, thu mẫu bằng mic Pi) quản lý từ web ---
from app.speaker_api import build_router as _build_speaker_router  # noqa: E402

app.include_router(_build_speaker_router(get_stt=lambda: _get_web_stt()))

# --- API Key bảo vệ endpoint (nếu cần bảo vệ client ngoài, để trống = mở cho frontend web) ---
VOICE_API_KEY = os.environ.get("VOICE_API_KEY", "")


def _verify_api_key(x_api_key: str | None):
    """Kiểm tra API key từ header nếu VOICE_API_KEY được chỉ định."""
    if not VOICE_API_KEY:
        return  # Không cấu hình key cho client → cho phép gọi (Web / local frontend)
    if x_api_key != VOICE_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid API key")


# --- Request / Response models ---
class VoiceCommandRequest(BaseModel):
    text: str
    homeId: str = ""
    userId: str = ""
    # true khi text đến từ STT offline (edge/Whisper): cho phép "bắt dính" câu nghe sai vào lệnh hợp lệ
    fuzzySnap: bool = False
    # Tên giọng chủ nhà đã xác thực (edge gửi) → áp phân quyền của giọng đó (data/voice_access.json)
    speaker: str = ""


class VoiceCommandResponse(BaseModel):
    success: bool
    message: str
    transcript: str = ""
    action: str | None = None
    room: str | None = None
    deviceType: str | None = None
    errorCode: str | None = None
    status: str | None = None
    totalDurationMs: float = 0.0
    stepDurations: dict[str, float] = {}
    audioUrl: str | None = None
    audioData: str | None = None
    subCommands: list[dict[str, Any]] = []
    needsFollowUp: bool = False


class WarmupRoomRequest(BaseModel):
    room: str
    devices: list[str] | None = None


class HealthResponse(BaseModel):
    status: str
    pipelineReady: bool
    sttReady: bool = False
    sttEngine: str = ""
    tts: dict[str, Any] = {}


# --- Endpoints ---
@app.get("/health", response_model=HealthResponse)
async def health_check():
    """Health check endpoint."""
    return HealthResponse(
        status="ok",
        pipelineReady=_pipeline is not None,
        sttReady=_web_stt is not None and _web_stt.is_loaded,
        sttEngine=(_web_stt.config.engine if _web_stt is not None else ""),
        tts=tts_manager.get_engine_status(),
    )


@app.post("/api/voice/warmup-room")
async def warmup_room_endpoint(request: WarmupRoomRequest):
    """Kích hoạt pre-warm âm thanh ngầm cho phòng mới được tạo từ Web / DB."""
    room_name = request.room.strip()
    if not room_name:
        raise HTTPException(status_code=400, detail="Room name is empty")

    tts_manager.warmup_room(room_name, request.devices)
    return {
        "status": "accepted",
        "message": f"Pre-warming scheduled for room: '{room_name}'",
    }


@app.get("/api/voice/tts")
async def get_voice_tts(
    text: str,
    voice: str = "vi-VN-HoaiMyNeural",
):
    """
    Phát âm thanh tiếng Việt chất lượng cao (Neural TTS) có caching siêu tốc (< 5ms).
    """
    clean_text = clean_tts_text(text)
    if not clean_text:
        raise HTTPException(status_code=400, detail="Text is empty")

    try:
        audio_bytes = await tts_manager.synthesize(
            clean_text,
            voice,
            timeout_sec=2.2,
            fast_mode=True,
        )
        if not audio_bytes:
            audio_bytes = tts_manager.get_fallback_cached_audio(message=clean_text, voice=voice) or b""
        if not audio_bytes:
            raise HTTPException(status_code=503, detail="TTS tạm thời không khả dụng")
        mime = detect_audio_mime(audio_bytes)
        return Response(
            content=audio_bytes,
            media_type=mime,
            headers={"Cache-Control": "public, max-age=86400"},
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("TTS generation error: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/voice/suggestions")
async def get_voice_suggestions(
    homeId: str = "",
    limit: int = 6,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    """Trả về danh sách lệnh mẫu động theo phòng, thiết bị và kịch bản thực tế của ngôi nhà."""
    _verify_api_key(x_api_key)
    pipeline = _get_pipeline()
    safe_limit = max(1, min(10, limit))
    suggestions = await asyncio.to_thread(pipeline.get_dynamic_suggestions, home_id=homeId, limit=safe_limit)
    return {"suggestions": suggestions}


async def _build_voice_response(result) -> VoiceCommandResponse:
    """Đóng gói PipelineResult + tổng hợp giọng nói Base64 inline (< 5ms nếu trúng cache)."""
    audio_url = None
    audio_data = None
    if result.message:
        clean_msg = clean_tts_text(result.message)

        # 1. Kiểm tra nhanh trong cache (RAM/Disk/Bundled) -> < 2ms
        cached_bytes = tts_manager.get_cached_audio(clean_msg)
        if cached_bytes:
            mime = detect_audio_mime(cached_bytes)
            audio_data = f"data:{mime};base64,{base64.b64encode(cached_bytes).decode('ascii')}"
            audio_url = f"/api/voice/tts?text={urllib.parse.quote(clean_msg)}"
        else:
            # 2. Nếu là lệnh kép (>= 2 lệnh con), ghép trực tiếp các file MP3 từ RAM cache (< 1ms)
            synthesized_bytes = b""
            try:
                sub_results = getattr(result, "sub_results", []) or []
                if len(sub_results) >= 2:
                    sub_msgs = [s.message for s in sub_results if getattr(s, "message", None)]
                    synthesized_bytes = await tts_manager.synthesize_compound(
                        sub_msgs,
                        clean_msg,
                        timeout_sec=2.0,
                    )
                else:
                    synthesized_bytes = await tts_manager.synthesize(
                        clean_msg,
                        timeout_sec=2.0,
                        fast_mode=True,
                    )
            except Exception as e:
                logger.debug("Inline TTS synthesize skipped/timeout: %s", e)

            if not synthesized_bytes:
                fallback_bytes = tts_manager.get_fallback_cached_audio(
                    error_code=getattr(result, "error_code", None),
                    message=clean_msg,
                )
                if fallback_bytes:
                    synthesized_bytes = fallback_bytes

            if synthesized_bytes:
                mime = detect_audio_mime(synthesized_bytes)
                audio_data = f"data:{mime};base64,{base64.b64encode(synthesized_bytes).decode('ascii')}"
                audio_url = f"/api/voice/tts?text={urllib.parse.quote(clean_msg)}"

    sub_commands_data = []
    for sub in getattr(result, "sub_results", []):
        sub_commands_data.append({
            "message": sub.message,
            "success": sub.success,
            "action": sub.intent.action if sub.intent else None,
            "room": sub.intent.room if sub.intent else None,
            "deviceType": sub.intent.device_type if sub.intent else None,
            "errorCode": getattr(sub, "error_code", None),
            "status": getattr(sub, "status", None),
        })

    return VoiceCommandResponse(
        success=result.success,
        message=result.message,
        transcript=result.transcript,
        action=result.intent.action if result.intent else None,
        room=result.intent.room if result.intent else None,
        deviceType=result.intent.device_type if result.intent else None,
        errorCode=getattr(result, "error_code", None),
        status=getattr(result, "status", None),
        totalDurationMs=result.total_duration_ms,
        stepDurations=result.step_durations,
        audioUrl=audio_url,
        audioData=audio_data,
        subCommands=sub_commands_data,
        needsFollowUp=bool(getattr(result, "needs_follow_up", False)),
    )


@app.post("/api/voice/process", response_model=VoiceCommandResponse)
async def process_voice_command(
    request: VoiceCommandRequest,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
    x_user_id: str | None = Header(None, alias="X-User-Id"),
):
    """
    Xử lý lệnh voice dạng text (dùng cho nút lệnh nhanh, edge_runner và dự phòng Web Speech API).
    """
    _verify_api_key(x_api_key)

    pipeline = _get_pipeline()

    text = request.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text command is empty")

    req_home_id = request.homeId or pipeline.home_id or os.environ.get("HESTA_HOME_ID", "")
    user_id = request.userId or (x_user_id or "") or os.environ.get("HESTA_USER_ID", "")

    logger.info("Processing command: '%s' (homeId=%s, userId=%s, speaker=%s)", text, req_home_id,
                user_id or "anonymous", request.speaker or "-")

    try:
        # Chạy pipeline đồng bộ trong worker thread để không bao giờ block event loop (Camera MJPEG / /health)
        result = await asyncio.to_thread(
            pipeline.process_text,
            text,
            user_id=user_id,
            home_id=req_home_id,
            snap=request.fuzzySnap,
            speaker=request.speaker.strip(),
        )
    except Exception as e:
        logger.exception("Pipeline error")
        raise HTTPException(status_code=500, detail=str(e))

    return await _build_voice_response(result)


@app.post("/api/voice/process-audio", response_model=VoiceCommandResponse)
async def process_voice_audio(
    request: Request,
    homeId: str = "",
    userId: str = "",
    x_api_key: str | None = Header(None, alias="X-API-Key"),
    x_user_id: str | None = Header(None, alias="X-User-Id"),
):
    """
    Xử lý lệnh voice trực tiếp từ luồng WAV 16kHz PCM do trình duyệt ghi âm (100% Local Edge AI STT:
    Sherpa-ONNX Zipformer VI INT8 — không gọi Google Web Speech API).
    """
    _verify_api_key(x_api_key)
    audio_bytes = await request.body()
    if not audio_bytes or len(audio_bytes) < 64:
        raise HTTPException(status_code=400, detail="Audio payload is empty or too short")
    if len(audio_bytes) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Audio payload exceeds 15MB limit")

    pipeline = _get_pipeline()
    req_home_id = homeId or pipeline.home_id
    eff_user_id = userId or (x_user_id or "")

    def _run_local_stt_and_pipeline():
        t_total = time.perf_counter()
        pcm = _decode_wav_bytes_to_16k(audio_bytes)
        stt = _get_web_stt()
        with _web_stt_lock:
            stt_res = stt.transcribe(pcm)
        transcript = (stt_res.text or "").strip()
        logger.info(
            "Web Audio STT (%s, %.0fms): '%s' (homeId=%s, userId=%s)",
            stt.config.engine,
            stt_res.duration_ms,
            transcript,
            req_home_id,
            eff_user_id or "anonymous",
        )
        if not transcript:
            from app.pipeline import PipelineResult
            return PipelineResult(
                success=False,
                message="Không nghe rõ giọng nói. Bạn vui lòng bấm mic và nói lại nhé.",
                transcript="",
                error_code="NO_SPEECH",
                status="FAILED",
                total_duration_ms=round((time.perf_counter() - t_total) * 1000, 1),
                step_durations={"stt_ms": stt_res.duration_ms},
            )
        res = pipeline.process_text(
            transcript,
            user_id=eff_user_id,
            home_id=req_home_id,
            snap=True,
        )
        res.step_durations = dict(res.step_durations or {})
        res.step_durations["stt_ms"] = stt_res.duration_ms
        res.total_duration_ms = round((time.perf_counter() - t_total) * 1000, 1)
        return res

    try:
        result = await asyncio.to_thread(_run_local_stt_and_pipeline)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError as e:
        logger.error("Local STT model missing: %s", e)
        raise HTTPException(status_code=503, detail=f"Model STT cục bộ chưa sẵn sàng: {e}")
    except Exception as e:
        logger.exception("Process audio pipeline error")
        raise HTTPException(status_code=500, detail=str(e))

    return await _build_voice_response(result)


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("VOICE_SERVER_PORT", 8001))
    logger.info("Starting Voice HTTP Server on port %d ...", port)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
