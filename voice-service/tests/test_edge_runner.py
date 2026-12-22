"""Test app/edge_runner.py bằng mic/STT/server/loa giả (không cần phần cứng)."""

import base64
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
import yaml

from app.audio_gate import AudioGateConfig
from app.edge_runner import (
    EdgeConfig,
    EdgeRunner,
    build_configs,
    decode_audio_data,
)
from app.stt import STTResult
from app.wake_word import WakeWordConfig

CONFIG = Path(__file__).resolve().parent.parent / "config" / "voice_config.yaml"
CHUNK = 1280  # 80ms @16k


def _speech(seconds):
    """Giọng giả: âm hữu thanh 150 Hz + họa âm (vượt RMS gate và kiểm tra hữu thanh)."""
    n = int(16000 * seconds) // CHUNK * CHUNK
    t = np.arange(n) / 16000
    return (3000 * (np.sin(2 * np.pi * 150 * t) + 0.5 * np.sin(2 * np.pi * 300 * t))).astype(np.int16)


def _clicks(seconds):
    """Tiếng gõ phím giả: xung ngắn, to, không có cao độ."""
    n = int(16000 * seconds) // CHUNK * CHUNK
    a = np.zeros(n)
    rng = np.random.default_rng(3)
    for p in range(800, n - 200, 1600):
        a[p:p + 128] = rng.normal(0, 9000, 128) * np.exp(-np.arange(128) / 40)
    return a.astype(np.int16)


def _silence(seconds):
    n = int(16000 * seconds) // CHUNK * CHUNK
    return np.zeros(n, dtype=np.int16)


class FakeMic:
    def __init__(self, *segments):
        audio = np.concatenate(segments) if segments else np.zeros(0, np.int16)
        self.chunks = [audio[i:i + CHUNK] for i in range(0, len(audio), CHUNK)]
        self.mute_count = 0
        self.empty_reads = 0
        self.on_exhausted = None

    def read(self, timeout=1.0):
        if self.chunks:
            return self.chunks.pop(0)
        self.empty_reads += 1
        if self.empty_reads > 50 and self.on_exhausted:
            self.on_exhausted()  # tránh treo test khi IDLE chờ vô hạn
        return None

    @contextmanager
    def muted(self):
        self.mute_count += 1
        yield


class FakeSTT:
    def __init__(self, texts):
        self.texts = list(texts)
        self.calls = 0
        self.is_loaded = True

    def transcribe(self, audio):
        self.calls += 1
        return STTResult(text=self.texts.pop(0) if self.texts else "", duration_ms=1.0)

    def load_model(self):
        self.is_loaded = True

    def unload_model(self):
        self.is_loaded = False


class FakeClient:
    def __init__(self, responses=None):
        self.sent = []
        self.speakers = []
        self.responses = list(responses or [])

    def process(self, text, home_id="", speaker=""):
        self.sent.append(text)
        self.speakers.append(speaker)
        if self.responses:
            return self.responses.pop(0)
        return {"success": True, "message": "ok",
                "audioData": "data:audio/mpeg;base64," + base64.b64encode(b"RESP").decode()}

    def tts(self, text):
        return b"READY"

    def fetch(self, path):
        return b""


class FakePlayer:
    def __init__(self):
        self.played = []

    def play(self, data):
        self.played.append(data)


def _runner(mic, wake_texts, cmd_texts, client=None):
    gate = AudioGateConfig(rms_threshold=200, min_speech_ms=60, max_silence_ms=480,
                           chunk_ms=80, preroll_ms=240)
    edge = EdgeConfig(playback_tail_ms=0, listen_timeout_s=1.0, command_max_silence_ms=480)
    r = EdgeRunner(mic, FakeSTT(wake_texts), FakeSTT(cmd_texts), client or FakeClient(),
                   FakePlayer(), edge, WakeWordConfig(cooldown_s=0), gate)
    mic.on_exhausted = r.stop
    return r


def test_wake_then_command():
    mic = FakeMic(_silence(0.5), _speech(0.7), _silence(0.6),
                  _speech(1.2), _silence(0.6))
    r = _runner(mic, ["Hesta ơi"], ["bật đèn phòng khách"])
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.player.played == [b"READY", b"RESP"]
    assert mic.mute_count == 2


def test_one_shot_sentence():
    mic = FakeMic(_silence(0.3), _speech(1.5), _silence(0.6))
    r = _runner(mic, ["Hesta bật đèn"], ["Hesta ơi bật đèn phòng khách"])
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.player.played == [b"RESP"]  # không phát "Hesta nghe"


def test_non_wake_speech_ignored():
    mic = FakeMic(_speech(1.0), _silence(0.6))
    r = _runner(mic, ["bật đèn"], [])
    r.step_idle()
    assert r.client.sent == [] and r.player.played == []


def test_long_speech_skips_whisper():
    mic = FakeMic(_speech(9.0), _silence(0.6))
    r = _runner(mic, ["Hesta"], [])
    r.step_idle()
    assert r.wake_stt.calls == 0
    assert r._stop.is_set()  # đã chạy hết mic, không có đoạn nào gửi Whisper


def test_after_long_speech_next_wake_still_works():
    mic = FakeMic(_speech(9.0), _silence(0.6), _speech(0.7), _silence(0.6), _silence(1.5))
    r = _runner(mic, ["Hesta"], [])
    r.step_idle()
    assert r.wake_stt.calls == 1
    assert r.player.played == [b"READY"]


def test_command_timeout_returns_to_idle():
    mic = FakeMic(_speech(0.7), _silence(0.6), _silence(1.5))
    r = _runner(mic, ["Hesta"], [])
    r.step_idle()
    assert r.client.sent == []
    assert r.player.played == [b"READY"]


def test_follow_up_listens_again_without_wake():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.0), _silence(0.6),
                  _speech(1.0), _silence(0.6))
    client = FakeClient([
        {"success": False, "message": "Phòng nào?", "needsFollowUp": True},
        {"success": True, "message": "ok"},
    ])
    r = _runner(mic, ["Hesta"], ["bật đèn", "phòng khách"], client)
    r.step_idle()
    assert client.sent == ["bật đèn", "phòng khách"]


def test_idle_unload_command_model():
    r = _runner(FakeMic(), [], [])
    r.cfg.command_idle_unload_s = 0.001
    r._command_last_used -= 1
    r._maybe_unload_command_model()
    assert not r.command_stt.is_loaded


def test_decode_audio_data():
    assert decode_audio_data("data:audio/mpeg;base64," + base64.b64encode(b"x").decode()) == b"x"
    assert decode_audio_data(None) == b""
    assert decode_audio_data("garbage") == b""


def test_build_configs_from_real_yaml():
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    c = build_configs(raw)
    assert c["wake_stt"].model_size == "tiny" and c["wake_stt"].beam_size == 1
    assert c["wake_stt"].initial_prompt is None
    if c["command_stt"].engine == "sherpa_zipformer":
        assert c["command_stt"].model_dir
        assert c["command_stt"].initial_prompt is None
    else:
        assert c["command_stt"].model_size == raw["stt"]["model_size"]
        assert c["command_stt"].initial_prompt == raw["stt"]["initial_prompt"]
        assert c["command_stt"].hotwords is None  # tránh vượt 448 token khi đi cùng initial_prompt
    assert c["command_stt"].cpu_threads == 2
    assert c["gate"].chunk_ms == c["mic"].chunk_ms == 80
    assert c["gate"].rms_threshold == raw["audio_gate"]["rms_threshold"]
    assert isinstance(c["mic"].device, str) and c["mic"].device  # "USB" (Pi) hoặc "Realtek" khi test laptop
    assert isinstance(c["wake"].variants, tuple)


def test_build_configs_without_edge_sections():
    c = build_configs({"stt": {"model_size": "base"}})
    assert c["command_stt"].model_size == "base"
    assert c["edge"].server_url.startswith("http://127.0.0.1")


class FakeTemplate:
    """Giả TemplateWakeDetector: wake nếu đoạn dài >= min_s, wake kết thúc ở end_s."""
    ready = True

    def __init__(self, end_s=0.5, min_s=0.4):
        self.end_s, self.min_s, self.calls = end_s, min_s, 0

    def check(self, audio):
        from app.wake_template import TemplateMatch
        self.calls += 1
        if len(audio) / 16000 < self.min_s:
            return None
        return TemplateMatch(score=5.0, template="hesta/0.wav", end_sample=int(self.end_s * 16000))


def _template_runner(mic, cmd_texts, tpl, client=None):
    r = _runner(mic, [], cmd_texts, client)
    r.template = tpl
    return r


def test_template_wake_then_command_no_whisper_for_wake():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.step_idle()
    assert r.wake_stt.calls == 0
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.player.played == [b"READY", b"RESP"]


def test_template_one_shot_uses_audio_after_wake():
    mic = FakeMic(_speech(2.0), _silence(0.6))
    r = _template_runner(mic, ["hec ta bật đèn phòng khách"], FakeTemplate(end_s=0.5))
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.player.played == [b"RESP"]
    assert r.command_stt.calls == 1   # lớp 2 dùng luôn văn bản làm lệnh, không STT lần 2


def test_template_short_tail_is_not_one_shot():
    # "Hesta ơi": phần sau wake ngắn → phát "Hesta nghe" rồi chờ lệnh
    mic = FakeMic(_speech(0.8), _silence(0.6), _silence(1.5))
    r = _template_runner(mic, ["he ta ơi"], FakeTemplate(end_s=0.5))
    r.step_idle()
    assert r.player.played == [b"READY"]
    assert r.command_stt.calls == 1   # chỉ lớp 2 xác thực


def test_template_no_match_ignored():
    mic = FakeMic(_speech(0.3), _silence(0.6))
    r = _template_runner(mic, [], FakeTemplate(min_s=5))
    r.step_idle()
    assert r.player.played == [] and r.client.sent == []


def test_build_configs_template_defaults():
    c = build_configs({})
    assert c["engine"] == "template"
    assert c["template"].templates_dir == "wake_templates"


class _SeqTemplate(FakeTemplate):
    def check(self, audio):
        from app.wake_template import TemplateMatch
        self.calls += 1
        if len(audio) / 16000 > 1.2:   # đoạn lệnh dài → không phải wake
            return None
        return TemplateMatch(score=5.0, template="t", end_sample=len(audio))


@pytest.mark.parametrize("second_ok, played, sent", [
    (True, [b"READY", b"READY", b"RESP"], ["bật đèn"]),
    (False, [b"READY"], []),          # người lạ chen "Hét ta ơi" vào phiên → kết thúc, không nhận lệnh
])
def test_rewake_during_listen_checks_speaker(second_ok, played, sent):
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(0.7), _silence(0.6),
                  _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "hectai", "bật đèn"], _SeqTemplate())
    r.speaker = FakeSpeaker([True, second_ok, True])
    r.step_idle()
    assert r.player.played == played and r.client.sent == sent


def test_template_rewake_during_listen_replays_ready():
    # "Hesta ơi" → (đáp) → "Hesta ơi" lần nữa khi đang chờ lệnh → đáp lại → lệnh
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(0.7), _silence(0.6),
                  _speech(1.2), _silence(0.6))

    class SeqTemplate(FakeTemplate):
        def check(self, audio):
            from app.wake_template import TemplateMatch
            self.calls += 1
            if len(audio) / 16000 > 1.2:   # đoạn lệnh dài → không phải wake
                return None
            return TemplateMatch(score=5.0, template="t", end_sample=len(audio))

    r = _template_runner(mic, ["hét ta ơi", "hectai", "bật đèn"], SeqTemplate())
    r.step_idle()
    assert r.player.played == [b"READY", b"READY", b"RESP"]
    assert r.client.sent == ["bật đèn"]


def test_no_audio_in_response_falls_back_to_tts():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    client = FakeClient([{"success": True, "message": "Đã bật đèn"}])
    r = _template_runner(mic, ["hét ta ơi", "bật đèn"], FakeTemplate(), client)
    r.step_idle()
    assert r.player.played == [b"READY", b"READY"]  # FakeClient.tts trả b"READY"


def test_keyboard_clicks_during_listen_skip_whisper():
    mic = FakeMic(_speech(0.7), _silence(0.6), _clicks(1.0), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn"], FakeTemplate())
    r.step_idle()
    assert r.command_stt.calls == 2          # lớp 2 + đoạn giọng thật (tiếng gõ phím không đưa STT)
    assert r.client.sent == ["bật đèn"]


def test_command_gate_waits_longer_pause_than_wake_gate():
    # câu lệnh có khoảng nghỉ 0.6s giữa các từ → không bị cắt đôi khi command_max_silence_ms=800
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(0.5), _silence(0.6), _speech(0.5), _silence(1.0))
    r = _runner(mic, ["Hesta"], ["bật chế độ đi ngủ"])
    r.cmd_gate = type(r.cmd_gate)(__import__("dataclasses").replace(r.cmd_gate.config, max_silence_ms=800))
    r.step_idle()
    assert r.command_stt.calls == 1
    assert r.client.sent == ["bật chế độ đi ngủ"]


def test_whisper_hallucination_dropped():
    from app.edge_runner import _is_whisper_hallucination
    assert _is_whisper_hallucination("Cảm ơn các bạn đã chào tạm biệt.")
    assert _is_whisper_hallucination("Hãy subscribe cho kênh Ghiền Mì Gõ")
    assert not _is_whisper_hallucination("bật đèn phòng khách")


def test_save_command_audio_writes_wav_and_json(tmp_path):
    import json
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn"], FakeTemplate())
    r.cfg.save_command_audio = str(tmp_path / "log")
    r.step_idle()
    wavs = list((tmp_path / "log").glob("*.wav"))
    assert len(wavs) == 1
    info = json.loads(wavs[0].with_suffix(".json").read_text(encoding="utf-8"))
    assert info["whisper"] == "bật đèn" and info["success"] is True


def test_noise_filler_after_wake_is_ignored_silently():
    # Người dùng gọi Hesta xong im lặng, mic chỉ bắt tiếng ù nền STT ra 'ừ' → không gửi server / không báo lỗi
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(0.8), _silence(0.6), _silence(1.5))
    r = _runner(mic, ["Hesta"], ["ừ"])
    r.step_idle()
    assert r.command_stt.calls == 1
    assert r.client.sent == []
    assert r.player.played == [b"READY"]  # chỉ phát âm báo wake, KHÔNG phát "Tôi không hiểu..."


def test_real_short_command_not_filtered_as_noise():
    from app.edge_runner import _is_noise_only
    assert _is_noise_only("ừ")
    assert _is_noise_only("à.")
    assert not _is_noise_only("tắt")
    assert not _is_noise_only("bật")
    assert not _is_noise_only("dừng")
    assert not _is_noise_only("tắt đi")


# --------------------------------------------------------------------------- #
# Lớp 2 xác thực wake (DTW → Zipformer VI) — chống wake nhầm khi nói chuyện thường
# --------------------------------------------------------------------------- #

def test_dtw_false_wake_rejected_by_stt_verify():
    # DTW khớp nhầm câu nói chuyện thường → STT đọc ra câu khác "Hesta" → không wake
    mic = FakeMic(_speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hôm nay trời đẹp quá"], FakeTemplate())
    r.step_idle()
    assert r.player.played == [] and r.client.sent == []
    assert r.wake_stats == {"dtw_hits": 1, "verified": 0, "rejected": 1}


@pytest.mark.parametrize("text", [
    "hét ta ơi", "hec ta ơi", "he ta ơi", "hectai", "hết ta", "Hesta ơi", "à hét ta ơi", "hét ta",
])
def test_verify_accepts_zipformer_variants(text):
    from app.wake_word import WakeVerifyConfig, build_verify_matcher
    assert build_verify_matcher(WakeVerifyConfig()).match(text) is not None


@pytest.mark.parametrize("text", [
    "hôm nay trời đẹp quá", "hết tiền rồi", "hẹn bà mai nhé", "hát ta nghe đi", "anh ấy hét to",
    "hè này đi đâu", "để ta xem", "hết giờ rồi", "", "ừ",
])
def test_verify_rejects_normal_speech(text):
    from app.wake_word import WakeVerifyConfig, build_verify_matcher
    assert build_verify_matcher(WakeVerifyConfig()).match(text) is None


def test_verify_disabled_keeps_dtw_only_behaviour():
    from app.wake_word import WakeVerifyConfig
    mic = FakeMic(_speech(0.8), _silence(0.6), _silence(1.5))
    r = _template_runner(mic, [], FakeTemplate(end_s=0.5))
    r.verifier = None
    r.step_idle()
    assert r.player.played == [b"READY"]
    assert r.command_stt.calls == 0
    assert WakeVerifyConfig(enabled=False).enabled is False


def test_rewake_during_listen_not_triggered_by_command_matching_dtw():
    # Đang chờ lệnh, câu lệnh ngắn bị DTW khớp nhầm → vẫn gửi lệnh (không phát lại âm báo)
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(0.7), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "tắt quạt"], FakeTemplate())
    r.step_idle()
    assert r.player.played == [b"READY", b"RESP"]
    assert r.client.sent == ["tắt quạt"]


def test_build_configs_verify_from_yaml():
    raw = {"wake_word": {"verify": {"enabled": False, "variants": ["hesta", "hetsa"],
                                    "phonetic_patterns": [["^he$", "^ta$"]]}}}
    c = build_configs(raw)
    assert c["verify"].enabled is False
    assert c["verify"].variants == ("hesta", "hetsa")
    assert c["verify"].phonetic_patterns == (("^he$", "^ta$"),)
    real = build_configs(yaml.safe_load(CONFIG.read_text(encoding="utf-8")))
    assert real["verify"].enabled is True and "hectai" in real["verify"].variants
    assert real["verify"].head_ratio == 0.65 and real["verify"].pad_tail_ms == 1000


# --------------------------------------------------------------------------- #
# Loa Bluetooth: chèn im lặng đầu câu khi loa đã ngủ
# --------------------------------------------------------------------------- #

def _fake_mp3(frames=3, header=bytes((0xFF, 0xF3, 0x44, 0xC0))):
    # MPEG-2 Layer III, 32 kbps, 24 kHz, mono (định dạng gTTS) → khung 96 byte
    return b"".join(header + bytes([i + 1]) * 92 for i in range(frames))


def test_mp3_silence_matches_format_and_length():
    from app.edge_runner import mp3_silence
    s = mp3_silence(_fake_mp3(), 300)
    assert len(s) % 96 == 0 and len(s) // 96 == 13      # ceil(0.3s × 24000 / 576)
    assert s[:4] == bytes((0xFF, 0xF3, 0x44, 0xC0)) and not any(s[4:96])
    assert mp3_silence(b"RIFF....WAVEfmt ", 300) == b""    # WAV → không chèn
    assert mp3_silence(_fake_mp3(), 0) == b""


def test_mp3_silence_inserted_after_id3_tag():
    from app.edge_runner import Player
    id3 = b"ID3\x04\x00\x00\x00\x00\x00\x05" + b"x" * 5
    data = id3 + _fake_mp3()
    p = Player(["true"], lead_silence_ms=100)
    out = p.with_lead_silence(data)
    assert out.startswith(id3) and out.endswith(_fake_mp3())
    assert out[len(id3):len(id3) + 4] == bytes((0xFF, 0xF3, 0x44, 0xC0))


def test_lead_silence_only_after_speaker_idle(monkeypatch):
    from app import edge_runner
    p = edge_runner.Player(["true"], lead_silence_ms=300, lead_silence_after_idle_s=3.0)
    data = _fake_mp3()
    assert len(p.with_lead_silence(data)) > len(data)     # lần đầu: loa đang ngủ
    monkeypatch.setattr(p, "_play", lambda d: None)
    p.play(data)
    assert p.with_lead_silence(data) == data               # vừa phát xong → không chèn
    p._last_end -= 5
    assert len(p.with_lead_silence(data)) > len(data)
    assert edge_runner.Player(["true"]).with_lead_silence(data) == data   # mặc định tắt


def test_verify_retries_head_when_full_segment_misheard():
    # Zipformer đọc "Hesta ơi" nói nhanh thành "hết rồi"; phần đầu ("Hes-ta") đọc ra "héc ta" → wake
    mic = FakeMic(_speech(0.8), _silence(0.6), _silence(1.5))
    r = _template_runner(mic, ["hết rồi", "héc ta"], FakeTemplate(end_s=0.5))
    r.step_idle()
    assert r.player.played == [b"READY"]
    assert r.command_stt.calls == 2 and r.client.sent == []
    assert r.wake_stats["verified"] == 1


def test_verify_head_retry_still_rejects_normal_speech():
    mic = FakeMic(_speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hết rồi", "hết"], FakeTemplate())
    r.step_idle()
    assert r.player.played == [] and r.wake_stats["rejected"] == 1


def test_verify_skips_leading_hallucinated_words():
    from app.wake_word import WakeVerifyConfig
    mic = FakeMic(_speech(0.8), _silence(0.6), _silence(1.5))
    r = _template_runner(mic, ["một héc ta"], FakeTemplate(end_s=0.5))
    r.step_idle()
    assert r.player.played == [b"READY"]
    r2 = _template_runner(FakeMic(_speech(0.8), _silence(0.6)), ["a b c héc ta", ""], FakeTemplate())
    r2.step_idle()                      # quá skip_tokens=2 → không wake
    assert r2.player.played == [] and WakeVerifyConfig().skip_tokens == 2


def test_idle_capture_keeps_context_before_segment():
    mic = FakeMic(_silence(1.5), _speech(0.7), _silence(0.6))
    r = _template_runner(mic, [], FakeTemplate())
    audio = r.capture_segment(None, 8.0)
    assert audio is not None
    assert r._last_context is not None and len(r._last_context) == 7 * CHUNK   # 600ms // 80ms
    r.verifier = None
    mic2 = FakeMic(_silence(1.5), _speech(0.7), _silence(0.6))
    r.mic = mic2
    r.capture_segment(None, 8.0)
    assert r._last_context is None                  # lớp 2 tắt → không giữ bộ đệm


def test_verify_stt_shares_loaded_zipformer_with_longer_pad():
    from app.stt import SpeechToText, STTConfig
    cmd = SpeechToText(STTConfig(engine="sherpa_zipformer", pad_head_ms=250, pad_tail_ms=500))
    sentinel = object()
    cmd._sherpa = sentinel
    r = _template_runner(FakeMic(), [], FakeTemplate())
    r.command_stt = cmd
    v = r._verify_stt()
    assert v._sherpa is sentinel and v is not cmd
    assert (v.config.pad_head_ms, v.config.pad_tail_ms) == (500, 1000)
    assert r._verify_stt() is v                     # tạo 1 lần


# --------------------------------------------------------------------------- #
# Xác thực giọng người nói (speaker verification) trong vòng edge
# --------------------------------------------------------------------------- #

class FakeSpeaker:
    """Trả lời theo kịch bản: lần lượt các giá trị accepted của từng lần verify()."""

    def __init__(self, answers, enrolled=True):
        from app.speaker_verify import SpeakerVerifyConfig
        self.config = SpeakerVerifyConfig(enabled=True)
        self.answers = list(answers)
        self.enrolled = enrolled
        self.calls = []

    def has_speakers(self):
        return self.enrolled

    def verify(self, audio, threshold=None):
        from app.speaker_verify import VerifyResult
        self.calls.append((len(audio), threshold))
        ok = self.answers.pop(0) if self.answers else True
        return VerifyResult(ok, "Đức" if ok else None, 0.8 if ok else 0.2)


def test_speaker_owner_wake_and_command_pass():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.speaker = FakeSpeaker([True, True])
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]
    # wake dùng ngưỡng nới, lệnh dùng ngưỡng chính trên (wake + lệnh) ghép lại
    (wake_len, wake_thr), (cmd_len, cmd_thr) = r.speaker.calls
    assert wake_thr == r.speaker.config.wake_threshold and cmd_thr is None
    assert cmd_len > wake_len


def test_speaker_stranger_wake_is_silently_ignored():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.speaker = FakeSpeaker([False])
    r.step_idle()
    assert r.client.sent == [] and r.player.played == []
    assert r.speaker_stats["wake_rejected"] == 1


def test_speaker_stranger_command_rejected_with_message():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "mở cửa cuốn"], FakeTemplate())
    r.speaker = FakeSpeaker([True, False])
    r.step_idle()
    assert r.client.sent == []                       # lệnh không tới server
    assert r.player.played == [b"READY", b"READY"]   # "Dạ" rồi câu từ chối (FakeClient.tts)
    assert r.speaker_stats["cmd_rejected"] == 1


def test_speaker_one_shot_checks_whole_segment_once():
    mic = FakeMic(_speech(2.0), _silence(0.6))
    r = _template_runner(mic, ["hec ta bật đèn phòng khách"], FakeTemplate(end_s=0.5))
    r.speaker = FakeSpeaker([True, True])
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.speaker.calls[0][0] == r.speaker.calls[1][0]   # không ghép trùng phần wake


def test_speaker_no_enrollment_allows_by_default():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.speaker = FakeSpeaker([], enrolled=False)
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"] and r.speaker.calls == []


def test_speaker_no_enrollment_blocks_when_configured():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.speaker = FakeSpeaker([], enrolled=False)
    r.speaker.config.allow_when_no_enrollment = False
    r.step_idle()
    assert r.client.sent == []


def test_build_configs_speaker_defaults_off_and_paths_absolute():
    cfgs = build_configs({})
    sp = cfgs["speaker"]
    assert sp.enabled is False
    assert Path(sp.model).is_absolute() and Path(sp.store_path).is_absolute()


def test_speaker_trust_verified_wake_skips_command_check():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "lạnh quá"], FakeTemplate())
    r.speaker = FakeSpeaker([True, False])          # lệnh (giọng dẹo) sẽ trượt nếu kiểm tra lại
    r.speaker.config.trust_verified_wake = True
    r.step_idle()
    assert r.client.sent == ["lạnh quá"]
    assert len(r.speaker.calls) == 1                 # chỉ kiểm tra câu gọi


def test_speaker_name_sent_with_command_for_voice_permissions():
    """Giọng đã xác thực được gửi kèm lệnh để server áp phân quyền của giọng đó."""
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.speaker = FakeSpeaker([True, False])
    r.speaker.config.trust_verified_wake = True
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.client.speakers == ["Đức"]


def test_speaker_name_from_command_check_when_not_trusting_wake():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.speaker = FakeSpeaker([True, True])
    r.step_idle()
    assert r.client.speakers == ["Đức"]


def test_no_speaker_name_when_verification_off():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.step_idle()
    assert r.client.speakers == [""]


class LearningSpeaker(FakeSpeaker):
    def __init__(self, score):
        super().__init__([True])
        self.config.learn_wake = True
        self.config.wake_print_threshold = 0.55
        self.score = score
        self.learned = []

    def verify_wake(self, audio):
        from app.speaker_verify import VerifyResult
        self.calls.append((len(audio), "wake"))
        return VerifyResult(True, "Đức", self.score, embedding=np.ones(4))

    def learn_wake(self, name, emb):
        self.learned.append(name)
        return len(self.learned)


@pytest.mark.parametrize("score,expect", [(0.8, ["Đức"]), (0.6, [])])
def test_speaker_learns_confident_wake_only_after_command(score, expect):
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["hét ta ơi", "bật đèn phòng khách"], FakeTemplate())
    r.speaker = LearningSpeaker(score)
    r.speaker.config.trust_verified_wake = True
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.speaker.learned == expect


def test_speaker_no_learning_without_command():
    mic = FakeMic(_speech(0.7), _silence(1.5))
    r = _template_runner(mic, ["hét ta ơi"], FakeTemplate())
    r.cfg.listen_timeout_s = 0.5
    r.speaker = LearningSpeaker(0.9)
    r.step_idle()
    assert r.client.sent == [] and r.speaker.learned == []
