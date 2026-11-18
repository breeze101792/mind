from __future__ import annotations

import math
from pathlib import Path

from mind.audio.pipeline import VoicePipeline
from mind.audio.vad import EnergyVad, VadEvent, frames
from mind.audio.wavfile import duration_s, read_wav, rms, write_wav

RATE = 16000
FRAME_MS = 32


def tone(seconds: float, amplitude: float = 0.2, rate: int = RATE) -> list[float]:
    return [amplitude * math.sin(2 * math.pi * 220 * index / rate) for index in range(int(seconds * rate))]


def silence(seconds: float, rate: int = RATE) -> list[float]:
    return [0.0] * int(seconds * rate)


class FakeASR:
    def __init__(self, text: str = "你好") -> None:
        self.text = text
        self.started = 0

    def start(self) -> None:
        self.started += 1

    def accept(self, samples: list[float]) -> None:
        pass

    def partial(self) -> str:
        return ""

    def finish(self):
        from mind.audio.asr import Transcript

        return Transcript(self.text, True)

    def reset(self) -> None:
        pass


def test_vad_detects_speech_and_end():
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    events = [vad.feed(frame) for frame in frames(silence(0.2) + tone(0.4) + silence(0.4), vad.frame_samples)]
    assert VadEvent.START in events
    assert VadEvent.END in events
    assert events.index(VadEvent.START) < events.index(VadEvent.END)


def test_vad_ignores_short_clicks():
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=200)
    events = [vad.feed(frame) for frame in frames(tone(0.05) + silence(0.3), vad.frame_samples)]
    assert VadEvent.START not in events


def test_pipeline_emits_one_utterance_per_burst():
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    asr = FakeASR("第一句")
    pipeline = VoicePipeline(vad=vad, asr=asr, trigger="continuous")
    utterances = []
    for frame in frames(silence(0.1) + tone(0.3) + silence(0.4) + tone(0.3) + silence(0.4), vad.frame_samples):
        utter = pipeline.feed(frame)
        if utter is not None:
            utterances.append(utter.text)
    assert utterances == ["第一句", "第一句"]
    assert asr.started == 2


def test_ptt_ignores_vad_and_stops_on_finish():
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    asr = FakeASR("按住說話")
    pipeline = VoicePipeline(vad=vad, asr=asr, trigger="ptt")
    for frame in frames(tone(0.2), vad.frame_samples):
        assert pipeline.feed(frame) is None
    utter = pipeline.finish()
    assert utter.text == "按住說話"
    assert pipeline.capturing is True


def test_partials_are_recorded_but_not_emitted(caplog):
    class PartialASR(FakeASR):
        def __init__(self) -> None:
            super().__init__("完整句子")
            self.calls = 0

        def partial(self) -> str:
            self.calls += 1
            return f"片段{self.calls}"

    seen: list[str] = []
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    pipeline = VoicePipeline(vad=vad, asr=PartialASR(), on_partial=seen.append, trigger="continuous")
    utterances = []
    for frame in frames(tone(0.3) + silence(0.4), vad.frame_samples):
        utter = pipeline.feed(frame)
        if utter is not None:
            utterances.append(utter)
    assert seen and seen[0].startswith("片段")
    assert utterances and utterances[0].partials


def test_wav_roundtrip_and_resample(tmp_path):
    path = tmp_path / "a.wav"
    write_wav(path, tone(0.25), RATE)
    loaded = read_wav(path, RATE)
    assert abs(duration_s(loaded, RATE) - 0.25) < 0.01
    assert rms(loaded) > 0.1

    resampled = read_wav(path, 8000)
    assert abs(duration_s(resampled, 8000) - 0.25) < 0.02
