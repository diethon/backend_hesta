"""Chế độ TTS 'gtts' (Đức chọn giữ giọng Google): 1 giọng duy nhất + cache xuống đĩa."""

import asyncio

from app.tts_manager import TTSManager


def _mgr(tmp_path):
    m = TTSManager(cache_dir=tmp_path / "cache", bundled_dir=tmp_path / "bundled", primary_engine="gtts")
    (tmp_path / "cache").mkdir(exist_ok=True)
    calls = []

    async def fake_gtts(text, timeout_sec=3.5):
        calls.append(text)
        return b"\xff\xf3GTTS:" + text.encode("utf-8")

    m.synthesize_gtts = fake_gtts
    return m, calls


def test_gtts_cached_to_disk_and_survives_restart(tmp_path):
    m, calls = _mgr(tmp_path)
    a = asyncio.run(m.synthesize("Dạ, Hét ta nghe", fast_mode=True))
    b = asyncio.run(m.synthesize("Dạ, Hét ta nghe", fast_mode=True))
    assert a == b and len(calls) == 1
    assert list((tmp_path / "cache").glob("*.mp3"))  # đã lưu đĩa

    m2, calls2 = _mgr(tmp_path)  # "khởi động lại server"
    c = asyncio.run(m2.synthesize("Dạ, Hét ta nghe", fast_mode=True))
    assert c == a and calls2 == []


def test_gtts_mode_does_not_mix_hoaimy_cache(tmp_path):
    m, _ = _mgr(tmp_path)
    m.save_to_cache("Đã bật đèn", "vi-VN-HoaiMyNeural", b"\xff\xf3HOAIMY", persist_disk=False)
    # server gọi get_cached_audio(msg) với giọng mặc định → ở chế độ gtts không được trả file Hoài My
    assert m.get_cached_audio("Đã bật đèn") is None
    out = asyncio.run(m.synthesize("Đã bật đèn", fast_mode=True))
    assert out.startswith(b"\xff\xf3GTTS")
