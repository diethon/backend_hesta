"""Giọng chủ nhà quản lý từ web: store trao đổi file, edge thu mẫu, API phân quyền + đăng ký."""

import threading
import time

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import speaker_api
from app.speaker_admin import SpeakerAdminStore, check_clip, slugify, wake_text_ok
from app.speaker_verify import SpeakerVerifier, SpeakerVerifyConfig
from app.stt import STTResult
from tests.test_edge_runner import FakeMic, _runner, _silence, _speech

SR = 16000
HOME = "home-1"


def _store(tmp_path, enabled=False):
    return SpeakerAdminStore(tmp_path / "data", tmp_path / "wake_templates", default_enabled=enabled)


# ---------------------------------------------------------------- store
def test_settings_default_and_override(tmp_path):
    s = _store(tmp_path, enabled=True)
    assert s.enabled() is True
    s.set_enabled(False, by="web")
    assert s.enabled() is False


def test_job_roundtrip(tmp_path):
    s = _store(tmp_path)
    job = s.submit("wake")
    got = s.next_job()
    assert got["id"] == job and got["kind"] == "wake" and s.next_job() is None
    s.finish_job(job, _speech(1.0), ctx_samples=160)
    info, audio = s.wait_result(job, 1.0)
    assert info["ctx_samples"] == 160 and len(audio) == len(_speech(1.0))


def test_wait_result_timeout_cancels_request(tmp_path):
    s = _store(tmp_path)
    job = s.submit("enroll")
    assert s.wait_result(job, 0.2) is None
    assert s.next_job() is None          # edge sẽ không thu muộn


def test_expired_job_ignored(tmp_path):
    s = _store(tmp_path)
    s.submit("wake")
    for p in s.jobs_dir.glob("req_*.json"):
        p.write_text(p.read_text(encoding="utf-8").replace('"expires": ', '"expires": 1, "x": '), encoding="utf-8")
    assert s.next_job() is None


def test_session_and_templates(tmp_path):
    s = _store(tmp_path)
    for i in range(1, 4):
        s.save_clip("Đức Anh", "wake", i, _speech(1.0 + 0.1 * i), ctx_samples=1600)
    s.save_clip("Đức Anh", "enroll", 2, _speech(3.0))
    assert s.session_status("Đức Anh") == {"enroll": [2], "wake": [1, 2, 3]}
    enroll, wake, segs = s.load_session("Đức Anh")
    assert len(enroll) == 1 and len(wake) == 3 and len(segs[0]) == len(wake[0]) - 1600
    assert s.install_templates("Đức Anh", segs) == 3
    assert sorted(p.name for p in s.enrolled_templates_dir.glob("*.wav")) == [
        "duc_anh_1.wav", "duc_anh_2.wav", "duc_anh_3.wav"]
    s.remove_templates("Đức Anh")
    assert s.templates_signature() == ()
    s.clear_session("Đức Anh")
    assert s.session_status("Đức Anh") == {"enroll": [], "wake": []}


def test_check_clip_and_wake_text():
    assert check_clip("wake", None)
    assert "nhỏ" in check_clip("wake", (_speech(1.0) // 30).astype(np.int16))
    assert "vỡ" in check_clip("wake", np.full(16000, 32767, np.int16))
    assert "ngắn" in check_clip("enroll", _speech(1.0))
    assert check_clip("enroll", _speech(3.0)) == ""
    assert wake_text_ok("hét ta ơi") and wake_text_ok("Hesta") and not wake_text_ok("bật đèn")
    assert slugify("Đức Anh!") == "duc_anh" and slugify("!!!") == "user"


# ---------------------------------------------------------------- edge
def test_edge_records_job_for_web(tmp_path):
    s = _store(tmp_path)
    job = s.submit("wake")
    mic = FakeMic(_silence(0.5), _speech(0.8), _silence(0.8))
    r = _runner(mic, [], [])
    r.admin = s
    r.step_idle()                     # nhận yêu cầu → thu câu → trả kết quả, không xử lý như wake
    info, audio = s.wait_result(job, 1.0)
    assert info["error"] == "" and len(audio) >= len(_speech(0.8))
    assert r.client.sent == [] and s.edge_online()


def test_edge_job_timeout_reports(tmp_path):
    s = _store(tmp_path)
    job = s.submit("enroll", start_timeout_s=1.0)
    mic = FakeMic(_silence(1.5))
    r = _runner(mic, [], [])
    r.admin = s
    r.step_idle()
    info, audio = s.wait_result(job, 1.0)
    assert info["error"] == "timeout" and audio is None


def test_hold_expires_and_releases(tmp_path):
    s = _store(tmp_path)
    assert not s.held()
    s.hold(30)
    assert s.held()
    s.release()
    assert not s.held()
    s.hold(-1)                        # đã hết hạn
    assert not s.held()


def test_edge_ignores_wake_while_enrolling(tmp_path):
    s = _store(tmp_path)
    s.hold(30)
    mic = FakeMic(_silence(0.3), _speech(1.5), _silence(0.6))
    r = _runner(mic, ["Hesta bật đèn"], ["Hesta ơi bật đèn phòng khách"])
    r.admin = s
    r.step_idle()                     # câu gọi lọt vào giữa các bước thu mẫu → bỏ qua
    assert r.client.sent == []

    s.release()                       # đối chứng: hết thu mẫu thì cùng câu đó được xử lý
    mic = FakeMic(_silence(0.3), _speech(1.5), _silence(0.6))
    r = _runner(mic, ["Hesta bật đèn"], ["Hesta ơi bật đèn phòng khách"])
    r.admin = s
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]


def test_edge_toggle_from_web(tmp_path):
    s = _store(tmp_path, enabled=False)
    r = _runner(FakeMic(), [], [])
    obj = object.__new__(SpeakerVerifier)
    obj.config = SpeakerVerifyConfig(store_path=str(tmp_path / "vp.json"))
    obj._store = {}
    r._speaker_obj, r.admin = obj, s
    r.sync_admin_settings()
    assert r.speaker is None
    s.set_enabled(True)
    r.sync_admin_settings()
    assert r.speaker is obj


# ---------------------------------------------------------------- API
def _embedder(x):
    seed = int(round(float(np.abs(x).max()) * 100))
    return np.random.default_rng(seed).normal(size=16) + np.random.default_rng().normal(scale=0.02, size=16)


class _FakeSTT:
    def transcribe(self, audio):
        return STTResult(text="hét ta ơi xin chào tôi là chủ nhà", duration_ms=1.0)


@pytest.fixture
def api(tmp_path, monkeypatch):
    store = _store(tmp_path)
    cfg = SpeakerVerifyConfig(enabled=True, store_path=str(tmp_path / "data" / "vp.json"),
                              wake_print_threshold=0.8, max_wake_clips=20)
    ver = SpeakerVerifier(cfg, embedder=_embedder)
    monkeypatch.setattr(speaker_api._state, "store", store)
    monkeypatch.setattr(speaker_api._state, "verifier", ver)
    from app.voice_access import VoiceAccessStore
    monkeypatch.setattr(speaker_api._state, "access", VoiceAccessStore(tmp_path / "data" / "voice_access.json"))
    roles = {"owner-token": {HOME: "OWNER"}, "member-token": {HOME: "MEMBER"}}

    async def fake_roles(auth):
        return roles.get(auth.replace("Bearer ", ""), {})

    monkeypatch.setattr(speaker_api, "fetch_home_roles", fake_roles)
    monkeypatch.delenv("HESTA_HOME_ID", raising=False)

    stop = threading.Event()

    def fake_edge():               # trả lời mọi yêu cầu thu bằng một câu "giọng chủ nhà"
        while not stop.is_set():
            store.touch_heartbeat()
            job = store.next_job()
            if job:
                n = 3.0 if job["kind"] == "enroll" else 1.0
                store.finish_job(job["id"], np.concatenate([_silence(0.4), _speech(n)]), ctx_samples=6400)
            time.sleep(0.02)

    th = threading.Thread(target=fake_edge, daemon=True)
    th.start()
    app = FastAPI()
    app.include_router(speaker_api.build_router(get_stt=lambda: _FakeSTT()))
    client = TestClient(app)
    yield client, store, ver
    stop.set()
    th.join(1)


OWNER = {"Authorization": "Bearer owner-token"}
MEMBER = {"Authorization": "Bearer member-token"}


def test_api_requires_login_and_owner(api):
    client, store, _ = api
    assert client.get("/api/voice/speaker", params={"homeId": HOME}).status_code == 401
    r = client.get("/api/voice/speaker", params={"homeId": HOME}, headers=MEMBER)
    assert r.status_code == 200 and r.json()["canManage"] is False
    assert client.put("/api/voice/speaker/enabled", json={"homeId": HOME, "enabled": True},
                      headers=MEMBER).status_code == 403
    assert client.get("/api/voice/speaker", params={"homeId": "other"}, headers=OWNER).status_code == 403


def test_api_pi_bound_to_home(api, monkeypatch):
    client, _, _ = api
    monkeypatch.setenv("HESTA_HOME_ID", "home-2")
    assert client.get("/api/voice/speaker", params={"homeId": HOME}, headers=OWNER).status_code == 403


def test_api_toggle(api):
    client, store, _ = api
    r = client.put("/api/voice/speaker/enabled", json={"homeId": HOME, "enabled": True}, headers=OWNER)
    assert r.status_code == 200 and store.enabled() is True
    body = client.get("/api/voice/speaker", params={"homeId": HOME}, headers=OWNER).json()
    assert body["enabled"] is True and body["canManage"] is True and body["edgeOnline"] is True
    assert len(body["prompts"]["enroll"]) == 3 and len(body["prompts"]["wake"]) == 5


def test_api_full_enrollment_then_test_and_remove(api):
    client, store, ver = api
    r = client.post("/api/voice/speaker/enroll/finish", json={"homeId": HOME, "name": "Đức"}, headers=OWNER)
    assert r.status_code == 400                       # chưa thu câu nào
    for i in range(1, 4):
        r = client.post("/api/voice/speaker/capture",
                        json={"homeId": HOME, "name": "Đức", "kind": "enroll", "index": i}, headers=OWNER)
        assert r.json()["ok"], r.json()
    for i in range(1, 6):
        r = client.post("/api/voice/speaker/capture",
                        json={"homeId": HOME, "name": "Đức", "kind": "wake", "index": i}, headers=OWNER)
        assert r.json()["ok"], r.json()
    assert client.get("/api/voice/speaker/session", params={"homeId": HOME, "name": "Đức"},
                      headers=OWNER).json() == {"enroll": [1, 2, 3], "wake": [1, 2, 3, 4, 5]}
    assert store.held()                               # đang thu mẫu → edge tạm bỏ qua câu gọi
    r = client.post("/api/voice/speaker/enroll/finish", json={"homeId": HOME, "name": "Đức"}, headers=OWNER)
    body = r.json()
    assert r.status_code == 200 and body["clips"] == 3 and body["wakeClips"] == 5 and body["templates"] == 3
    assert body["selfScoreMin"] > 0.8 and ver.speakers == ["Đức"]
    assert store.session_status("Đức") == {"enroll": [], "wake": []}
    assert not store.held()                           # lưu xong → nghe lệnh lại ngay

    t = client.post("/api/voice/speaker/test", json={"homeId": HOME}, headers=MEMBER).json()
    assert t["ok"] and t["accepted"] and t["speaker"] == "Đức"

    people = client.get("/api/voice/speaker", params={"homeId": HOME}, headers=OWNER).json()["people"]
    assert people[0]["name"] == "Đức" and people[0]["wakeClips"] == 5
    assert client.delete("/api/voice/speaker/people/Đức", params={"homeId": HOME},
                         headers=OWNER).status_code == 200
    assert ver.speakers == [] and store.templates_signature() == ()


def test_api_capture_rejects_bad_input(api):
    client, _, _ = api
    assert client.post("/api/voice/speaker/capture", json={"homeId": HOME, "name": "Đức", "kind": "wake",
                                                            "index": 99}, headers=OWNER).status_code == 400
    assert client.post("/api/voice/speaker/capture", json={"homeId": HOME, "name": " ", "kind": "enroll",
                                                            "index": 1}, headers=OWNER).status_code == 400


def test_api_limits_owner_count(api):
    client, store, ver = api
    clip = np.concatenate([_silence(0.4), _speech(3.0)])
    for i in range(speaker_api.MAX_PEOPLE):
        ver.enroll(f"p{i}", [clip])
    body = client.get("/api/voice/speaker", params={"homeId": HOME}, headers=OWNER).json()
    assert body["maxPeople"] == speaker_api.MAX_PEOPLE == 5 and len(body["people"]) == 5
    # người thứ 6: chặn ngay câu thu đầu tiên và cả khi lưu
    r = client.post("/api/voice/speaker/capture",
                    json={"homeId": HOME, "name": "Mới", "kind": "enroll", "index": 1}, headers=OWNER)
    assert r.status_code == 409 and "5 giọng" in r.json()["detail"]
    r = client.post("/api/voice/speaker/enroll/finish", json={"homeId": HOME, "name": "Mới"}, headers=OWNER)
    assert r.status_code == 409
    # thu lại giọng của người đã có vẫn được
    r = client.post("/api/voice/speaker/capture",
                    json={"homeId": HOME, "name": "p0", "kind": "enroll", "index": 1}, headers=OWNER)
    assert r.status_code == 200 and r.json()["ok"]
    # xóa bớt 1 người → thêm người mới được
    assert client.delete("/api/voice/speaker/people/p4", params={"homeId": HOME},
                         headers=OWNER).status_code == 200
    r = client.post("/api/voice/speaker/capture",
                    json={"homeId": HOME, "name": "Mới", "kind": "enroll", "index": 1}, headers=OWNER)
    assert r.status_code == 200


def test_api_voice_access_roundtrip(api):
    client, store, ver = api
    clip = np.concatenate([_silence(0.4), _speech(3.0)])
    ver.enroll("Việt", [clip])
    q = {"homeId": HOME, "name": "Việt"}
    # mặc định: toàn quyền
    r = client.get("/api/voice/speaker/access", params=q, headers=OWNER)
    assert r.status_code == 200 and r.json()["scope"] == "ALL"
    body = {"homeId": HOME, "name": "Việt", "scope": "CUSTOM",
            "rooms": [{"roomId": "room-pk", "level": "CONTROL"}, {"roomId": "room-pn", "level": "NONE"}],
            "devices": [{"deviceId": "ac-pn", "level": "VIEW"}]}
    # thành viên không phải chủ nhà: không xem, không sửa được
    assert client.get("/api/voice/speaker/access", params=q, headers=MEMBER).status_code == 403
    assert client.put("/api/voice/speaker/access", json=body, headers=MEMBER).status_code == 403
    r = client.put("/api/voice/speaker/access", json=body, headers=OWNER)
    assert r.status_code == 200 and r.json()["scope"] == "CUSTOM"
    got = client.get("/api/voice/speaker/access", params=q, headers=OWNER).json()
    assert {x["roomId"]: x["level"] for x in got["rooms"]} == {"room-pk": "CONTROL", "room-pn": "NONE"}
    assert got["devices"] == [{"deviceId": "ac-pn", "level": "VIEW"}]
    people = client.get("/api/voice/speaker", params={"homeId": HOME}, headers=OWNER).json()["people"]
    assert [p["accessScope"] for p in people if p["name"] == "Việt"] == ["CUSTOM"]
    # dữ liệu sai → 400; người chưa đăng ký → 404
    bad = dict(body, rooms=[{"roomId": "room-pk", "level": "ADMIN"}])
    assert client.put("/api/voice/speaker/access", json=bad, headers=OWNER).status_code == 400
    assert client.put("/api/voice/speaker/access", json=dict(body, name="Ai"), headers=OWNER).status_code == 404
    # xóa giọng → xóa luôn phân quyền
    assert client.delete("/api/voice/speaker/people/Việt", params={"homeId": HOME}, headers=OWNER).status_code == 200
    assert speaker_api.get_access_store().get("Việt") is None


def test_api_edge_offline(tmp_path, monkeypatch):
    store = _store(tmp_path)
    monkeypatch.setattr(speaker_api._state, "store", store)

    async def fake_roles(auth):
        return {HOME: "OWNER"}

    monkeypatch.setattr(speaker_api, "fetch_home_roles", fake_roles)
    app = FastAPI()
    app.include_router(speaker_api.build_router())
    r = TestClient(app).post("/api/voice/speaker/test", json={"homeId": HOME}, headers=OWNER)
    assert r.status_code == 503
