"""Test app/wake_word.py — so khớp 'Hesta' trên transcript, không cần model."""

import numpy as np
import pytest

from app.stt import STTResult
from app.wake_word import WakeWordConfig, WakeWordMatcher, WakeWordSpotter


@pytest.fixture
def matcher():
    return WakeWordMatcher()


@pytest.mark.parametrize("text", [
    "Hesta", "Hesta ơi", "hesta ơi.", "HESTA!", "Hét ta ơi", "Hê sta", "Hét-ta",
    "Esta ơi", "Hesta à", "À, Hesta ơi", "Này Hesta", "Hetta", "Hestar ơi", "Hasta",
])
def test_wake_variants_match(matcher, text):
    assert matcher.match(text) is not None


@pytest.mark.parametrize("text", [
    "", "bật đèn phòng khách", "hết rồi", "tắt quạt", "phiếu đi", "fiesta",
    "hôm nay trời đẹp", "cho tôi hỏi Hesta",  # wake word giữa câu → không tính
    "hết",
])
def test_non_wake_rejected(matcher, text):
    assert matcher.match(text) is None


def test_remainder_strips_oi_and_keeps_diacritics(matcher):
    m = matcher.match("Hesta ơi, bật đèn phòng ngủ master")
    assert m.remainder == "bật đèn phòng ngủ master"


def test_remainder_empty_for_wake_only(matcher):
    assert matcher.match("Hesta ơi.").remainder == ""


def test_strip_wake_passthrough(matcher):
    assert matcher.strip_wake("tắt quạt") == "tắt quạt"
    assert matcher.strip_wake("Hét ta tắt quạt") == "tắt quạt"


class FakeSTT:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def transcribe(self, audio):
        self.calls.append(len(audio))
        return STTResult(text=self.text, duration_ms=12.0)


def _audio(seconds):
    return np.zeros(int(16000 * seconds), dtype=np.int16)


def test_spotter_skips_too_short_and_too_long():
    stt = FakeSTT("Hesta")
    sp = WakeWordSpotter(stt, WakeWordConfig())
    assert sp.check(_audio(0.1)) is None
    assert sp.check(_audio(9.0)) is None
    assert stt.calls == []
    assert sp.stats["skipped_len"] == 2


def test_spotter_only_sends_check_window():
    stt = FakeSTT("Hesta ơi")
    sp = WakeWordSpotter(stt, WakeWordConfig(check_window_s=2.0))
    m = sp.check(_audio(5.0))
    assert m is not None and m.stt_ms == 12.0
    assert stt.calls == [32000]


def test_spotter_cooldown():
    stt = FakeSTT("Hesta")
    sp = WakeWordSpotter(stt, WakeWordConfig(cooldown_s=10))
    assert sp.check(_audio(1.0)) is not None
    assert sp.check(_audio(1.0)) is None


def test_spotter_no_match():
    sp = WakeWordSpotter(FakeSTT("bật đèn"), WakeWordConfig())
    assert sp.check(_audio(1.0)) is None


def test_hallucinated_repeat_rejected(matcher):
    assert matcher.looks_hallucinated("Hesta Hesta Hesta Hesta Hesta He")
    assert not matcher.looks_hallucinated("Hesta ơi")
    assert not matcher.looks_hallucinated("Hesta ơi bật đèn phòng khách")


def test_spotter_rejects_hallucination():
    sp = WakeWordSpotter(FakeSTT("Hesta Hesta Hesta Hesta"), WakeWordConfig())
    assert sp.check(_audio(1.0)) is None
    assert sp.stats["hallucinated"] == 1


def test_wake_stt_has_no_prompt_bias():
    from app.edge_runner import build_configs
    c = build_configs({})
    assert c["wake_stt"].initial_prompt is None and c["wake_stt"].hotwords is None
    assert c["wake_stt"].max_new_tokens == 12


# Transcript thật của Whisper tiny khi nói "Hesta ơi" qua mic AB13X (laptop, 2026-12-01)
@pytest.mark.parametrize("text", ["Hết bà", "Hẹp bào!", "Hẹp bà", "Hẹp bói", "Hết ta", "Hẹn bà", "Hẹt bà đi"])
def test_phonetic_whisper_mishearings_match(matcher, text):
    assert matcher.match(text) is not None


@pytest.mark.parametrize("text", [
    "Mà chẳng đời", "Vào mọi người.", "Hãy bỏ lỡ những", "Bà hội", "Bà hình",
    "Hãy tụi tất cả", "hết bạn rồi", "hẹn bạn nhé", "hết tiền rồi",
])
def test_phonetic_normal_speech_rejected(matcher, text):
    assert matcher.match(text) is None


def test_phonetic_remainder(matcher):
    assert matcher.match("Hẹp bà ơi bật đèn phòng khách").remainder == "bật đèn phòng khách"
    assert matcher.match("Hẹt bà đi").remainder == ""
