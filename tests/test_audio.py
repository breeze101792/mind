from __future__ import annotations

import logging
import math
from pathlib import Path

from mind.audio import app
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

    def is_endpoint(self) -> bool:
        return False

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


def test_pipeline_reports_the_moment_speech_starts():
    starts: list[int] = []
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    pipeline = VoicePipeline(
        vad=vad,
        asr=FakeASR(),
        on_speech_start=lambda: starts.append(1),
        trigger="continuous",
        sample_rate=RATE,
        frame_ms=FRAME_MS,
        end_silence_ms=200,
    )
    for chunk in frames(silence(0.2) + tone(0.4) + silence(0.3), vad.frame_samples):
        pipeline.feed(chunk)
    assert starts == [1]


def test_vad_ignores_short_clicks():
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=200)
    events = [vad.feed(frame) for frame in frames(tone(0.05) + silence(0.3), vad.frame_samples)]
    assert VadEvent.START not in events


def test_pipeline_starts_capturing_only_on_speech():
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    asr = FakeASR("第一句")
    pipeline = VoicePipeline(vad=vad, asr=asr, trigger="continuous", end_silence_ms=100)
    starts = 0
    was_capturing = False
    for frame in frames(silence(0.1) + tone(0.3) + silence(0.5), vad.frame_samples):
        pipeline.feed(frame)
        if pipeline.capturing and not was_capturing:
            starts += 1
        was_capturing = pipeline.capturing
    assert starts == 1
    assert asr.started == 1


def test_silence_never_starts_a_capture():
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    asr = FakeASR("不該出現")
    pipeline = VoicePipeline(vad=vad, asr=asr, trigger="continuous", end_silence_ms=100)
    for frame in frames(silence(0.6), vad.frame_samples):
        assert pipeline.feed(frame) is None
    assert asr.started == 0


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
            # Change once, then steady: the pipeline ends on transcript stability.
            return "片段" if self.calls > 1 else "片"

    seen: list[str] = []
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    pipeline = VoicePipeline(vad=vad, asr=PartialASR(), on_partial=seen.append, trigger="continuous", end_silence_ms=100)
    utterances = []
    for frame in frames(tone(0.3) + silence(0.4), vad.frame_samples):
        utter = pipeline.feed(frame)
        if utter is not None:
            utterances.append(utter)
    assert seen, "partials must be reported to the caller"
    assert utterances and utterances[0].partials


def test_wav_roundtrip_and_resample(tmp_path):
    path = tmp_path / "a.wav"
    write_wav(path, tone(0.25), RATE)
    loaded = read_wav(path, RATE)
    assert abs(duration_s(loaded, RATE) - 0.25) < 0.01
    assert rms(loaded) > 0.1

    resampled = read_wav(path, 8000)
    assert abs(duration_s(resampled, 8000) - 0.25) < 0.02


def test_the_pending_task_message_is_dropped_but_a_real_loop_error_is_not(caplog):
    asyncio_log = logging.getLogger("asyncio")
    noise = app._DropPendingTaskNoise()
    asyncio_log.addFilter(noise)
    try:
        with caplog.at_level("ERROR", logger="asyncio"):
            asyncio_log.error("Task was destroyed but it is pending!")
            asyncio_log.error("a real loop failure")
    finally:
        asyncio_log.removeFilter(noise)

    assert "Task was destroyed" not in caplog.text
    assert "a real loop failure" in caplog.text


def test_discard_throws_away_a_capture_that_was_never_the_user():
    from mind.audio.asr import Transcript

    class _WordASR:
        """Recognises whatever it was given, so the frame count is the text's fate."""

        def __init__(self) -> None:
            self.accepted = 0
            self.reset_calls = 0

        def start(self) -> None:
            self.accepted = 0

        def accept(self, samples) -> None:
            self.accepted += len(samples)

        def partial(self) -> str:
            return ""

        def is_endpoint(self) -> bool:
            return False

        def finish(self) -> Transcript:
            return Transcript("為" if self.accepted else "", True)

        def reset(self) -> None:
            self.reset_calls += 1
            self.accepted = 0

    asr = _WordASR()
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    pipeline = VoicePipeline(vad=vad, asr=asr, trigger="continuous", end_silence_ms=200, sample_rate=RATE, frame_ms=FRAME_MS)

    speech = tone(0.3, amplitude=0.3)
    for frame in frames(speech, vad.frame_samples):
        pipeline.feed(frame)
    assert asr.accepted > 0, "the burst reached the recogniser"

    pipeline.discard()
    assert asr.reset_calls == 1
    assert asr.accepted == 0, "the recogniser no longer holds the burst"
    assert not pipeline.capturing, "nothing is in flight afterwards"
    # Silence from here cannot complete the stray word.
    for frame in frames([0.0] * RATE, vad.frame_samples):
        assert pipeline.feed(frame) is None


def test_discard_leaves_push_to_talk_primed():
    from mind.audio.asr import Transcript

    class _CountingASR:
        def __init__(self) -> None:
            self.starts = 0

        def start(self) -> None:
            self.starts += 1

        def accept(self, samples) -> None:
            pass

        def partial(self) -> str:
            return ""

        def is_endpoint(self) -> bool:
            return False

        def finish(self) -> Transcript:
            return Transcript("", True)

        def reset(self) -> None:
            pass

    asr = _CountingASR()
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02)
    pipeline = VoicePipeline(vad=vad, asr=asr, trigger="ptt", sample_rate=RATE, frame_ms=FRAME_MS)
    assert pipeline.capturing

    pipeline.discard()
    assert pipeline.capturing, "push-to-talk stays capturing"
    assert asr.starts >= 2, "and its recogniser is primed again, not left dead"
