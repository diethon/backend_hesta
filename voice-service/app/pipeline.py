"""
HESTA Voice Service — Pipeline Orchestrator (Mục 2.1)
Ghép nối toàn bộ pipeline: Audio Gate → STT → Device Resolution → Intent → Dispatch

Luồng single-turn:
  Audio buffer → STT → extract intent → resolve devices → dispatch

Luồng multi-turn:
  Câu thiếu thông tin → fill từ dialogue_state → resolve → dispatch
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from dotenv import load_dotenv

from app.audio_gate import AudioGate, AudioGateConfig
from app.stt import SpeechToText, STTConfig, STTResult
from app.device_directory import DeviceDirectory, DeviceDirectoryConfig
from app.scene_directory import SceneDirectory, SceneDirectoryConfig
from app.intent import IntentMapper, IntentConfig, IntentResult
from app.dispatcher import Dispatcher, DispatchConfig, DispatchBatchResult, DispatchResult, SceneDispatchResult
from app import voice_access
from app.dialogue_state import DialogueState
from app.splitter import split_compound_command, combine_command_messages
from app.text_normalize import polish_transcript, strip_vietnamese_tones
from app.timer_manager import VoiceTimerManager, format_duration_vi
from app.command_snap import CommandSnapper
from app.name_resolver import name_first_intent

# Lỗi có thể do STT nghe sai → thử "bắt dính" vào câu lệnh hợp lệ gần nhất (chỉ khi snap=True)
_SNAP_RETRY_ERRORS = {None, "INTENT_NOT_FOUND", "DEVICE_NOT_FOUND", "DEVICE_TYPE_UNKNOWN",
                      "DISAMBIGUATION_REQUIRED", "SCENE_NOT_FOUND"}

logger = logging.getLogger(__name__)

# Từ đệm được phép đứng cạnh tên phòng khi người dùng trả lời câu hỏi "phòng nào?" (đã bỏ dấu)
_ROOM_ANSWER_FILLERS = frozenset(
    "o cai ay day kia nay nhe nha nhá di a ạ la thi cho toi em minh phong ben trong khu vuc do vay chu nhe".split()
)

# Từ khóa nhận diện lệnh điều khiển toàn bộ thiết bị / cả nhà (word-boundary để tránh match nhầm chuỗi con)
_ALL_KEYWORDS_RE = re.compile(
    r"\b(?:tất cả|tat ca|toàn bộ|toan bo|cả nhà|ca nha|hết|het|các|cac|mọi|moi|trong nhà|trong nha)\b",
    re.IGNORECASE,
)

# Bản dịch device_type → tiếng Việt để hiển thị lỗi cho người dùng
DEVICE_TYPE_VI = {
    "light": "đèn",
    "fan": "quạt",
    "air_conditioner": "điều hòa",
    "door_lock": "khóa cửa",
    "curtain": "rèm",
    "water_heater": "bình nóng lạnh",
    "gate": "cổng",
    "water_pump": "máy bơm nước",
    "led_rgb": "đèn RGB",
    "socket": "ổ cắm",
    "tv": "tivi",
    "computer": "máy tính",
    "scene": "kịch bản",
    "all": "thiết bị",
}


@dataclass
class PipelineResult:
    """Kết quả xử lý 1 lệnh voice."""
    success: bool
    message: str                        # Thông báo cho người dùng (tiếng Việt)
    transcript: str = ""                # Transcript từ STT
    intent: IntentResult | None = None
    dispatch_result: DispatchBatchResult | None = None
    total_duration_ms: float = 0.0
    step_durations: dict[str, float] = field(default_factory=dict)
    error: str = ""
    error_code: str | None = None
    status: str = "SUCCESS"
    sub_results: list[PipelineResult] = field(default_factory=list)
    needs_follow_up: bool = False


class VoicePipeline:
    """
    Orchestrator chính — ghép nối toàn bộ pipeline voice control.

    Sử dụng:
        pipeline = VoicePipeline.from_config("config/voice_config.yaml")
        pipeline.start()

        # Xử lý 1 lệnh (audio đã ghi xong)
        result = pipeline.process_audio(audio_array)

        pipeline.stop()
    """

    def __init__(
        self,
        audio_gate: AudioGate,
        stt: SpeechToText,
        device_directory: DeviceDirectory,
        intent_mapper: IntentMapper,
        dispatcher: Dispatcher,
        dialogue_state: DialogueState,
        home_id: str = "",
        scene_directory: SceneDirectory | None = None,
    ):
        self.audio_gate = audio_gate
        self.stt = stt
        self.device_directory = device_directory
        self.scene_directory = scene_directory
        self.intent_mapper = intent_mapper
        self.dispatcher = dispatcher
        self.dialogue_state = dialogue_state
        self.home_id = home_id
        self.timer_manager = VoiceTimerManager()
        self.command_snapper = CommandSnapper()
        # Phân quyền theo giọng (data/voice_access.json); test có thể thay bằng store riêng
        self.voice_access = voice_access.default_store()

    # ---- phân quyền theo giọng nói ----
    def _voice_level(self, dev: Any) -> str:
        return voice_access.level_for_current(dev.device_id, getattr(dev, "room_id", ""), store=self.voice_access)

    def _voice_denied_result(self, text: str, intent: Any, t_start: float, step_durations: dict[str, float],
                             what: str, verb: str = "điều khiển") -> PipelineResult:
        speaker = voice_access.current_speaker.get() or ""
        who = f"Giọng của {speaker}" if speaker else "Bạn"
        return PipelineResult(
            success=False,
            message=f"{who} không có quyền {verb} {what}.",
            transcript=text,
            intent=intent,
            error_code="ACCESS_DENIED",
            status="ACCESS_DENIED",
            total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
            step_durations=step_durations,
        )

    def _voice_viewable(self, devs: list) -> list:
        return [d for d in devs if voice_access.at_least(self._voice_level(d), "VIEW")]

    def _voice_scene_allowed(self, scene: Any, home_id: str) -> bool:
        """Giọng chạy được kịch bản khi có quyền CONTROL với mọi thiết bị trong kịch bản."""
        if not voice_access.current_speaker.get():
            return True
        ids = [str(a.get("deviceId") or "") for a in (getattr(scene, "actions", None) or []) if a.get("deviceId")]
        if not ids:
            return True
        try:
            rooms = {d.device_id: getattr(d, "room_id", "")
                     for d in self.device_directory.get_all_devices(home_id=home_id, include_sensors=True)}
        except Exception:
            rooms = {}
        return all(voice_access.at_least(
            voice_access.level_for_current(i, rooms.get(i, ""), store=self.voice_access), "CONTROL") for i in ids)

    @classmethod
    def from_config(cls, config_path: str | Path,
                    intents_path: str | Path | None = None,
                    home_id: str = "") -> "VoicePipeline":
        """Tạo pipeline từ file config YAML.

        Args:
            config_path: path tới voice_config.yaml
            intents_path: path tới intents_vi.json (nếu None, lấy từ config)
            home_id: ID nhà mặc định
        """
        # Load .env
        load_dotenv()

        config_path = Path(config_path)
        with open(config_path, "r", encoding="utf-8") as f:
            raw_config = yaml.safe_load(f)

        # Parse configs
        stt_cfg = raw_config.get("stt", {})
        gate_cfg = raw_config.get("audio_gate", {})
        backend_cfg = raw_config.get("backend", {})
        device_dir_cfg = raw_config.get("device_directory", {})
        intent_cfg = raw_config.get("intent", {})

        import os
        base_url = os.environ.get("BACKEND_BASE_URL", backend_cfg.get("base_url", "http://localhost:8080"))

        # Tạo các module
        audio_gate = AudioGate(AudioGateConfig(
            rms_threshold=gate_cfg.get("rms_threshold", 500),
            min_speech_ms=gate_cfg.get("min_speech_ms", 250),
            max_silence_ms=gate_cfg.get("max_silence_ms", 800),
        ))

        stt = SpeechToText(STTConfig(
            model_size=stt_cfg.get("model_size", "base"),
            language=stt_cfg.get("language", "vi"),
            compute_type=stt_cfg.get("compute_type", "int8"),
            vad_filter=stt_cfg.get("vad_filter", True),
            initial_prompt=stt_cfg.get("initial_prompt", None),
            temperature=stt_cfg.get("temperature", None),
            condition_on_previous_text=stt_cfg.get("condition_on_previous_text", None),
            repetition_penalty=stt_cfg.get("repetition_penalty", 1.2),
            no_repeat_ngram_size=stt_cfg.get("no_repeat_ngram_size", 3),
            hotwords=stt_cfg.get("hotwords", None),
        ))

        device_directory = DeviceDirectory(DeviceDirectoryConfig(
            base_url=base_url,
            devices_endpoint=backend_cfg.get("devices_endpoint", "/internal/devices"),
            api_key_env=backend_cfg.get("internal_api_key_env", "INTERNAL_API_KEY"),
            refresh_interval_seconds=device_dir_cfg.get("refresh_interval_seconds", 60),
        ))

        scene_directory = SceneDirectory(SceneDirectoryConfig(
            base_url=base_url,
            scenes_endpoint=backend_cfg.get("scenes_endpoint", "/internal/scenes"),
            api_key_env=backend_cfg.get("internal_api_key_env", "INTERNAL_API_KEY"),
            refresh_interval_seconds=device_dir_cfg.get("refresh_interval_seconds", 60),
        ))

        intent_mapper = IntentMapper(IntentConfig(
            mapping_file=intent_cfg.get("mapping_file", "intents_vi.json"),
            min_confidence=intent_cfg.get("min_confidence", 50.0),
            context_ttl_seconds=intent_cfg.get("context_ttl_seconds", 45),
        ))

        # Load intents
        if intents_path is None:
            intents_path = config_path.parent / intent_cfg.get("mapping_file", "intents_vi.json")
        intent_mapper.load_intents(intents_path)

        dispatcher = Dispatcher(DispatchConfig(
            base_url=base_url,
            action_endpoint_template=backend_cfg.get(
                "action_endpoint", "/internal/devices/{device_id}/actions"
            ),
            api_key_env=backend_cfg.get("internal_api_key_env", "INTERNAL_API_KEY"),
            request_timeout_seconds=float(backend_cfg.get("request_timeout_seconds", 3.0)),
            max_workers=int(backend_cfg.get("max_workers", 10)),
        ))

        dialogue_state = DialogueState(
            ttl_seconds=intent_cfg.get("context_ttl_seconds", 45),
        )

        return cls(
            audio_gate=audio_gate,
            stt=stt,
            device_directory=device_directory,
            intent_mapper=intent_mapper,
            dispatcher=dispatcher,
            dialogue_state=dialogue_state,
            home_id=home_id,
            scene_directory=scene_directory,
        )

    @staticmethod
    def _make_session_key(home_id: str = "", user_id: str = "") -> str:
        """Tạo khóa cô lập ngữ cảnh hội thoại theo cặp (home_id, user_id)."""
        if home_id or user_id:
            return f"{home_id}:{user_id}"
        return ""

    def process_audio(self, audio: np.ndarray) -> PipelineResult:
        """Xử lý 1 đoạn audio đã ghi xong (toàn bộ pipeline từ STT -> intent -> dispatch).

        Hỗ trợ cả câu lệnh đơn lẻ lẫn câu lệnh kép (tách liên từ).

        Args:
            audio: numpy array (int16/float32, 16kHz mono)

        Returns:
            PipelineResult
        """
        t_start = time.perf_counter()
        step_durations: dict[str, float] = {}

        # === BƯỚC 1: STT ===
        t0 = time.perf_counter()
        try:
            stt_result = self.stt.transcribe(audio)
        except Exception as e:
            logger.error("Lỗi STT: %s", e)
            return PipelineResult(
                success=False,
                message="Lỗi nhận dạng giọng nói.",
                error=str(e),
                total_duration_ms=(time.perf_counter() - t_start) * 1000,
            )
        stt_ms = (time.perf_counter() - t0) * 1000

        if not stt_result.text.strip():
            return PipelineResult(
                success=False,
                message="Không nhận ra giọng nói. Vui lòng thử lại.",
                transcript="",
                total_duration_ms=(time.perf_counter() - t_start) * 1000,
                step_durations={"stt_ms": stt_ms},
            )

        transcript = stt_result.text.strip()
        logger.info("STT: '%s' (%.0fms)", transcript, stt_ms)

        # Chuyển tiếp tới process_text để xử lý logic lệnh đơn/kép
        res = self.process_text(transcript, snap=True)  # STT offline → cho phép bắt dính lệnh
        res.step_durations["stt_ms"] = stt_ms
        res.total_duration_ms = round((time.perf_counter() - t_start) * 1000, 1)

        logger.info(
            "Pipeline done: %s → %s (total=%.0fms, stt=%.0fms)",
            transcript, res.message, res.total_duration_ms, stt_ms,
        )
        return res

    def _execute_scene_command(
        self,
        text: str,
        intent: IntentResult,
        home_id: str,
        user_id: str,
        t_start: float,
        step_durations: dict[str, float],
        is_compound_sub: bool = False,
    ) -> PipelineResult:
        """Xử lý lệnh kích hoạt hoặc tắt Kịch bản (Scene) với cơ chế chống xung đột."""
        t0 = time.perf_counter()
        session_key = self._make_session_key(home_id, user_id)
        scene_query = getattr(intent, "scene_query", "") or (intent.parameters or {}).get("scene_query", "")
        if not scene_query and hasattr(self.dialogue_state, "get_hint_for"):
            scene_query = self.dialogue_state.get_hint_for(None, "scene", session_key=session_key, home_id=home_id)

        if self.scene_directory is None:
            return PipelineResult(
                success=False,
                message="Tính năng điều khiển kịch bản chưa được kích hoạt.",
                transcript=text,
                intent=intent,
                error_code="SCENE_UNAVAILABLE",
                status="FAILED",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        scene_aliases = (intent.parameters or {}).get("scene_aliases")
        is_natural_trigger = bool((intent.parameters or {}).get("is_natural_trigger"))
        scene = self.scene_directory.resolve_scene(scene_query, home_id=home_id, aliases=scene_aliases)
        step_durations["device_resolve_ms"] = (time.perf_counter() - t0) * 1000

        if scene is None:
            if is_natural_trigger and scene_query:
                msg = f"Nhà chưa có kịch bản {scene_query}. Bạn có thể tạo kịch bản này trong mục Tự động hóa."
            elif scene_query:
                msg = f"Không tìm thấy kịch bản {scene_query}."
            else:
                msg = "Không tìm thấy kịch bản nào phù hợp."
            return PipelineResult(
                success=False,
                message=msg,
                transcript=text,
                intent=intent,
                error_code="SCENE_NOT_FOUND",
                status="FAILED",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        mode = "DEACTIVATE" if intent.action in ("DEACTIVATE_SCENE", "TURN_OFF", "STOP", "CLOSE") else "ACTIVATE"
        if not self._voice_scene_allowed(scene, home_id or scene.home_id):
            return self._voice_denied_result(text, intent, t_start, step_durations, f"kịch bản {scene.name}",
                                             verb="tắt" if mode == "DEACTIVATE" else "bật")
        intent.action = "DEACTIVATE_SCENE" if mode == "DEACTIVATE" else "ACTIVATE_SCENE"
        intent.device_type = "scene"
        intent.scene_query = scene.name

        t0 = time.perf_counter()
        scene_result = self.dispatcher.dispatch_scene(
            scene_id=scene.scene_id,
            scene_name=scene.name,
            mode=mode,
            home_id=home_id or scene.home_id,
            user_id=user_id,
        )

        # Nếu Backend trả 404 (scene ID trong cache đã cũ do người dùng vừa xóa & tạo lại kịch bản cùng tên),
        # tự động làm mới cache kịch bản từ Backend và thử thực thi lại 1 lần với scene_id mới!
        if scene_result.status_code == 404 or scene_result.error_code == "SCENE_NOT_FOUND":
            logger.info("Scene %s (%s) returned 404, refreshing scene directory and retrying...", scene.name, scene.scene_id)
            if self.scene_directory.refresh(home_id=home_id):
                fresh_scene = self.scene_directory.resolve_scene(
                    scene_query, home_id=home_id, aliases=scene_aliases
                )
                if fresh_scene is not None and fresh_scene.scene_id != scene.scene_id:
                    scene = fresh_scene
                    intent.scene_query = scene.name
                    scene_result = self.dispatcher.dispatch_scene(
                        scene_id=scene.scene_id,
                        scene_name=scene.name,
                        mode=mode,
                        home_id=home_id or scene.home_id,
                        user_id=user_id,
                    )

        step_durations["dispatch_ms"] = (time.perf_counter() - t0) * 1000

        message = scene_result.summary_message()

        if scene_result.success and not is_compound_sub:
            self.dialogue_state.update(
                room=None,
                device_type="scene",
                device_ids=[scene.scene_id],
                action=intent.action,
                home_id=home_id or scene.home_id,
                device_name_hint=scene.name,
                session_key=session_key,
            )

        return PipelineResult(
            success=scene_result.success,
            message=message,
            transcript=text,
            intent=intent,
            total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
            step_durations=step_durations,
            error_code=scene_result.error_code,
            status=scene_result.status,
        )

    def _format_single_device_status(self, dev: Any, dev_type: str) -> str:
        """Định dạng trạng thái hiện tại của 1 thiết bị sang câu tiếng Việt tự nhiên."""
        name = dev.device_name or DEVICE_TYPE_VI.get(dev_type, "Thiết bị")
        if str(dev.status).upper() == "OFFLINE":
            return f"{name} hiện đang ngoại tuyến."

        state = dev.current_state or {}
        is_active = self.device_directory.is_device_active(dev)
        extras: list[str] = []

        if dev_type in {"gate", "curtain"}:
            if is_active is True:
                pos = state.get("position")
                pos_str = f" ({int(pos)}%)" if isinstance(pos, (int, float)) else ""
                return f"{name} hiện đang mở{pos_str}."
            if is_active is False:
                return f"{name} hiện đang đóng."
            return f"{name} đang trực tuyến nhưng chưa có dữ liệu đóng mở."

        if dev_type == "door_lock":
            if is_active is True:
                return f"{name} hiện đang mở khóa."
            if is_active is False:
                return f"{name} hiện đang khóa."
            return f"{name} đang trực tuyến."

        if dev_type in {"light", "led_rgb"} and isinstance(state.get("brightness"), (int, float)) and is_active:
            extras.append(f"độ sáng {int(state['brightness'])}%")
        if dev_type == "air_conditioner":
            temp = state.get("targetTemperature") or state.get("temperature") or state.get("temp")
            if isinstance(temp, (int, float)) and is_active:
                extras.append(f"nhiệt độ {int(temp)} độ C")

        extra_str = f" ({', '.join(extras)})" if extras else ""
        if is_active is True:
            return f"{name} hiện đang bật{extra_str}."
        if is_active is False:
            return f"{name} hiện đang tắt."
        return f"{name} đang trực tuyến nhưng chưa có dữ liệu trạng thái bật tắt."

    def _handle_status_query(
        self,
        text: str,
        intent: IntentResult,
        home_id: str,
        t_start: float,
        step_durations: dict[str, float],
    ) -> PipelineResult:
        """Xử lý các câu hỏi trạng thái thiết bị và cảm biến thực tế (Mục 2)."""
        last_ref = getattr(self.device_directory, "_last_refresh_time", 0.0)
        if (
            getattr(self.device_directory, "_owns_client", False)
            and last_ref > 0
            and (time.time() - last_ref >= 5.0)
        ):
            self.device_directory.refresh(home_id=home_id)

        if intent.action == "QUERY_SENSOR":
            metric = (intent.parameters or {}).get("metric", "temperature")
            target_room = intent.room or ""
            sensors = self.device_directory.resolve(target_room, "temp_humid_sensor", home_id=home_id, is_all=True)
            if not sensors:
                sensors = self.device_directory.resolve(target_room, "sensor", home_id=home_id, is_all=True)
            if not sensors and target_room:
                # Thử lấy điều hòa có đọc nhiệt độ trong phòng nếu không có cảm biến riêng
                sensors = self.device_directory.resolve(target_room, "air_conditioner", home_id=home_id, is_all=True)

            if sensors and voice_access.current_speaker.get():
                visible = self._voice_viewable(sensors)
                if not visible:
                    metric_vi = "độ ẩm" if metric == "humidity" else "nhiệt độ"
                    return self._voice_denied_result(text, intent, t_start, step_durations, f"{metric_vi} {target_room}".strip(), verb="xem")
                sensors = visible
            temp_val = None
            hum_val = None
            source_label = ""
            for s in sensors:
                st = s.current_state or {}
                if temp_val is None:
                    for k in ("temperature", "temp", "ambientTemperature", "currentTemperature"):
                        if isinstance(st.get(k), (int, float)):
                            temp_val = st[k]
                            source_label = s.room_name or s.device_name
                            break
                if hum_val is None:
                    for k in ("humidity", "humid", "relativeHumidity"):
                        if isinstance(st.get(k), (int, float)):
                            hum_val = st[k]
                            if not source_label:
                                source_label = s.room_name or s.device_name
                            break

            scope = f"ở {target_room}" if target_room else (f"ở {source_label}" if source_label else "trong nhà")
            parts: list[str] = []
            if metric in ("temperature", "both") and temp_val is not None:
                t_str = f"{temp_val:.1f}".rstrip("0").rstrip(".")
                parts.append(f"nhiệt độ {t_str} độ C")
            if metric in ("humidity", "both") and hum_val is not None:
                h_str = f"{hum_val:.1f}".rstrip("0").rstrip(".")
                parts.append(f"độ ẩm {h_str}%")

            if parts:
                msg = f"Hiện tại {scope} có {', '.join(parts)}."
                ok = True
            else:
                metric_vi = "độ ẩm" if metric == "humidity" else "nhiệt độ"
                msg = f"Hiện chưa có dữ liệu cảm biến {metric_vi} {scope}."
                ok = False

            return PipelineResult(
                success=ok,
                message=msg,
                transcript=text,
                intent=intent,
                status="SUCCESS" if ok else "FAILED",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        if intent.action == "QUERY_ACTIVE_DEVICES":
            target_room = intent.room or ""
            filter_type = (intent.parameters or {}).get("filter_type", "all")
            if target_room or filter_type != "all":
                candidates = self.device_directory.resolve(target_room, filter_type, home_id=home_id, is_all=True)
            else:
                candidates = self.device_directory.get_all_devices(home_id=home_id, include_sensors=False)

            if voice_access.current_speaker.get():
                candidates = self._voice_viewable(candidates)
            active_devs = [
                d for d in candidates
                if str(d.status).upper() != "OFFLINE" and self.device_directory.is_device_active(d) is True
            ]
            scope = f"ở {target_room}" if target_room else "trong nhà"
            type_vi = DEVICE_TYPE_VI.get(filter_type, "thiết bị")
            if active_devs:
                names = ", ".join(d.device_name for d in active_devs[:6])
                more = f" và {len(active_devs) - 6} {type_vi} khác" if len(active_devs) > 6 else ""
                msg = f"Hiện có {len(active_devs)} {type_vi} đang bật {scope}: {names}{more}."
            else:
                msg = f"Hiện không có {type_vi} nào đang bật {scope}."
            return PipelineResult(
                success=True,
                message=msg,
                transcript=text,
                intent=intent,
                status="SUCCESS",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        # QUERY_DEVICE_STATUS
        target_type = (intent.parameters or {}).get("target_device_type", "all")
        hint = (intent.parameters or {}).get("device_name_hint", "") or getattr(intent, "device_name_hint", "")
        target_room = intent.room or ""
        devs = self.device_directory.resolve(
            target_room, target_type, home_id=home_id, device_name_hint=hint, is_all=True
        )
        type_vi = DEVICE_TYPE_VI.get(target_type, target_type)
        if devs and voice_access.current_speaker.get():
            visible = self._voice_viewable(devs)
            if not visible:
                what = f"{type_vi} {target_room}".strip() if target_type != "all" else (f"thiết bị {target_room}".strip())
                return self._voice_denied_result(text, intent, t_start, step_durations, what, verb="xem")
            devs = visible
        if not devs:
            msg = f"Không tìm thấy {type_vi} nào ở {target_room}." if target_room else f"Không tìm thấy {type_vi} nào trong nhà."
            return PipelineResult(
                success=False,
                message=msg,
                transcript=text,
                intent=intent,
                status="FAILED",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        if len(devs) == 1:
            msg = self._format_single_device_status(devs[0], target_type)
        else:
            summaries = [self._format_single_device_status(d, target_type).rstrip(".") for d in devs[:4]]
            msg = "; ".join(summaries) + "."
        return PipelineResult(
            success=True,
            message=msg,
            transcript=text,
            intent=intent,
            status="SUCCESS",
            total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
            step_durations=step_durations,
        )

    def _handle_timer_command(
        self,
        text: str,
        intent: IntentResult,
        custom_rooms: list[str],
        custom_scenes: list[str] | None,
        home_id: str,
        user_id: str,
        t_start: float,
        step_durations: dict[str, float],
    ) -> PipelineResult:
        """Xử lý các lệnh hẹn giờ / đếm ngược / xem và hủy hẹn giờ (Mục 7)."""
        if intent.action == "LIST_TIMERS":
            timers = self.timer_manager.list_timers(home_id=home_id)
            if not timers:
                msg = "Hiện không có hẹn giờ nào đang chạy."
            else:
                parts = [
                    f"{t.description} (còn {format_duration_vi(t.remaining_seconds)})"
                    for t in timers[:5]
                ]
                msg = f"Hiện có {len(timers)} hẹn giờ đang chạy: " + "; ".join(parts) + "."
            return PipelineResult(
                success=True,
                message=msg,
                transcript=text,
                intent=intent,
                status="SUCCESS",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        if intent.action == "CANCEL_TIMER":
            keyword = (intent.parameters or {}).get("keyword", "")
            cancelled = self.timer_manager.cancel(home_id=home_id, keyword=keyword)
            if cancelled:
                if len(cancelled) == 1:
                    msg = f"Đã hủy hẹn giờ {cancelled[0].description}."
                else:
                    msg = f"Đã hủy {len(cancelled)} hẹn giờ đang chạy."
                ok = True
            else:
                msg = "Không tìm thấy hẹn giờ nào phù hợp để hủy."
                ok = False
            return PipelineResult(
                success=ok,
                message=msg,
                transcript=text,
                intent=intent,
                status="SUCCESS" if ok else "FAILED",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        params = intent.parameters or {}
        inner_cmd = str(params.get("inner_command") or "").strip()
        delay_seconds = int(params.get("delay_seconds") or 0)
        if not inner_cmd or delay_seconds < 1:
            return PipelineResult(
                success=False,
                message="Không xác định được lệnh hoặc thời gian hẹn giờ.",
                transcript=text,
                intent=intent,
                error_code="INVALID_TIMER",
                status="FAILED",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        # Kiểm tra lệnh bên trong phải hợp lệ NGAY BÂY GIỜ (chống hẹn giờ lệnh rác, kịch bản không tồn tại, hoặc thiết bị không tồn tại!)
        preview_intent = self.intent_mapper.map(inner_cmd, custom_rooms=custom_rooms, custom_scenes=custom_scenes)
        if preview_intent is None:
            return PipelineResult(
                success=False,
                message=f"Tôi không hiểu lệnh \"{inner_cmd}\" để đặt hẹn giờ.",
                transcript=text,
                intent=intent,
                error_code="INTENT_NOT_FOUND",
                status="FAILED",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        dur_vi = format_duration_vi(delay_seconds)

        if intent.action == "SCHEDULE_ACTION":
            # Pre-flight validation: xác minh Kịch bản hoặc Thiết bị đích thực sự TỒN TẠI trước khi nhận hẹn giờ!
            if preview_intent.device_type == "scene":
                if self.scene_directory is None:
                    return PipelineResult(
                        success=False,
                        message="Tính năng điều khiển kịch bản chưa được kích hoạt.",
                        transcript=text,
                        intent=preview_intent,
                        error_code="SCENE_UNAVAILABLE",
                        status="FAILED",
                        total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                        step_durations=step_durations,
                    )
                scene_q = getattr(preview_intent, "scene_query", "") or (preview_intent.parameters or {}).get("scene_query", "")
                scene_aliases = (preview_intent.parameters or {}).get("scene_aliases")
                resolved_scene = self.scene_directory.resolve_scene(scene_q, home_id=home_id, aliases=scene_aliases)
                if resolved_scene is None:
                    msg = f"Không tìm thấy kịch bản {scene_q} để hẹn giờ." if scene_q else "Không tìm thấy kịch bản phù hợp để hẹn giờ."
                    return PipelineResult(
                        success=False,
                        message=msg,
                        transcript=text,
                        intent=preview_intent,
                        error_code="SCENE_NOT_FOUND",
                        status="FAILED",
                        total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                        step_durations=step_durations,
                    )
                if not resolved_scene.enabled:
                    return PipelineResult(
                        success=False,
                        message=f"Kịch bản {resolved_scene.name} hiện đang bị tắt nên không thể hẹn giờ.",
                        transcript=text,
                        intent=preview_intent,
                        error_code="SCENE_DISABLED",
                        status="FAILED",
                        total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                        step_durations=step_durations,
                    )
                if not self._voice_scene_allowed(resolved_scene, home_id):
                    return self._voice_denied_result(text, preview_intent, t_start, step_durations,
                                                     f"kịch bản {resolved_scene.name}", verb="hẹn giờ")
                # Chuẩn hóa câu lệnh hẹn giờ sang đúng tên kịch bản thực tế trong nhà (VD: "đi ngủ" -> "Chúc ngủ ngon")
                scene_verb = "tắt" if preview_intent.action == "DEACTIVATE_SCENE" else "bật"
                inner_cmd = f"{scene_verb} kịch bản {resolved_scene.name}"
            elif preview_intent.device_type not in (None, "system"):
                p_is_all = (
                    preview_intent.device_type == "all"
                    or "hết" in (preview_intent.matched_pattern or "").lower()
                    or bool(_ALL_KEYWORDS_RE.search(inner_cmd))
                )
                p_room = None if (p_is_all and preview_intent.room is None) else preview_intent.room
                p_hint = getattr(preview_intent, "device_name_hint", "")
                p_devs = self.device_directory.resolve(
                    p_room or "",
                    preview_intent.device_type,
                    home_id=home_id,
                    device_name_hint=p_hint,
                    is_all=p_is_all,
                )
                p_type_vi = "đèn ngủ" if (preview_intent.device_type == "light" and p_hint == "ngủ") else DEVICE_TYPE_VI.get(preview_intent.device_type, preview_intent.device_type)
                if not p_devs:
                    msg = (
                        f"Không tìm thấy {p_type_vi} nào ở {p_room} để đặt hẹn giờ."
                        if p_room
                        else f"Không tìm thấy {p_type_vi} nào trong nhà để đặt hẹn giờ."
                    )
                    return PipelineResult(
                        success=False,
                        message=msg,
                        transcript=text,
                        intent=preview_intent,
                        error_code="DEVICE_NOT_FOUND",
                        status="FAILED",
                        total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                        step_durations=step_durations,
                    )
                if not any(voice_access.at_least(self._voice_level(d), "CONTROL") for d in p_devs):
                    where = f" {p_room}" if p_room else ""
                    return self._voice_denied_result(text, preview_intent, t_start, step_durations,
                                                     f"{p_type_vi}{where}", verb="hẹn giờ")
                if len(p_devs) > 1 and not p_is_all:
                    p_rooms = sorted({d.room_name for d in p_devs if d.room_name})
                    if len(p_rooms) > 1:
                        session_key = self._make_session_key(home_id, user_id)
                        self.dialogue_state.set_pending_clarification(
                            action="SCHEDULE_ACTION",
                            device_type="system",
                            candidate_rooms=p_rooms,
                            parameters={
                                "inner_command": inner_cmd,
                                "delay_seconds": delay_seconds,
                                "duration_text": params.get("duration_text", ""),
                            },
                            device_name_hint=p_hint,
                            raw_text=text,
                            home_id=home_id,
                            session_key=session_key,
                        )
                        known_pretty = self.device_directory.get_known_rooms(home_id)
                        pretty_rooms = [next((kr for kr in known_pretty if kr.lower() == r.lower()), r) for r in p_rooms]
                        return PipelineResult(
                            success=False,
                            message=f"Nhà có {len(p_devs)} {p_type_vi} ở nhiều phòng khác nhau ({', '.join(pretty_rooms[:4])}). Vui lòng nói rõ tên phòng hoặc nói tất cả để đặt hẹn giờ.",
                            transcript=text,
                            intent=preview_intent,
                            error_code="DISAMBIGUATION_REQUIRED",
                            status="NEEDS_CLARIFICATION",
                            total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                            step_durations=step_durations,
                            needs_follow_up=True,
                        )
            try:
                self.timer_manager.schedule(
                    home_id=home_id,
                    user_id=user_id,
                    delay_seconds=delay_seconds,
                    command_text=inner_cmd,
                    description=inner_cmd,
                    callback=lambda cmd=inner_cmd, uid=user_id, hid=home_id, spk=(voice_access.current_speaker.get() or ""):
                        self.process_text(cmd, user_id=uid, home_id=hid, speaker=spk),
                )
            except (ValueError, RuntimeError) as exc:
                return PipelineResult(
                    success=False,
                    message=str(exc),
                    transcript=text,
                    intent=intent,
                    error_code="TIMER_LIMIT",
                    status="FAILED",
                    total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                    step_durations=step_durations,
                )
            return PipelineResult(
                success=True,
                message=f"Đã hẹn giờ {inner_cmd} sau {dur_vi}.",
                transcript=text,
                intent=intent,
                status="SUCCESS",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        # DURATION_ACTION: thực thi ngay bây giờ VÀ tự hẹn giờ tắt/đóng sau delay_seconds
        now_res = self._execute_single_command(
            inner_cmd,
            custom_rooms=custom_rooms,
            user_id=user_id,
            is_compound_sub=True,
            custom_scenes=custom_scenes,
            home_id=home_id,
        )
        if not now_res.success:
            return now_res

        if preview_intent.action == "OPEN":
            inverse_cmd = re.sub(r"^(?:mở|kéo)\b", "đóng", inner_cmd, flags=re.IGNORECASE)
            inverse_verb = "đóng"
        elif preview_intent.action == "ACTIVATE_SCENE":
            inverse_cmd = f"tắt kịch bản {preview_intent.scene_query}"
            inverse_verb = "tắt"
        else:
            inverse_cmd = re.sub(r"^(?:bật|mở|chạy|kích\s+hoạt)\b", "tắt", inner_cmd, flags=re.IGNORECASE)
            inverse_verb = "tắt"

        try:
            self.timer_manager.schedule(
                home_id=home_id,
                user_id=user_id,
                delay_seconds=delay_seconds,
                command_text=inverse_cmd,
                description=inverse_cmd,
                callback=lambda cmd=inverse_cmd, uid=user_id, hid=home_id, spk=(voice_access.current_speaker.get() or ""):
                    self.process_text(cmd, user_id=uid, home_id=hid, speaker=spk),
            )
        except (ValueError, RuntimeError) as exc:
            return PipelineResult(
                success=True,
                message=f"{now_res.message} Tuy nhiên không thể đặt hẹn giờ: {exc}",
                transcript=text,
                intent=now_res.intent,
                dispatch_result=now_res.dispatch_result,
                status="PARTIAL_SUCCESS",
                total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                step_durations=step_durations,
            )

        base_msg = now_res.message.rstrip(".")
        return PipelineResult(
            success=True,
            message=f"{base_msg} và đã hẹn giờ tự động {inverse_verb} sau {dur_vi}.",
            transcript=text,
            intent=now_res.intent,
            dispatch_result=now_res.dispatch_result,
            status="SUCCESS",
            total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
            step_durations=step_durations,
        )

    def get_dynamic_suggestions(self, home_id: str = "", limit: int = 6) -> list[str]:
        """Sinh danh sách lệnh mẫu động dựa trên phòng, thiết bị & kịch bản thực tế của ngôi nhà (Mục 9)."""
        eff_home_id = home_id or self.home_id
        suggestions: list[str] = []

        def _add(cmd: str) -> None:
            clean = cmd.strip()
            if clean and clean not in suggestions and len(suggestions) < limit:
                suggestions.append(clean)

        # 1. Kịch bản đang bật thực tế của nhà
        scenes = self.scene_directory.list_scenes(eff_home_id) if self.scene_directory else []
        enabled_scenes = [s for s in scenes if s.enabled]
        if enabled_scenes:
            _add(f"Bật kịch bản {enabled_scenes[0].name}")

        # 2. Thiết bị theo đúng phòng thật trong nhà (dùng resolve() để khớp cả ROLLING_DOOR, IR_REMOTE, LED_RGB...)
        rooms = self.device_directory.get_known_rooms(eff_home_id)

        lights = self.device_directory.resolve("", "light", home_id=eff_home_id, is_all=True)
        light_dev = next((d for d in lights if d.room_name), None)
        if light_dev:
            pretty_room = next((r for r in rooms if r.lower() == light_dev.room_name.lower()), light_dev.room_name)
            _add(f"Bật đèn {pretty_room}")

        if self.device_directory.resolve("", "air_conditioner", home_id=eff_home_id, is_all=True):
            _add("Đặt điều hòa 26 độ")

        gates = self.device_directory.resolve("", "gate", home_id=eff_home_id, is_all=True)
        if gates:
            gate_word = "cửa cuốn" if "cuốn" in gates[0].device_name.lower() else "cổng"
            _add(f"Mở {gate_word}")
        else:
            curtains = self.device_directory.resolve("", "curtain", home_id=eff_home_id, is_all=True)
            if curtains:
                _add("Mở rèm")

        if len(enabled_scenes) >= 2:
            _add(f"Bật kịch bản {enabled_scenes[1].name}")

        # 3. Gợi ý truy vấn trạng thái & lệnh toàn nhà hữu ích
        _add("Nhà đang bật những thiết bị nào")
        if lights or self.device_directory.resolve("", "led_rgb", home_id=eff_home_id, is_all=True):
            _add("Tắt tất cả đèn")

        # Fallback nếu nhà chưa có thiết bị nào
        for fallback in [
            "Bật đèn phòng khách",
            "Bật kịch bản chào buổi sáng",
            "Đặt điều hòa 26 độ",
            "Nhà đang bật những thiết bị nào",
            "Ở nhà mình có những kịch bản nào",
            "Tắt tất cả đèn",
        ]:
            _add(fallback)

        return suggestions[:limit]

    def _execute_single_command(
        self,
        text: str,
        custom_rooms: list[str],
        user_id: str = "",
        is_compound_sub: bool = False,
        custom_scenes: list[str] | None = None,
        home_id: str = "",
    ) -> PipelineResult:
        """Thực thi một câu lệnh đơn lẻ (Mapping -> Dialogue State -> Resolve -> Dispatch)."""
        t_start = time.perf_counter()
        step_durations: dict[str, float] = {}
        eff_home_id = home_id or self.home_id
        session_key = self._make_session_key(eff_home_id, user_id)

        # 0. Kiểm tra trạng thái chờ làm rõ đa lượt (Interactive Disambiguation — Mục 5)
        # VD: Lượt 1 user nói "bật đèn ngủ" → hệ thống hỏi "Bạn muốn điều khiển ở phòng nào?"
        #     Lượt 2 user chỉ cần đáp "Phòng master" / "Của con" / "Tất cả" → thực thi luôn!
        clarified_intent: IntentResult | None = None
        clarified_is_all = False
        clarified_candidate_rooms: set[str] | None = None
        if not is_compound_sub:
            pending = self.dialogue_state.get_pending_clarification(session_key=session_key, home_id=eff_home_id)
            if pending is not None:
                raw_norm = strip_vietnamese_tones(re.sub(r"\s+", " ", text).strip(" .?!,").lower())
                if re.match(r"^(?:huy(?:\s+lenh)?|thoi(?:\s+bo\s+qua)?|bo\s+qua|khong\s+can(?:\s+nua)?)$", raw_norm):
                    self.dialogue_state.clear_pending_clarification(session_key=session_key, home_id=eff_home_id)
                    return PipelineResult(
                        success=True,
                        message="Đã hủy bỏ yêu cầu.",
                        transcript=text,
                        status="SUCCESS",
                        total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                        step_durations=step_durations,
                    )
                if re.match(r"^(?:tat\s+ca(?:\s+cac\s+phong)?|ca\s+(?:hai|2|ba|3)|het(?:\s+di)?|toan\s+bo|ca\s+nha)$", raw_norm):
                    self.dialogue_state.clear_pending_clarification(session_key=session_key, home_id=eff_home_id)
                    if pending.action == "SCHEDULE_ACTION":
                        orig_inner = str(pending.parameters.get("inner_command") or "").strip()
                        all_inner = re.sub(r"^(bật|tắt|mở|đóng)\s+", r"\1 tất cả ", orig_inner, flags=re.IGNORECASE)
                        clarified_intent = IntentResult(
                            action="SCHEDULE_ACTION",
                            device_type="system",
                            room=None,
                            parameters={
                                **pending.parameters,
                                "inner_command": all_inner,
                            },
                            confidence=100.0,
                            matched_pattern=pending.raw_text,
                            raw_text=text,
                        )
                    else:
                        clarified_intent = IntentResult(
                            action=pending.action,
                            device_type=pending.device_type,
                            room=None,
                            parameters=dict(pending.parameters),
                            confidence=100.0,
                            matched_pattern=pending.raw_text,
                            raw_text=text,
                            device_name_hint=pending.device_name_hint,
                        )
                        clarified_is_all = True
                        clarified_candidate_rooms = {r.lower() for r in pending.candidate_rooms}
                else:
                    # Chỉ coi là câu trả lời tên phòng nếu KHÔNG chứa động từ điều khiển mới
                    has_new_verb = bool(re.search(r"\b(?:bat|tat|mo|dong|chay|kich\s+hoat|dung|tang|giam|dat|chinh|doi|chuyen)\b", raw_norm))
                    if not has_new_verb:
                        cand_rooms = list(dict.fromkeys(list(custom_rooms) + list(pending.candidate_rooms)))
                        picked_room, room_rem = self.intent_mapper.extract_room(text, custom_rooms=cand_rooms)
                        # Câu trả lời tên phòng chỉ gồm tên phòng + từ đệm ("ở phòng khách nhé", "cái ở phòng khách ấy").
                        # Câu mới có nhắc tên phòng ("nhiệt độ phòng khách là bao nhiêu") KHÔNG phải câu trả lời.
                        rem_words = strip_vietnamese_tones(room_rem.lower()).replace(",", " ").split()
                        if picked_room and any(w not in _ROOM_ANSWER_FILLERS for w in rem_words):
                            picked_room = None
                        if picked_room:
                            self.dialogue_state.clear_pending_clarification(session_key=session_key, home_id=eff_home_id)
                            if pending.action == "SCHEDULE_ACTION":
                                orig_inner = str(pending.parameters.get("inner_command") or "").strip()
                                clarified_intent = IntentResult(
                                    action="SCHEDULE_ACTION",
                                    device_type="system",
                                    room=picked_room,
                                    parameters={
                                        **pending.parameters,
                                        "inner_command": f"{orig_inner} {picked_room}".strip(),
                                    },
                                    confidence=100.0,
                                    matched_pattern=pending.raw_text,
                                    raw_text=text,
                                )
                            else:
                                clarified_intent = IntentResult(
                                    action=pending.action,
                                    device_type=pending.device_type,
                                    room=picked_room,
                                    parameters=dict(pending.parameters),
                                    confidence=100.0,
                                    matched_pattern=pending.raw_text,
                                    raw_text=text,
                                    device_name_hint=pending.device_name_hint,
                                )
                    if clarified_intent is None:
                        # Người dùng chuyển sang nói câu lệnh hoàn toàn mới → xóa pending cũ để không ảnh hưởng
                        self.dialogue_state.clear_pending_clarification(session_key=session_key, home_id=eff_home_id)

        # 1. Intent Mapping
        t0 = time.perf_counter()
        intent = (
            clarified_intent
            # Ưu tiên tên thiết bị người dùng tự đặt (VD: LED tên "quạt", LED tên "cửa cuốn" ở "gara")
            or name_first_intent(text, getattr(self.device_directory, "_raw_devices", []) or [])
            or self.intent_mapper.map(text, custom_rooms=custom_rooms, custom_scenes=custom_scenes)
        )
        step_durations["intent_ms"] = (time.perf_counter() - t0) * 1000

        if intent is None:
            return PipelineResult(
                success=False,
                message="Tôi không hiểu yêu cầu này. Bạn vui lòng nói lại nhé.",
                transcript=text,
                error_code="INTENT_NOT_FOUND",
                status="FAILED",
                total_duration_ms=(time.perf_counter() - t_start) * 1000,
                step_durations=step_durations,
            )

        # Nhánh truy vấn hệ thống (liệt kê kịch bản / danh sách phòng / hủy lệnh)
        if intent.device_type == "system":
            if intent.action == "LIST_SCENES":
                if self.scene_directory and (time.time() - getattr(self.scene_directory, "_last_refresh_time", 0.0) >= 5.0):
                    self.scene_directory.refresh(home_id=eff_home_id)
                scenes = self.scene_directory.list_scenes(eff_home_id) if self.scene_directory else []
                enabled_scenes = [s.name for s in scenes if s.enabled]
                disabled_count = len(scenes) - len(enabled_scenes)
                if enabled_scenes:
                    names_str = ", ".join(enabled_scenes[:6])
                    extra = f" và {disabled_count} kịch bản đang tắt" if disabled_count > 0 else ""
                    msg = f"Nhà hiện có {len(enabled_scenes)} kịch bản đang bật: {names_str}{extra}. Bạn muốn bật kịch bản nào?"
                elif scenes:
                    msg = f"Nhà có {len(scenes)} kịch bản nhưng hiện đều đang tắt. Bạn hãy bật chúng trong mục Tự động hóa nhé."
                else:
                    msg = "Nhà hiện chưa có kịch bản nào. Bạn có thể tạo mới trong mục Tự động hóa."
                return PipelineResult(
                    success=True,
                    message=msg,
                    transcript=text,
                    intent=intent,
                    status="SUCCESS",
                    total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                    step_durations=step_durations,
                    needs_follow_up=bool(enabled_scenes),
                )
            if intent.action in {"QUERY_DEVICE_STATUS", "QUERY_ACTIVE_DEVICES", "QUERY_SENSOR"}:
                return self._handle_status_query(
                    text=text,
                    intent=intent,
                    home_id=eff_home_id,
                    t_start=t_start,
                    step_durations=step_durations,
                )
            if intent.action in {"SCHEDULE_ACTION", "DURATION_ACTION", "LIST_TIMERS", "CANCEL_TIMER"}:
                return self._handle_timer_command(
                    text=text,
                    intent=intent,
                    custom_rooms=custom_rooms,
                    custom_scenes=custom_scenes,
                    home_id=eff_home_id,
                    user_id=user_id,
                    t_start=t_start,
                    step_durations=step_durations,
                )
            if intent.action == "LIST_DEVICES":
                target_room = intent.room or ""
                devs = self.device_directory.resolve(target_room, "all", home_id=eff_home_id, is_all=True)
                if devs:
                    names_str = ", ".join(d.device_name for d in devs[:6])
                    more = f" và {len(devs) - 6} thiết bị khác" if len(devs) > 6 else ""
                    scope_str = f"ở {target_room}" if target_room else "trong nhà"
                    msg = f"Hiện có {len(devs)} thiết bị {scope_str}: {names_str}{more}."
                else:
                    msg = f"Không tìm thấy thiết bị nào ở {target_room}." if target_room else "Chưa tìm thấy thiết bị nào trong nhà."
                return PipelineResult(
                    success=True,
                    message=msg,
                    transcript=text,
                    intent=intent,
                    status="SUCCESS",
                    total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                    step_durations=step_durations,
                )
            if intent.action == "LIST_ROOMS":
                rooms = self.device_directory.get_known_rooms(eff_home_id)
                msg = f"Nhà hiện có {len(rooms)} phòng: {', '.join(rooms)}." if rooms else "Chưa tìm thấy danh sách phòng nào trong nhà."
                return PipelineResult(
                    success=True,
                    message=msg,
                    transcript=text,
                    intent=intent,
                    status="SUCCESS",
                    total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                    step_durations=step_durations,
                )
            if intent.action == "CANCEL_CONTEXT":
                self.dialogue_state.clear(session_key=session_key, home_id=eff_home_id)
                return PipelineResult(
                    success=True,
                    message="Đã hủy bỏ yêu cầu.",
                    transcript=text,
                    intent=intent,
                    status="SUCCESS",
                    total_duration_ms=round((time.perf_counter() - t_start) * 1000, 1),
                    step_durations=step_durations,
                )

        # Nhánh chuyên biệt cho Kịch bản (Scene) khi người dùng gọi đích danh
        if intent.device_type == "scene":
            return self._execute_scene_command(
                text=text,
                intent=intent,
                home_id=eff_home_id,
                user_id=user_id,
                t_start=t_start,
                step_durations=step_durations,
                is_compound_sub=is_compound_sub,
            )

        # 2. Nhận diện lệnh điều khiển toàn bộ ("tất cả", "toàn bộ", "hết", "cả nhà"...)
        # PHẢI chạy trước fill_missing() để "tắt toàn bộ đèn" không bị kế thừa nhầm
        # phòng từ câu lệnh trước trong dialogue_state (TTL 45s).
        is_all = (
            clarified_is_all
            or intent.device_type == "all"
            or "hết" in (intent.matched_pattern or "").lower()
            or bool(_ALL_KEYWORDS_RE.search(text))
        )

        # 3. Fill missing từ dialogue state (multi-turn, cô lập theo session_key)
        if is_all and intent.room is None:
            room, device_type, resolved_home_id = None, intent.device_type, eff_home_id
        elif is_compound_sub and intent.room is not None and intent.device_type is not None:
            room, device_type, resolved_home_id = intent.room, intent.device_type, eff_home_id
        else:
            room, device_type, resolved_home_id = self.dialogue_state.fill_missing(
                intent.room,
                intent.device_type,
                eff_home_id,
                action=intent.action,
                device_name_hint=getattr(intent, "device_name_hint", ""),
                session_key=session_key,
            )

        # Nếu ngữ cảnh 45s vừa khôi phục device_type == "scene" (VD: "bật kịch bản nghỉ trưa" -> "tắt đi")
        if device_type == "scene":
            return self._execute_scene_command(
                text=text,
                intent=intent,
                home_id=resolved_home_id,
                user_id=user_id,
                t_start=t_start,
                step_durations=step_durations,
                is_compound_sub=is_compound_sub,
            )

        if not device_type:
            return PipelineResult(
                success=False,
                message="Bạn muốn điều khiển thiết bị hay kịch bản nào? Vui lòng nói rõ tên nhé.",
                transcript=text,
                intent=intent,
                error_code="DEVICE_TYPE_UNKNOWN",
                status="FAILED",
                total_duration_ms=(time.perf_counter() - t_start) * 1000,
                step_durations=step_durations,
            )

        # 4. Device Resolution
        t0 = time.perf_counter()
        hint = getattr(intent, "device_name_hint", "")
        if not hint and hasattr(self.dialogue_state, "get_hint_for"):
            hint = self.dialogue_state.get_hint_for(room, device_type, session_key=session_key, home_id=resolved_home_id)
        mode_query = (intent.parameters or {}).get("mode")

        # Nếu vừa thao tác đèn LED RGB trong ngữ cảnh 45s và người dùng nói rút gọn "giảm độ sáng xuống 40%" (không nhắc chữ "đèn"),
        # ưu tiên giữ nguyên loại led_rgb của ngữ cảnh gần nhất thay vì nhảy sang đèn thường!
        if (
            intent.action in {"SET_BRIGHTNESS", "INCREASE_BRIGHTNESS", "DECREASE_BRIGHTNESS"}
            and device_type == "light"
            and "đèn" not in text.lower()
            and "den" not in text.lower()
        ):
            ctx_now = self.dialogue_state.get_context(session_key=session_key, home_id=resolved_home_id)
            if ctx_now.is_valid and ctx_now.last_device_type == "led_rgb":
                device_type = "led_rgb"

        if mode_query and device_type == "light":
            rgb_test = self.device_directory.resolve(room or "", "led_rgb", home_id=resolved_home_id)
            if rgb_test:
                device_type = "led_rgb"

        devices = self.device_directory.resolve(
            room or "", device_type, home_id=resolved_home_id,
            device_name_hint=hint, is_all=(is_all and not clarified_candidate_rooms)
        )
        if clarified_candidate_rooms:
            scoped_devs = [d for d in devices if d.room_name.lower() in clarified_candidate_rooms]
            if scoped_devs:
                devices = scoped_devs
        excluded_rooms = getattr(intent, "excluded_rooms", None) or []
        if excluded_rooms and devices:
            excl_norms = [strip_vietnamese_tones(r).strip().lower() for r in excluded_rooms if r]

            def _is_excluded_room(dev_room: str) -> bool:
                dn = strip_vietnamese_tones(dev_room or "").strip().lower()
                if not dn:
                    return False
                for en in excl_norms:
                    if dn == en or dn.startswith(en + " "):
                        return True
                return False

            devices = [d for d in devices if not _is_excluded_room(d.room_name)]
            is_all = True
            room = None
        if not devices and room and intent.room is None:
            devices = self.device_directory.resolve(
                "", device_type, home_id=resolved_home_id,
                device_name_hint=hint, is_all=is_all
            )
            if devices:
                room = None
        # "đèn phòng ngủ" khi nhà có cả phòng "Phòng ngủ" lẫn "Phòng ngủ master / của con":
        # tên phòng nói ra là TIỀN TỐ của phòng khác → mơ hồ, gộp thiết bị các phòng đó để hỏi lại
        # (không áp dụng khi đang trả lời câu hỏi làm rõ, hoặc đã nhắm đúng tên thiết bị)
        if (
            room and devices and not clarified_intent and not clarified_candidate_rooms and not is_all
            and not (intent.matched_pattern or "").startswith("tên thiết bị:")
        ):
            prefix = room.lower().strip() + " "
            for kr in self.device_directory.get_known_rooms(resolved_home_id):
                if kr.lower().startswith(prefix):
                    extra = self.device_directory.resolve(kr, device_type, home_id=resolved_home_id,
                                                          device_name_hint=hint)
                    known_ids = {d.device_id for d in devices}
                    devices = devices + [d for d in extra if d.device_id not in known_ids]
        step_durations["device_resolve_ms"] = (time.perf_counter() - t0) * 1000

        if device_type == "led_rgb":
            if "rgb" in (intent.matched_pattern or "").lower():
                dev_type_vi = "đèn RGB"
            elif "led" in (intent.matched_pattern or "").lower():
                dev_type_vi = "đèn LED"
            else:
                dev_type_vi = "đèn LED RGB"
        elif device_type == "light" and hint == "ngủ":
            dev_type_vi = "đèn ngủ"
        elif device_type == "light" and ("chiếu tv" in hint or "chieu tv" in hint):
            dev_type_vi = "đèn chiếu TV"
        else:
            dev_type_vi = DEVICE_TYPE_VI.get(device_type, device_type)

        if not devices:
            msg = f"Không tìm thấy {dev_type_vi} nào ở {room}." if room else f"Không tìm thấy {dev_type_vi} nào trong nhà."
            return PipelineResult(
                success=False,
                message=msg,
                transcript=text,
                intent=intent,
                total_duration_ms=(time.perf_counter() - t_start) * 1000,
                step_durations=step_durations,
            )

        if mode_query:
            mode_info = self.device_directory.find_light_mode(mode_query, devices=devices, home_id=resolved_home_id)
            if mode_info is None:
                room_str = f" ở {room}" if room else ""
                return PipelineResult(
                    success=False,
                    message=f"Không tìm thấy chế độ hoặc màu \"{mode_query}\"{room_str}. Bạn có thể tạo màu này trên ứng dụng trước.",
                    transcript=text,
                    intent=intent,
                    total_duration_ms=(time.perf_counter() - t_start) * 1000,
                    step_durations=step_durations,
                )

            if device_type == "led_rgb":
                intent.action = "SET_COLOR"
                intent.parameters = {
                    "r": mode_info["r"],
                    "g": mode_info["g"],
                    "b": mode_info["b"],
                    "hex": mode_info.get("hex", ""),
                    "brightness": mode_info.get("brightness", 100),
                }
                if mode_info.get("is_color"):
                    intent.parameters["color"] = mode_info["name"]
                else:
                    intent.parameters["mode"] = mode_info["name"]
            elif device_type == "light":
                intent.action = "SET_BRIGHTNESS"
                intent.parameters = {
                    "brightness": mode_info.get("brightness", 80),
                    "mode": mode_info["name"],
                }

        if len(devices) > 1 and not is_all and "hết" not in (intent.matched_pattern or ""):
            distinct_rooms = sorted({d.room_name for d in devices if d.room_name})
            if len(distinct_rooms) > 1 and all(str(d.status).upper() == "OFFLINE" for d in devices):
                # Mọi thiết bị khớp đều ngoại tuyến → báo luôn, không bắt người dùng chọn phòng rồi mới báo
                return PipelineResult(
                    success=False,
                    message=f"{dev_type_vi.capitalize()} hiện đang ngoại tuyến hoặc chưa kết nối.",
                    transcript=text,
                    intent=intent,
                    error_code="DEVICE_OFFLINE",
                    status="DEVICE_OFFLINE",
                    total_duration_ms=(time.perf_counter() - t_start) * 1000,
                    step_durations=step_durations,
                )
            if len(distinct_rooms) > 1:
                # Lưu trạng thái chờ làm rõ đa lượt (Mục 5) để lượt sau người dùng chỉ cần nói tên phòng hoặc "tất cả"
                if not is_compound_sub:
                    self.dialogue_state.set_pending_clarification(
                        action=intent.action,
                        device_type=device_type,
                        candidate_rooms=distinct_rooms,
                        parameters=intent.parameters,
                        device_name_hint=hint,
                        raw_text=text,
                        home_id=resolved_home_id,
                        session_key=session_key,
                    )
                known_pretty = self.device_directory.get_known_rooms(resolved_home_id)
                pretty_rooms = [
                    next((kr for kr in known_pretty if kr.lower() == r.lower()), r)
                    for r in distinct_rooms
                ]
                rooms_list_str = ", ".join(pretty_rooms[:4])
                return PipelineResult(
                    success=False,
                    message=f"Nhà có {len(devices)} {dev_type_vi} ở nhiều phòng khác nhau ({rooms_list_str}). Vui lòng nói rõ tên phòng hoặc nói tất cả.",
                    transcript=text,
                    intent=intent,
                    error_code="DISAMBIGUATION_REQUIRED",
                    status="NEEDS_CLARIFICATION",
                    total_duration_ms=(time.perf_counter() - t_start) * 1000,
                    step_durations=step_durations,
                    needs_follow_up=True,
                )

        # 4. Dispatch (thiết bị giọng này không có quyền CONTROL thì không gửi, ghi ACCESS_DENIED)
        t0 = time.perf_counter()
        device_ids = [d.device_id for d in devices]
        voice_denied = [d.device_id for d in devices if not voice_access.at_least(self._voice_level(d), "CONTROL")]
        allowed_ids = [i for i in device_ids if i not in voice_denied]
        dispatch_result = self.dispatcher.dispatch_batch(
            allowed_ids, intent.action, intent.parameters or None, user_id=user_id
        )
        if voice_denied:
            speaker = voice_access.current_speaker.get() or ""
            logger.info("🔐 Giọng «%s» không có quyền với %d/%d thiết bị", speaker, len(voice_denied), len(device_ids))
            dispatch_result.results.extend(
                DispatchResult(device_id=i, success=False, status_code=403, error_code="ACCESS_DENIED",
                               error_message=f"Giọng của {speaker} không có quyền điều khiển thiết bị này")
                for i in voice_denied
            )
            dispatch_result.total_devices += len(voice_denied)
            dispatch_result.failed_count += len(voice_denied)
        step_durations["dispatch_ms"] = (time.perf_counter() - t0) * 1000

        # Gọi đúng tên riêng của 1 thiết bị (VD: LED tên "quạt") → câu trả lời dùng tên đó
        name_override = ""
        if len(devices) == 1 and hint and devices[0].device_name and (
            strip_vietnamese_tones(hint.lower()).strip() == strip_vietnamese_tones(devices[0].device_name.lower()).strip()
        ):
            name_override = devices[0].device_name
        message = dispatch_result.summary_message(
            intent.action, device_type, room, intent.parameters,
            pattern=intent.matched_pattern or "",
            hint=hint,
            name_override=name_override,
        )

        effective_room = room
        if effective_room is None and devices and len({d.room_name for d in devices if d.room_name}) == 1:
            effective_room = devices[0].room_name

        if dispatch_result.successful_count > 0 and not is_compound_sub:
            self.dialogue_state.update(
                room=effective_room, device_type=device_type,
                device_ids=device_ids, action=intent.action, home_id=resolved_home_id,
                device_name_hint=hint,
                session_key=session_key,
            )

        err_code = None
        status = "SUCCESS"
        is_partial = (not dispatch_result.all_success) and (dispatch_result.successful_count > 0)
        failed_results = [r for r in dispatch_result.results if not r.success]
        only_permission_skips = (
            is_partial
            and bool(failed_results)
            and all(
                r.error_code in ("ACCESS_DENIED", "UNAUTHORIZED") or r.status_code in (401, 403, 404)
                for r in failed_results
            )
        )
        if not dispatch_result.all_success and not only_permission_skips:
            err_codes = {r.error_code for r in dispatch_result.results if r.error_code}
            if "ACCESS_DENIED" in err_codes or any(r.status_code == 403 for r in dispatch_result.results):
                err_code = "ACCESS_DENIED"
                status = "ACCESS_DENIED"
            elif "UNAUTHORIZED" in err_codes or any(r.status_code == 401 for r in dispatch_result.results):
                err_code = "UNAUTHORIZED"
                status = "ACCESS_DENIED"
            elif "DEVICE_OFFLINE" in err_codes:
                err_code = "DEVICE_OFFLINE"
                status = "DEVICE_OFFLINE"
            elif "GATEWAY_DISCONNECTED" in err_codes:
                err_code = "GATEWAY_DISCONNECTED"
                status = "GATEWAY_DISCONNECTED"
            elif "CONNECTION_ERROR" in err_codes or any("timed out" in (r.error_message or "").lower() for r in dispatch_result.results):
                err_code = "TIMEOUT"
                status = "TIMEOUT"
            else:
                err_code = "FAILED"
                status = "FAILED"
            if is_partial:
                status = "PARTIAL_SUCCESS"

        if excluded_rooms and (dispatch_result.all_success or is_partial):
            excl_label = ", ".join(excluded_rooms)
            message = f"{message.rstrip('.')} (trừ {excl_label})"

        total_ms = (time.perf_counter() - t_start) * 1000

        return PipelineResult(
            success=dispatch_result.all_success or is_partial,
            message=message,
            transcript=text,
            intent=intent,
            dispatch_result=dispatch_result,
            total_duration_ms=round(total_ms, 1),
            step_durations=step_durations,
            error_code=err_code,
            status=status,
        )

    _MODE_RE = re.compile(
        r"^(?:(?:bật|kích\s+hoạt|chạy|mở)\s+)?(?:cho\s+tôi\s+)?(?:cái\s+)?(?:chế\s+độ|kịch\s+bản)\s+"
        r"(.{2,30}?)(?:\s+(?:đi|nhé|nha|giùm|dùm|với))*[.!?]?$",
        re.IGNORECASE,
    )

    def _finalize_unknown_mode(self, res: PipelineResult) -> PipelineResult:
        """'bật chế độ thư giãn / đọc sách / ấm cúng' mà nhà chưa có kịch bản đó → nói rõ thay vì 'không hiểu'."""
        if res.success or res.error_code not in {None, "INTENT_NOT_FOUND"}:
            return res
        m = self._MODE_RE.match((res.transcript or "").strip())
        if not m:
            return res
        name = m.group(1).strip(" ,.")
        if not name or any(ch.isdigit() for ch in name):
            return res
        led_modes = {"thư giãn", "đọc sách", "tập trung", "chơi game", "điện ảnh", "xem phim", "ngủ ngon"}
        msg = f"Nhà chưa có kịch bản {name}. Bạn có thể tạo kịch bản này trong mục Tự động hóa"
        if name.lower() in led_modes:
            msg += f", hoặc nói 'bật đèn led chế độ {name.lower()}' để đổi màu đèn LED"
        res.message = msg + "."
        res.error_code = "SCENE_NOT_FOUND"
        return res

    def _rebuild_snapper(self, home_id: str) -> None:
        devices = set()
        for infos in list(self.device_directory._cache.values()):
            for i in infos:
                if not home_id or not i.home_id or i.home_id == home_id:
                    devices.add((i.device_name, i.device_type, i.room_name))
        scenes = self.scene_directory.get_scene_names(home_id) if self.scene_directory is not None else []
        self.command_snapper.build(sorted(devices), list(scenes))

    def process_text(self, text: str, user_id: str = "", home_id: str = "",
                     snap: bool = False, speaker: str | None = None) -> PipelineResult:
        """Xử lý lệnh từ text.

        snap=True (dùng cho STT offline / edge): nếu câu không hiểu được, thử so khớp mờ theo âm
        với tập câu lệnh hợp lệ sinh từ thiết bị/kịch bản trong DB rồi chạy lại câu chuẩn đó.
        speaker: tên giọng chủ nhà đã xác thực (từ mic Pi) → áp phân quyền của giọng đó.
        None = giữ giọng của lượt hiện tại (lệnh con, hẹn giờ đã gắn sẵn), "" = không có giọng.
        """
        if speaker is None:
            return self._process_text_snap(text, user_id=user_id, home_id=home_id, snap=snap)
        token = voice_access.current_speaker.set(speaker or None)
        try:
            return self._process_text_snap(text, user_id=user_id, home_id=home_id, snap=snap)
        finally:
            voice_access.current_speaker.reset(token)

    def _process_text_snap(self, text: str, user_id: str = "", home_id: str = "",
                           snap: bool = False) -> PipelineResult:
        res = self._finalize_unknown_mode(self._process_text_core(text, user_id=user_id, home_id=home_id))
        if not snap or res.success or res.error_code not in _SNAP_RETRY_ERRORS:
            return res
        try:
            self._rebuild_snapper(home_id or self.home_id)
            hit = self.command_snapper.snap(res.transcript or text)
        except Exception as e:  # không bao giờ để bước phụ làm hỏng lệnh
            logger.warning("Command snap lỗi: %s", e)
            return res
        if hit is None or hit.text.strip().lower() == (res.transcript or "").strip().lower():
            return res
        # Câu đang mơ hồ thật ("bật đèn phòng" → nhiều phòng): chỉ thay khi gần như chắc chắn,
        # tránh tự đoán 1 phòng thay vì hỏi lại
        if res.error_code == "DISAMBIGUATION_REQUIRED" and hit.score < 90:
            return res
        logger.info("🧲 Snap '%s' → '%s' (%.0f, %.1fms)", res.transcript, hit.text, hit.score, hit.elapsed_ms)
        snapped = self._process_text_core(hit.text, user_id=user_id, home_id=home_id)
        return snapped if snapped.success else res

    def _process_text_core(self, text: str, user_id: str = "", home_id: str = "") -> PipelineResult:
        """Xử lý lệnh từ text (hỗ trợ cả lệnh đơn và chuỗi lệnh kép, thread-safe theo từng home/user)."""
        t_start = time.perf_counter()
        eff_home_id = home_id or self.home_id
        session_key = self._make_session_key(eff_home_id, user_id)
        polished_text = polish_transcript(text)
        known_rooms = self.device_directory.get_known_rooms(eff_home_id)
        if self.scene_directory is not None:
            low_polished = polished_text.lower()
            if (
                any(kw in low_polished for kw in ("chế độ", "kịch bản", "ngữ cảnh"))
                and (time.time() - getattr(self.scene_directory, "_last_refresh_time", 0.0) >= 3.0)
            ):
                self.scene_directory.refresh(home_id=eff_home_id)
            known_scenes = self.scene_directory.get_scene_names(eff_home_id)
        else:
            known_scenes = []
        sub_commands = split_compound_command(polished_text, custom_rooms=known_rooms)

        if len(sub_commands) <= 1:
            res = self._execute_single_command(
                polished_text,
                custom_rooms=known_rooms,
                user_id=user_id,
                custom_scenes=known_scenes,
                home_id=eff_home_id,
            )
            res.transcript = polished_text
            res.total_duration_ms = round((time.perf_counter() - t_start) * 1000, 1)
            return res

        import concurrent.futures
        import contextvars

        def _is_scene_clause(cmd: str) -> bool:
            c_low = cmd.lower()
            if any(k in c_low for k in ("kịch bản", "kich ban", "kết bạn", "ket ban", "kết bài", "kích bản", "kịch bảng", "ngữ cảnh", "ngu canh")):
                return True
            preview = self.intent_mapper.map(cmd, custom_rooms=known_rooms, custom_scenes=known_scenes)
            return preview is not None and preview.device_type == "scene"

        scene_flags = [_is_scene_clause(cmd) for cmd in sub_commands]
        has_scene_and_device = any(scene_flags) and not all(scene_flags)

        sub_results: list[PipelineResult] = [None] * len(sub_commands)  # type: ignore
        combined_durations: dict[str, float] = {
            "intent_ms": 0.0,
            "device_resolve_ms": 0.0,
            "dispatch_ms": 0.0,
        }

        if has_scene_and_device:
            exec_order = [i for i, is_sc in enumerate(scene_flags) if is_sc] + [
                i for i, is_sc in enumerate(scene_flags) if not is_sc
            ]
            for idx in exec_order:
                r = self._execute_single_command(
                    sub_commands[idx],
                    custom_rooms=known_rooms,
                    user_id=user_id,
                    is_compound_sub=True,
                    custom_scenes=known_scenes,
                    home_id=eff_home_id,
                )
                sub_results[idx] = r
                for k in ("intent_ms", "device_resolve_ms", "dispatch_ms"):
                    combined_durations[k] += r.step_durations.get(k, 0.0)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(sub_commands))) as executor:
                future_to_idx = {
                    executor.submit(
                        # mỗi luồng một bản sao ngữ cảnh → mang theo giọng đang ra lệnh (phân quyền giọng)
                        contextvars.copy_context().run,
                        self._execute_single_command,
                        sub_cmd,
                        custom_rooms=known_rooms,
                        user_id=user_id,
                        is_compound_sub=True,
                        custom_scenes=known_scenes,
                        home_id=eff_home_id,
                    ): idx
                    for idx, sub_cmd in enumerate(sub_commands)
                }
                for fut, idx in future_to_idx.items():
                    r = fut.result()
                    sub_results[idx] = r
                    for k in ("intent_ms", "device_resolve_ms", "dispatch_ms"):
                        combined_durations[k] = max(combined_durations[k], r.step_durations.get(k, 0.0))

        # Cập nhật dialogue_state tuần tự cho TẤT CẢ các lệnh con thành công trong lệnh kép
        for r in sub_results:
            if r.success and r.intent and r.intent.device_type == "scene":
                self.dialogue_state.update(
                    room=None,
                    device_type="scene",
                    device_ids=[],
                    action=r.intent.action,
                    home_id=eff_home_id,
                    device_name_hint=getattr(r.intent, "scene_query", ""),
                    session_key=session_key,
                )
                continue
            if r.success and r.intent and r.dispatch_result and r.dispatch_result.successful_count > 0:
                hint_sub = getattr(r.intent, "device_name_hint", "")
                if not hint_sub and hasattr(self.dialogue_state, "get_hint_for"):
                    hint_sub = self.dialogue_state.get_hint_for(
                        r.intent.room, r.intent.device_type, session_key=session_key, home_id=eff_home_id
                    )
                sub_room = r.intent.room
                if sub_room is None and r.dispatch_result.results:
                    all_candidates = self.device_directory.resolve("", r.intent.device_type or "all", home_id=eff_home_id)
                    matched_devs = [
                        d for d in all_candidates
                        if d.device_id in [res.device_id for res in r.dispatch_result.results if res.success]
                    ]
                    dev_rooms = {d.room_name for d in matched_devs if d.room_name}
                    if len(dev_rooms) == 1:
                        sub_room = next(iter(dev_rooms))
                self.dialogue_state.update(
                    room=sub_room,
                    device_type=r.intent.device_type,
                    device_ids=[d.device_id for d in r.dispatch_result.results if d.success],
                    action=r.intent.action,
                    home_id=eff_home_id,
                    device_name_hint=hint_sub,
                    session_key=session_key,
                )

        # Gộp thông báo xác nhận tự nhiên
        combined_message = combine_command_messages([(r.success, r.message) for r in sub_results])

        # Gộp các kết quả dispatch từ các lệnh con
        combined_dispatch = DispatchBatchResult(
            results=[],
            total_devices=0,
            successful_count=0,
            failed_count=0,
            total_duration_ms=0.0,
        )
        for r in sub_results:
            if r.dispatch_result:
                combined_dispatch.results.extend(r.dispatch_result.results)
                combined_dispatch.total_devices += r.dispatch_result.total_devices
                combined_dispatch.successful_count += r.dispatch_result.successful_count
                combined_dispatch.failed_count += r.dispatch_result.failed_count
                combined_dispatch.total_duration_ms += r.dispatch_result.total_duration_ms

        any_success = any(r.success for r in sub_results)
        representative_intent = next((r.intent for r in sub_results if r.success and r.intent), None)
        if not representative_intent and sub_results:
            representative_intent = sub_results[0].intent

        total_ms = (time.perf_counter() - t_start) * 1000
        combined_durations["total_ms"] = total_ms

        logger.info(
            "Compound pipeline done: %s → %s (total=%.0fms, %d sub-commands)",
            text, combined_message, total_ms, len(sub_commands),
        )

        return PipelineResult(
            success=any_success,
            message=combined_message,
            transcript=text,
            intent=representative_intent,
            dispatch_result=combined_dispatch,
            total_duration_ms=round(total_ms, 1),
            step_durations=combined_durations,
            sub_results=sub_results,
        )

    def start(self, load_stt: bool = False) -> None:
        """Khởi động pipeline: bắt đầu refresh nền cho cả DeviceDirectory và SceneDirectory."""
        if load_stt:
            self.stt.load_model()
        self.device_directory.start(home_id=self.home_id)
        if self.scene_directory is not None:
            self.scene_directory.start(home_id=self.home_id)
        known_rooms = self.device_directory.get_known_rooms(self.home_id)
        if known_rooms:
            self.intent_mapper.set_custom_rooms(known_rooms)

    def stop(self) -> None:
        """Dừng pipeline và giải phóng toàn bộ luồng nền + hẹn giờ + HTTP client."""
        self.timer_manager.stop_all()
        self.device_directory.stop()
        if self.scene_directory is not None:
            self.scene_directory.stop()
        self.dispatcher.close()
