"""Test app/mic_input.py — không cần PortAudio/mic thật (fake sounddevice)."""

import numpy as np
import pytest

from app.mic_input import (
    MicConfig,
    MicStream,
    StreamResampler,
    find_input_device,
    pick_capture_rate,
)


class FakeSD:
    def __init__(self, devices, supported_rates=(48000,)):
        self._devices = devices
        self._rates = supported_rates

    def query_devices(self):
        return self._devices

    def check_input_settings(self, device=None, channels=1, dtype="int16", samplerate=None):
        if samplerate not in self._rates:
            raise ValueError("unsupported rate")


DEVICES = [
    {"name": "rockchip-hdmi0: hdmi-hifi (hw:0,0)", "max_input_channels": 0},
    {"name": "USB PnP Sound Device: Audio (hw:2,0)", "max_input_channels": 1},
    {"name": "pulse", "max_input_channels": 32},
    {"name": "default", "max_input_channels": 32},
]


def test_find_device_by_name_prefers_hw():
    sd = FakeSD(DEVICES)
    assert find_input_device(sd, "usb") == 1


def test_find_device_none_means_default():
    assert find_input_device(FakeSD(DEVICES), None) is None


def test_find_device_by_index_string():
    assert find_input_device(FakeSD(DEVICES), "1") == 1


def test_find_device_output_only_rejected():
    with pytest.raises(RuntimeError):
        find_input_device(FakeSD(DEVICES), 0)


def test_find_device_missing_lists_candidates():
    with pytest.raises(RuntimeError, match="USB PnP"):
        find_input_device(FakeSD(DEVICES), "boya")


def test_pick_rate_falls_back_to_48k():
    sd = FakeSD(DEVICES, supported_rates=(44100, 48000))
    assert pick_capture_rate(sd, 1, (16000, 48000, 44100)) == 48000


def test_pick_rate_none_supported():
    with pytest.raises(RuntimeError):
        pick_capture_rate(FakeSD(DEVICES, supported_rates=(8000,)), 1, (16000, 48000))


def _tone(rate, freq, seconds, amp=8000):
    t = np.arange(int(rate * seconds)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.int16)


def _dominant_freq(x, rate):
    spec = np.abs(np.fft.rfft(x.astype(np.float64) * np.hanning(len(x))))
    return np.argmax(spec) * rate / len(x)


@pytest.mark.parametrize("src", [48000, 44100, 32000])
def test_resampler_length_and_pitch_streaming(src):
    r = StreamResampler(src, 16000)
    x = _tone(src, 1000, 1.0)
    # đưa vào theo chunk lẻ để kiểm tra tính liên tục giữa các chunk
    step = int(src * 0.08) + 7
    out = np.concatenate([r.process(x[i:i + step]) for i in range(0, len(x), step)])
    assert abs(len(out) - 16000) <= 2
    assert abs(_dominant_freq(out[1000:], 16000) - 1000) < 5
    # không có gián đoạn lớn ở biên chunk (sóng sin trơn)
    assert np.max(np.abs(np.diff(out[200:].astype(np.int32)))) < 8000 * 2 * np.pi * 1000 / 16000 * 1.1


def test_resampler_attenuates_alias_band():
    # 12 kHz ở 48k sẽ bị alias thành 4 kHz nếu không lọc
    r = StreamResampler(48000, 16000)
    out = r.process(_tone(48000, 12000, 0.5))
    assert np.sqrt(np.mean(out[200:].astype(np.float64) ** 2)) < 8000 * 0.707 * 0.05


def test_resampler_passthrough():
    r = StreamResampler(16000, 16000)
    x = _tone(16000, 500, 0.1)
    assert np.array_equal(r.process(x), x)


def _stream(rate=48000):
    sd = FakeSD(DEVICES, supported_rates=(rate,))
    return MicStream(MicConfig(device="USB", candidate_rates=(16000, 48000)), sd=sd)


def test_micstream_emits_fixed_16k_chunks():
    mic = _stream()
    assert mic.capture_rate == 48000
    raw = _tone(48000, 440, 0.08)  # 3840 mẫu → 1280 mẫu
    for _ in range(3):
        mic._callback(raw.reshape(-1, 1), len(raw), None, None)
    chunks = [mic.read(timeout=0) for _ in range(3)]
    assert all(c is not None and len(c) == 1280 and c.dtype == np.int16 for c in chunks)
    assert mic.read(timeout=0) is None


def test_micstream_muted_drops_audio_and_flushes():
    mic = _stream()
    mic.config.post_playback_mute_ms = 0
    raw = _tone(48000, 440, 0.08).reshape(-1, 1)
    mic._callback(raw, len(raw), None, None)  # audio có trước khi phát loa ("ơi")
    with mic.muted():
        assert mic.is_muted
        mic._callback(raw, len(raw), None, None)
    assert not mic.is_muted
    assert mic.stats.muted_chunks == 1
    assert mic.read(timeout=0) is None  # đã flush


def test_micstream_muted_override_zero_unmutes_immediately():
    mic = _stream()
    mic.config.post_playback_mute_ms = 300
    raw = _tone(48000, 440, 0.08).reshape(-1, 1)
    with mic.muted(post_mute_ms=0):
        assert mic.is_muted
        mic._callback(raw, len(raw), None, None)
    assert not mic.is_muted
    mic._callback(raw, len(raw), None, None)
    assert mic.read(timeout=0) is not None


def test_micstream_queue_full_drops_oldest():
    mic = _stream()
    mic.config.queue_max_chunks = 2
    import queue
    mic._q = queue.Queue(maxsize=2)
    raw = _tone(48000, 440, 0.08).reshape(-1, 1)
    for _ in range(4):
        mic._callback(raw, len(raw), None, None)
    assert mic.stats.dropped_chunks == 2
    assert mic._q.qsize() == 2
