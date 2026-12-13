"""Speaker verification: store, enroll, accept/reject logic (fake embedder, no model)."""

import numpy as np
import pytest

from app.speaker_verify import SpeakerVerifier, SpeakerVerifyConfig

SR = 16000


def _voice(seed: int, n: float = 1.5) -> np.ndarray:
    """Fake 'voice': the embedder reads the seed back from the first sample."""
    a = np.zeros(int(n * SR), dtype=np.float32)
    a[0] = seed / 100.0
    return a


def _embedder(x: np.ndarray) -> np.ndarray:
    seed = int(round(float(x[0]) * 100))
    rng = np.random.default_rng(seed)
    base = rng.normal(size=16)
    return base + np.random.default_rng().normal(scale=0.05, size=16)  # same voice ≈ same vector


@pytest.fixture
def ver(tmp_path):
    cfg = SpeakerVerifyConfig(enabled=True, store_path=str(tmp_path / "vp.json"), threshold=0.8)
    return SpeakerVerifier(cfg, embedder=_embedder)


def test_no_speakers_rejects(ver):
    r = ver.verify(_voice(1))
    assert not r.accepted and "đăng ký" in r.reason


def test_enroll_and_accept_owner(ver):
    assert ver.enroll("Đức", [_voice(1), _voice(1), _voice(1)]) == 3
    r = ver.verify(_voice(1))
    assert r.accepted and r.speaker == "Đức" and r.score > 0.9


def test_reject_stranger(ver):
    ver.enroll("Đức", [_voice(1)] * 3)
    r = ver.verify(_voice(7))
    assert not r.accepted and r.speaker is None


def test_multiple_users_pick_right_one(ver):
    ver.enroll("Đức", [_voice(1)] * 3)
    ver.enroll("Mẹ", [_voice(2)] * 3)
    assert ver.verify(_voice(2)).speaker == "Mẹ"
    assert ver.verify(_voice(1)).speaker == "Đức"


def test_too_short_is_rejected(ver):
    ver.enroll("Đức", [_voice(1)] * 3)
    r = ver.verify(_voice(1, n=0.3))
    assert not r.accepted and "ngắn" in r.reason


def test_store_persists_and_remove(ver, tmp_path):
    ver.enroll("Đức", [_voice(1)] * 3)
    again = SpeakerVerifier(ver.config, embedder=_embedder)
    assert again.speakers == ["Đức"] and again.verify(_voice(1)).accepted
    assert again.remove("Đức") and not again.has_speakers()
    assert not SpeakerVerifier(ver.config, embedder=_embedder).has_speakers()


def test_enroll_rejects_short_or_empty_name(ver):
    with pytest.raises(ValueError):
        ver.enroll("Đức", [_voice(1, n=0.2)])
    with pytest.raises(ValueError):
        ver.enroll("  ", [_voice(1)])


def test_enroll_caps_clip_count(ver):
    ver.config.max_enroll_clips = 4
    ver.enroll("Đức", [_voice(1)] * 3)
    assert ver.enroll("Đức", [_voice(1)] * 3) == 4


def test_wake_print_used_for_wake_check(ver):
    # câu thường của Đức = giọng 1, câu "Hét ta ơi" của Đức = "giọng" 5 (khác hẳn mẫu câu thường)
    ver.enroll("Đức", [_voice(1)] * 3)
    assert not ver.verify_wake(_voice(5)).accepted          # chưa có mẫu wake → so mẫu câu thường
    assert ver.enroll("Đức", [_voice(5)] * 4, wake=True) == 4
    r = ver.verify_wake(_voice(5))
    assert r.accepted and r.speaker == "Đức"
    assert not ver.verify_wake(_voice(9)).accepted          # người lạ
    assert ver.verify(_voice(1)).accepted                    # câu lệnh vẫn dùng mẫu câu thường


def test_wake_enroll_requires_main_enrollment(ver):
    with pytest.raises(ValueError):
        ver.enroll("Lạ", [_voice(5)] * 3, wake=True)


def test_learn_wake_adds_to_wake_profile_with_cap(tmp_path):
    cfg = SpeakerVerifyConfig(enabled=True, store_path=str(tmp_path / "vp.json"), threshold=0.8,
                              wake_print_threshold=0.8, max_learned_wake=2)
    v = SpeakerVerifier(cfg, embedder=_embedder)
    assert v.learn_wake("Đức", np.ones(16)) == 0          # chưa đăng ký → không học
    v.enroll("Đức", [_voice(1), _voice(1)])
    v.enroll("Đức", [_voice(1)], wake=True)
    r = v.verify_wake(_voice(1))
    assert r.accepted and r.embedding is not None
    for _ in range(3):
        n = v.learn_wake("Đức", r.embedding)
    assert n == 2                                           # giữ tối đa max_learned_wake
    v2 = SpeakerVerifier(cfg, embedder=_embedder)          # đã lưu xuống file
    assert len(v2._store["Đức"]["learned_wake"]) == 2 and len(v2._store["Đức"]["wake_embeddings"]) == 1
    v.remove("Đức")
    assert v.learn_wake("Đức", r.embedding) == 0
