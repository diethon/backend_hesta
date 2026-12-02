"""Test app/wake_template.py (MFCC + DTW) bằng tín hiệu tổng hợp, không cần mic."""

import wave

import numpy as np
import pytest

from app.wake_template import (
    TemplateWakeConfig,
    TemplateWakeDetector,
    dtw_open_end,
    load_wav_int16,
    mfcc,
)

SR = 16000
rng = np.random.default_rng(0)


def _word(f0, f1, f2, f3, seconds=0.6, amp=6000, noise=0.0, pad=0.15):
    """'Từ' tổng hợp 2 âm tiết: quét tần số f0→f1 rồi f2→f3."""
    n = int(SR * seconds / 2)
    t = np.arange(n) / SR
    syl1 = np.sin(2 * np.pi * (f0 * t + (f1 - f0) * t ** 2 / (2 * t[-1])))
    syl2 = np.sin(2 * np.pi * (f2 * t + (f3 - f2) * t ** 2 / (2 * t[-1])))
    x = np.concatenate([np.zeros(int(SR * pad)), syl1, syl2, np.zeros(int(SR * pad))]) * amp
    if noise:
        x = x + rng.normal(0, noise, len(x))
    return np.clip(x, -32768, 32767).astype(np.int16)


HESTA = (300, 900, 1200, 500)
OTHER = (1500, 400, 300, 1800)


def _detector(tmp_path, threshold=None):
    d = tmp_path / "tpl" / "hesta"
    d.mkdir(parents=True)
    for i, scale in enumerate((1.0, 0.97, 1.03)):
        x = _word(*(f * scale for f in HESTA), noise=200)
        with wave.open(str(d / f"{i}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(x.tobytes())
    cfg = TemplateWakeConfig(templates_dir=str(tmp_path / "tpl"))
    det = TemplateWakeDetector(cfg)
    if threshold is None:
        same = det.distances(_word(*HESTA, noise=300))[0][0]
        diff = det.distances(_word(*OTHER, noise=300))[0][0]
        assert same < diff
        det.config.threshold = (same + diff) / 2
    else:
        det.config.threshold = threshold
    return det


def test_mfcc_shape_and_trim():
    f = mfcc(_word(*HESTA, pad=0.3))
    assert f.ceps.shape[1] == 12
    assert f.start_frame > 10  # đã cắt khoảng lặng đầu
    assert np.allclose(f.ceps.mean(axis=0), 0, atol=1e-3)


def test_dtw_identical_is_zero():
    c = mfcc(_word(*HESTA)).ceps
    dist, end = dtw_open_end(c, c)
    assert dist == pytest.approx(0, abs=1e-6)
    assert end == len(c)


def test_dtw_open_end_finds_prefix():
    tpl = mfcc(_word(*HESTA, pad=0)).ceps
    q = mfcc(np.concatenate([_word(*HESTA, pad=0), _word(*OTHER, pad=0)])).ceps
    dist, end = dtw_open_end(tpl, q)
    assert abs(end - len(tpl)) <= 6  # kết thúc gần cuối từ wake


def test_loads_templates(tmp_path):
    det = _detector(tmp_path)
    assert det.ready and len(det.templates) == 3


def test_detects_same_word_rejects_other(tmp_path):
    det = _detector(tmp_path)
    assert det.check(_word(*(f * 1.02 for f in HESTA), noise=300)) is not None
    assert det.check(_word(*OTHER, noise=300)) is None


def test_one_shot_end_sample_before_command(tmp_path):
    det = _detector(tmp_path)
    wake = _word(*HESTA, pad=0.1)
    audio = np.concatenate([wake, _word(*OTHER, seconds=1.2, pad=0)])
    m = det.check(audio)
    assert m is not None
    assert abs(m.end_sample - len(wake)) < 0.2 * SR


def test_too_short_segment_ignored(tmp_path):
    det = _detector(tmp_path)
    assert det.check(_word(*HESTA, seconds=0.1, pad=0)) is None


def test_empty_dir_not_ready(tmp_path):
    det = TemplateWakeDetector(TemplateWakeConfig(templates_dir=str(tmp_path / "none")))
    assert not det.ready and det.check(_word(*HESTA)) is None


def test_load_wav_rejects_wrong_rate(tmp_path):
    p = tmp_path / "x.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(np.zeros(100, np.int16).tobytes())
    with pytest.raises(ValueError):
        load_wav_int16(p)


def test_quiet_segment_rejected_before_dtw(tmp_path):
    det = _detector(tmp_path)
    det.config.min_peak_rms = 1000
    quiet = (_word(*HESTA, noise=0).astype(np.float32) * 0.05).astype(np.int16)  # cùng hình dạng, rất nhỏ
    assert det.check(quiet) is None
    assert det.check(_word(*HESTA, noise=300)) is not None


def test_voiced_ms_speechlike_vs_clicks():
    from app.wake_template import voiced_ms
    t = np.arange(int(0.5 * SR)) / SR
    vowel = (4000 * (np.sin(2 * np.pi * 150 * t) + 0.5 * np.sin(2 * np.pi * 300 * t))).astype(np.int16)
    assert voiced_ms(vowel) > 300
    clicks = np.zeros(SR, np.float64)
    for p in (1000, 5000, 9000, 13000):
        clicks[p:p + 128] = rng.normal(0, 9000, 128) * np.exp(-np.arange(128) / 40)
    assert voiced_ms(clicks.astype(np.int16)) < 60


def test_keyboard_clicks_rejected_even_if_loud(tmp_path):
    det = _detector(tmp_path)
    clicks = np.zeros(int(0.7 * SR), np.float64)
    for p in (500, 3000, 6000, 9000):
        clicks[p:p + 128] = rng.normal(0, 12000, 128) * np.exp(-np.arange(128) / 40)
    det.config.threshold = 1e9  # kể cả DTW cho qua, bước kiểm tra giọng vẫn chặn
    assert det.check(clicks.astype(np.int16)) is None
