"""SpeechToText: prompt + hotwords quá dài → bỏ hotwords và thử lại (lỗi thật gặp 2026-12-01)."""

import numpy as np

from app.stt import SpeechToText, STTConfig


class Seg:
    start, end, avg_logprob, no_speech_prob = 0.0, 1.0, -0.3, 0.01

    def __init__(self, text):
        self.text = text


class FakeModel:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, **kw):
        self.calls.append(kw)

        def gen():
            if "hotwords" in kw:
                raise RuntimeError("No position encodings are defined for positions >= 448, but got position 448")
            yield Seg(" bật đèn phòng khách")
        return gen(), None


def _stt():
    stt = SpeechToText(STTConfig(initial_prompt="dài", hotwords="rất dài"))
    stt._model = FakeModel()
    return stt


def test_drops_hotwords_on_overflow_and_remembers():
    stt = _stt()
    audio = np.zeros(16000, np.int16)
    assert stt.transcribe(audio).text == "bật đèn phòng khách"
    assert stt.transcribe(audio).text == "bật đèn phòng khách"
    calls = stt._model.calls
    assert "hotwords" in calls[0] and "hotwords" not in calls[1] and "hotwords" not in calls[2]
    assert all(c["initial_prompt"] == "dài" for c in calls)


def test_other_errors_still_raise():
    stt = SpeechToText(STTConfig())

    class Boom:
        def transcribe(self, audio, **kw):
            raise RuntimeError("something else")
    stt._model = Boom()
    try:
        stt.transcribe(np.zeros(100, np.int16))
    except RuntimeError as e:
        assert "something else" in str(e)
    else:
        raise AssertionError("phải ném lỗi")


def test_sherpa_zipformer_transcribe_pads_and_lowercases():
    class FakeResult:
        def __init__(self, text):
            self.text = text

    class FakeStream:
        def __init__(self):
            self.received_sr = 0
            self.received_len = 0
            self.result = FakeResult("  BẬT ĐÈN PHÒNG KHÁCH  ")

        def accept_waveform(self, sr, samples):
            self.received_sr = sr
            self.received_len = len(samples)

    class FakeRecognizer:
        def __init__(self):
            self.last_stream = None

        def create_stream(self):
            self.last_stream = FakeStream()
            return self.last_stream

        def decode_stream(self, stream):
            pass

    stt = SpeechToText(STTConfig(
        engine="sherpa_zipformer",
        pad_head_ms=250,
        pad_tail_ms=500,
        normalize_peak=0.8,
    ))
    rec = FakeRecognizer()
    stt._sherpa = rec
    assert stt.is_loaded is True

    # Non-silent int16 audio (0.5s = 8000 samples) -> padded with 4000 + 8000 = 20000 samples
    audio = np.full(8000, 5000, dtype=np.int16)
    res = stt.transcribe(audio)
    assert res.text == "bật đèn phòng khách"
    assert rec.last_stream.received_sr == 16000
    assert rec.last_stream.received_len == 20000

    # Pure silence -> fast empty return
    silent_res = stt.transcribe(np.zeros(8000, dtype=np.int16))
    assert silent_res.text == ""


def test_sherpa_bpe_hotwords_builder(tmp_path):
    tokens = tmp_path / "tokens.txt"
    tokens.write_text("<blk> 0\n▁CỬA 1\n▁CUỐN 2\n▁BẬT 3\n▁ĐÈN 4\n", encoding="utf-8")
    hw_path = SpeechToText._build_bpe_hotwords_file(tokens, "cửa cuốn, không tồn tại, bật đèn")
    assert hw_path is not None and hw_path.is_file()
    lines = hw_path.read_text(encoding="utf-8").splitlines()
    assert lines == ["▁CỬA ▁CUỐN", "▁BẬT ▁ĐÈN"]


def test_spoken_single_digits_and_zipformer_polish():
    from app.intent import normalize_spoken_numbers
    from app.text_normalize import polish_transcript

    assert "2 độ" in normalize_spoken_numbers("tăng nhiệt độ điều hòa lên hai độ")
    assert "3 phút" in normalize_spoken_numbers("tắt đèn sau ba phút")
    assert "mức 5" in normalize_spoken_numbers("đặt quạt mức năm")
    assert polish_transcript("hoặc chế độ chơi game") == "Bật chế độ chơi game"
    assert polish_transcript("bật đèn ga") == "bật đèn garage"
    assert polish_transcript("bật đèn phòng ngủ ma") == "bật đèn phòng ngủ master"
    assert polish_transcript("đạt độ sáng đề phòng khách") == "đặt độ sáng đèn phòng khách"
