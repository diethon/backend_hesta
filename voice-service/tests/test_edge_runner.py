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
        self.responses = list(responses or [])

    def process(self, text, home_id=""):
        self.sent.append(text)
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
    r = _template_runner(mic, ["bật đèn phòng khách"], FakeTemplate())
    r.step_idle()
    assert r.wake_stt.calls == 0
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.player.played == [b"READY", b"RESP"]


def test_template_one_shot_uses_audio_after_wake():
    mic = FakeMic(_speech(2.0), _silence(0.6))
    r = _template_runner(mic, ["bật đèn phòng khách"], FakeTemplate(end_s=0.5))
    r.step_idle()
    assert r.client.sent == ["bật đèn phòng khách"]
    assert r.player.played == [b"RESP"]


def test_template_short_tail_is_not_one_shot():
    # "Hesta ơi": phần sau wake ngắn → phát "Hesta nghe" rồi chờ lệnh
    mic = FakeMic(_speech(0.8), _silence(0.6), _silence(1.5))
    r = _template_runner(mic, [], FakeTemplate(end_s=0.5))
    r.step_idle()
    assert r.player.played == [b"READY"]
    assert r.command_stt.calls == 0


def test_template_no_match_ignored():
    mic = FakeMic(_speech(0.3), _silence(0.6))
    r = _template_runner(mic, [], FakeTemplate(min_s=5))
    r.step_idle()
    assert r.player.played == [] and r.client.sent == []


def test_build_configs_template_defaults():
    c = build_configs({})
    assert c["engine"] == "template"
    assert c["template"].templates_dir == "wake_templates"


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

    r = _template_runner(mic, ["bật đèn"], SeqTemplate())
    r.step_idle()
    assert r.player.played == [b"READY", b"READY", b"RESP"]
    assert r.client.sent == ["bật đèn"]


def test_no_audio_in_response_falls_back_to_tts():
    mic = FakeMic(_speech(0.7), _silence(0.6), _speech(1.2), _silence(0.6))
    client = FakeClient([{"success": True, "message": "Đã bật đèn"}])
    r = _template_runner(mic, ["bật đèn"], FakeTemplate(), client)
    r.step_idle()
    assert r.player.played == [b"READY", b"READY"]  # FakeClient.tts trả b"READY"


def test_keyboard_clicks_during_listen_skip_whisper():
    mic = FakeMic(_speech(0.7), _silence(0.6), _clicks(1.0), _silence(0.6), _speech(1.2), _silence(0.6))
    r = _template_runner(mic, ["bật đèn"], FakeTemplate())
    r.step_idle()
    assert r.command_stt.calls == 1          # chỉ đoạn giọng thật được đưa Whisper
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
    r = _template_runner(mic, ["bật đèn"], FakeTemplate())
    r.cfg.save_command_audio = str(tmp_path / "log")
    r.step_idle()
    wavs = list((tmp_path / "log").glob("*.wav"))
    assert len(wavs) == 1
    info = json.loads(wavs[0].with_suffix(".json").read_text(encoding="utf-8"))
    assert info["whisper"] == "bật đèn" and info["success"] is True


def test_play_does_not_stack_post_playback_mute_when_tail_set():
    seen_post_mute = []

    class RecordingMic(FakeMic):
        @contextmanager
        def muted(self, post_mute_ms=None):
            seen_post_mute.append(post_mute_ms)
            self.mute_count += 1
            yield

    mic = RecordingMic()
    r = _runner(mic, [], [])
    r.cfg.playback_tail_ms = 10
    r.play(b"AUDIO")
    assert seen_post_mute == [0]


def test_command_gate_preroll_captures_quiet_leading_syllable():
    # Âm đầu nhỏ hơn ngưỡng RMS (như chữ "bật"/"tắt" nói nhẹ) kéo dài 320ms ngay trước từ to
    quiet_lead = (_speech(0.32).astype(np.float32) * 0.05).astype(np.int16)  # RMS ~120 < 200
    loud_body = _speech(0.64)  # RMS ~2300 >= 200
    mic = FakeMic(_silence(0.24), quiet_lead, loud_body, _silence(0.64))
    r = _runner(mic, [], [])
    r.cmd_gate = type(r.cmd_gate)(__import__("dataclasses").replace(r.cmd_gate.config, preroll_ms=640))
    audio = r.capture_segment(start_timeout_s=2.0, max_len_s=5.0)
    assert audio is not None
    # Phải giữ được cả phần quiet_lead (~320ms) + loud_body (~640ms) thay vì cắt cụt ở đầu loud_body
    assert len(audio) >= int(16000 * (0.32 + 0.64))
