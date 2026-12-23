"""API web "Giọng chủ nhà" (/api/voice/speaker/...): bật/tắt xác thực, thu mẫu bằng mic Pi, thử giọng.

Phân quyền: nginx đã chặn request không có JWT; ở đây hỏi backend (/api/v1/homes/my-homes) bằng chính
token đó để biết vai trò trong nhà. Xem: mọi thành viên. Bật/tắt, thu mẫu, xoá: chỉ OWNER.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.speaker_admin import (
    CAPTURE_LIMITS, ENROLL_PROMPTS, MAX_PEOPLE, MIN_ENROLL_OK, MIN_WAKE_OK, SR, WAKE_PROMPTS,
    SpeakerAdminStore, check_clip, wake_text_ok,
)

logger = logging.getLogger("voice-speaker-api")

ROOT = Path(__file__).resolve().parent.parent


class EnabledRequest(BaseModel):
    homeId: str
    enabled: bool


class CaptureRequest(BaseModel):
    homeId: str
    name: str
    kind: str              # enroll | wake
    index: int


class NameRequest(BaseModel):
    homeId: str
    name: str


class HomeRequest(BaseModel):
    homeId: str


class AccessRoom(BaseModel):
    roomId: str
    level: str


class AccessDevice(BaseModel):
    deviceId: str
    level: str


class AccessRequest(BaseModel):
    homeId: str
    name: str
    scope: str = "ALL"
    rooms: list[AccessRoom] = Field(default_factory=list)
    devices: list[AccessDevice] = Field(default_factory=list)


class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.cfgs: dict | None = None
        self.store: SpeakerAdminStore | None = None
        self.verifier = None
        self.role_cache: dict[str, tuple[float, dict[str, str]]] = {}
        self.access = None


_state = _State()


def _configs() -> dict:
    if _state.cfgs is None:
        import yaml
        from app.edge_runner import build_configs
        raw = yaml.safe_load((ROOT / "config" / "voice_config.yaml").read_text(encoding="utf-8")) or {}
        _state.cfgs = build_configs(raw)
    return _state.cfgs


def get_store() -> SpeakerAdminStore:
    if _state.store is None:
        cfgs = _configs()
        tdir = Path(cfgs["template"].templates_dir)
        _state.store = SpeakerAdminStore(ROOT / "data", tdir if tdir.is_absolute() else ROOT / tdir,
                                         default_enabled=cfgs["speaker"].enabled)
    return _state.store


def get_verifier():
    with _state.lock:
        if _state.verifier is None:
            from app.speaker_verify import SpeakerVerifier
            _state.verifier = SpeakerVerifier(_configs()["speaker"])
        else:
            _state.verifier.load_store()
        return _state.verifier


def get_access_store():
    if _state.access is None:
        from app.voice_access import VoiceAccessStore
        _state.access = VoiceAccessStore(ROOT / "data" / "voice_access.json")
    return _state.access


def _access_out(name: str, entry: dict | None) -> dict[str, Any]:
    """Cùng dạng với phân quyền tài khoản ở web (scope, rooms[], devices[])."""
    entry = entry or {"scope": "ALL", "rooms": {}, "devices": {}}
    return {"name": name, "scope": entry.get("scope", "ALL"),
            "rooms": [{"roomId": k, "level": v} for k, v in (entry.get("rooms") or {}).items()],
            "devices": [{"deviceId": k, "level": v} for k, v in (entry.get("devices") or {}).items()]}


def _backend_url() -> str:
    url = os.environ.get("BACKEND_BASE_URL", "").strip() or "http://localhost:8080"
    return url.rstrip("/")


async def fetch_home_roles(authorization: str) -> dict[str, str]:
    """{homeId: role} của người gọi, hỏi backend bằng chính token của họ (cache 60 s)."""
    key = hashlib.sha256(authorization.encode()).hexdigest()
    hit = _state.role_cache.get(key)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    import httpx
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.get(f"{_backend_url()}/api/v1/homes/my-homes",
                                 headers={"Authorization": authorization})
    except httpx.HTTPError as e:
        raise HTTPException(503, f"Không kiểm tra được quyền (backend): {e}") from e
    if r.status_code in (401, 403):
        raise HTTPException(401, "Phiên đăng nhập không hợp lệ")
    if r.status_code != 200:
        raise HTTPException(503, f"Không kiểm tra được quyền (backend {r.status_code})")
    roles = {str(h.get("homeId")): str(h.get("role") or "") for h in (r.json().get("result") or [])}
    _state.role_cache[key] = (time.monotonic(), roles)
    return roles


async def require_role(authorization: str | None, home_id: str, owner: bool) -> str:
    if not authorization:
        raise HTTPException(401, "Cần đăng nhập")
    if not home_id:
        raise HTTPException(400, "Thiếu homeId")
    pi_home = os.environ.get("HESTA_HOME_ID", "").strip()
    if pi_home and home_id != pi_home:
        raise HTTPException(403, "Thiết bị nghe này thuộc nhà khác")
    role = (await fetch_home_roles(authorization)).get(home_id)
    if role is None:
        raise HTTPException(403, "Bạn không thuộc nhà này")
    if owner and role != "OWNER":
        raise HTTPException(403, "Chỉ chủ nhà mới được thay đổi giọng chủ nhà")
    return role


def _people(verifier) -> list[dict[str, Any]]:
    out = []
    access = get_access_store()
    for name in verifier.speakers:
        v = verifier._store.get(name, {})
        entry = access.get(name)
        out.append({"name": name, "accessScope": (entry or {}).get("scope", "ALL"),
                    "clips": len(v.get("embeddings", [])),
                    "wakeClips": len(v.get("wake_embeddings", [])),
                    "learnedClips": len(v.get("learned_wake", [])),
                    "created": v.get("created"), "updated": v.get("updated")})
    return out


def full_for_new_name(verifier, name: str) -> bool:
    """True khi đã đủ MAX_PEOPLE giọng và `name` là người mới (thu lại giọng cũ vẫn được)."""
    people = list(verifier.speakers)
    return name not in people and len(people) >= MAX_PEOPLE


FULL_MSG = f"Đã đủ {MAX_PEOPLE} giọng chủ nhà. Hãy xóa bớt một giọng trước khi thêm người mới."


def build_router(get_stt: Callable[[], Any] | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/voice/speaker")

    def _transcribe(audio: np.ndarray) -> str:
        if get_stt is None:
            return ""
        try:
            return get_stt().transcribe(audio).text or ""
        except Exception as e:      # STT lỗi không được chặn việc thu mẫu
            logger.warning("Không nhận dạng được câu mẫu: %s", e)
            return ""

    async def _capture(kind: str) -> tuple[np.ndarray, int]:
        store = get_store()
        if not store.edge_online():
            raise HTTPException(503, "Thiết bị nghe trên Pi chưa chạy hoặc đang bận.")
        if store.busy():
            raise HTTPException(409, "Đang thu một câu khác, chờ một chút rồi thử lại.")
        job = store.submit(kind)
        st, ml = CAPTURE_LIMITS[kind]
        res = await asyncio.to_thread(store.wait_result, job, st + ml + 20.0)
        if res is None:
            raise HTTPException(504, "Thiết bị nghe không phản hồi (có thể đang xử lý một lệnh).")
        info, audio = res
        if info.get("error") == "timeout" or audio is None:
            raise HTTPException(422, "Không nghe thấy giọng. Hãy nói ngay sau khi bấm thu.")
        return audio, int(info.get("ctx_samples", 0))

    @router.get("")
    async def status(homeId: str, authorization: str | None = Header(None)):
        role = await require_role(authorization, homeId, owner=False)
        store = get_store()
        verifier = await asyncio.to_thread(get_verifier)
        return {
            "enabled": store.enabled(),
            "edgeOnline": store.edge_online(),
            "canManage": role == "OWNER",
            "people": _people(verifier),
            "prompts": {"enroll": ENROLL_PROMPTS, "wake": WAKE_PROMPTS},
            "minEnroll": MIN_ENROLL_OK, "minWake": MIN_WAKE_OK,
            "maxPeople": MAX_PEOPLE,
        }

    @router.put("/enabled")
    async def set_enabled(req: EnabledRequest, authorization: str | None = Header(None)):
        await require_role(authorization, req.homeId, owner=True)
        get_store().set_enabled(req.enabled, by="web")
        logger.info("🔐 Web %s xác thực giọng chủ nhà", "BẬT" if req.enabled else "TẮT")
        return {"enabled": req.enabled}

    @router.get("/session")
    async def session(homeId: str, name: str, authorization: str | None = Header(None)):
        await require_role(authorization, homeId, owner=True)
        get_store().hold()
        return get_store().session_status(name)

    @router.post("/capture")
    async def capture(req: CaptureRequest, authorization: str | None = Header(None)):
        await require_role(authorization, req.homeId, owner=True)
        name = req.name.strip()
        if not name or len(name) > 40:
            raise HTTPException(400, "Tên không hợp lệ")
        prompts = {"enroll": ENROLL_PROMPTS, "wake": WAKE_PROMPTS}.get(req.kind)
        if prompts is None or not 1 <= req.index <= len(prompts):
            raise HTTPException(400, "Câu mẫu không hợp lệ")
        if full_for_new_name(await asyncio.to_thread(get_verifier), name):
            raise HTTPException(409, FULL_MSG)
        get_store().hold()
        audio, ctx = await _capture(req.kind)
        get_store().hold()
        err = check_clip(req.kind, audio, ctx)
        text = await asyncio.to_thread(_transcribe, audio[ctx:]) if not err else ""
        if not err and req.kind == "wake" and get_stt is not None and not wake_text_ok(text):
            err = f"Nghe thành «{text or '…'}», chưa giống \"Hét ta ơi\". Thử lại nhé."
        if not err and req.kind == "enroll" and get_stt is not None and len(text.split()) < 4:
            err = "Câu nghe chưa rõ. Hãy đọc chậm và rõ cả câu."
        if err:
            return {"ok": False, "error": err, "transcript": text}
        get_store().save_clip(name, req.kind, req.index, audio, ctx)
        return {"ok": True, "transcript": text, "duration": round((len(audio) - ctx) / SR, 2),
                "session": get_store().session_status(name)}

    @router.post("/enroll/finish")
    async def finish(req: NameRequest, authorization: str | None = Header(None)):
        await require_role(authorization, req.homeId, owner=True)
        store = get_store()
        name = req.name.strip()
        if full_for_new_name(await asyncio.to_thread(get_verifier), name):
            raise HTTPException(409, FULL_MSG)
        enroll, wake, segs = store.load_session(name)
        if len(enroll) < MIN_ENROLL_OK or len(wake) < MIN_WAKE_OK:
            raise HTTPException(400, f"Cần ít nhất {MIN_ENROLL_OK} câu dài và {MIN_WAKE_OK} câu \"Hét ta ơi\" "
                                     f"(đang có {len(enroll)} và {len(wake)}).")

        def _do() -> dict:
            v = get_verifier()
            with _state.lock:
                if full_for_new_name(v, name):      # kiểm tra lại trong khóa (2 tab cùng lưu)
                    raise HTTPException(409, FULL_MSG)
                v.remove(name)
                v.enroll(name, enroll)
                n_wake = v.enroll(name, wake, wake=True)
            scores = [v.verify_wake(w).scores.get(name, 0.0) for w in wake]
            n_tpl = store.install_templates(name, segs)
            store.clear_session(name)
            store.release()
            return {"ok": True, "name": name, "clips": len(enroll), "wakeClips": n_wake,
                    "templates": n_tpl, "selfScoreMin": round(min(scores), 3),
                    "threshold": v.config.wake_print_threshold}

        result = await asyncio.to_thread(_do)
        logger.info("🔐 Web đăng ký giọng «%s»: %d câu, %d câu gọi, điểm tự kiểm tra thấp nhất %.2f",
                    name, result["clips"], result["wakeClips"], result["selfScoreMin"])
        return result

    @router.delete("/session")
    async def cancel(homeId: str, name: str, authorization: str | None = Header(None)):
        await require_role(authorization, homeId, owner=True)
        get_store().clear_session(name)
        get_store().release()
        return {"ok": True}

    @router.delete("/people/{name}")
    async def remove(name: str, homeId: str, authorization: str | None = Header(None)):
        await require_role(authorization, homeId, owner=True)
        v = await asyncio.to_thread(get_verifier)
        with _state.lock:
            existed = v.remove(name)
        get_store().remove_templates(name)
        get_access_store().remove(name)
        if not existed:
            raise HTTPException(404, "Không có người này")
        logger.info("🔐 Web xoá giọng «%s»", name)
        return {"ok": True}

    @router.get("/access")
    async def get_access(homeId: str, name: str, authorization: str | None = Header(None)):
        await require_role(authorization, homeId, owner=True)
        v = await asyncio.to_thread(get_verifier)
        if name not in v.speakers:
            raise HTTPException(404, "Không có người này")
        return _access_out(name, get_access_store().get(name))

    @router.put("/access")
    async def put_access(req: AccessRequest, authorization: str | None = Header(None)):
        await require_role(authorization, req.homeId, owner=True)
        v = await asyncio.to_thread(get_verifier)
        if req.name not in v.speakers:
            raise HTTPException(404, "Không có người này")
        try:
            entry = get_access_store().set(req.name, req.model_dump() if hasattr(req, "model_dump") else req.dict())
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        logger.info("🔐 Web phân quyền giọng «%s»: %s, %d phòng, %d thiết bị riêng", req.name, entry["scope"],
                    len(entry["rooms"]), len(entry["devices"]))
        return _access_out(req.name, entry if entry["scope"] == "CUSTOM" else None)

    @router.post("/test")
    async def test(req: HomeRequest, authorization: str | None = Header(None)):
        await require_role(authorization, req.homeId, owner=False)
        audio, ctx = await _capture("test")
        err = check_clip("test", audio, ctx)
        if err:
            return {"ok": False, "error": err}
        v = await asyncio.to_thread(get_verifier)
        if not v.has_speakers():
            return {"ok": False, "error": "Chưa có ai đăng ký giọng."}
        r = await asyncio.to_thread(v.verify_wake, audio)
        thr = v.config.wake_print_threshold if v.has_wake_prints() else v.config.wake_threshold
        logger.info("🔐 Web thử giọng: %s (điểm %.2f, ngưỡng %.2f) — %s", r.speaker or "KHÔNG KHỚP", r.score, thr,
                    ", ".join(f"{k} {s:.2f}" for k, s in sorted(r.scores.items(), key=lambda x: -x[1])))
        return {"ok": True, "accepted": r.accepted, "speaker": r.speaker, "score": round(r.score, 3),
                "threshold": thr, "scores": {k: round(s, 3) for k, s in r.scores.items()}}

    return router
