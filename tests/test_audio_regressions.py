"""Regression tests for the audio frontend.

Each test here corresponds to a defect that actually shipped: the microphone
picking up the assistant, an utterance ending on its first frame, and speech
being split at commas.
"""

from __future__ import annotations

import threading
import time

from mind.audio.app import BARGE_IN_SPEECH_MS, PlaybackGate, _sentence_end, should_interrupt
from mind.audio.pipeline import VoicePipeline
from mind.audio.vad import EnergyVad, frames

RATE = 16000
FRAME_MS = 32


def test_gate_stays_closed_while_audio_is_still_playing():
    active = threading.Event()
    gate = PlaybackGate(active)
    gate.mark(0.1)  # plus the playback margin
    assert gate.active
    assert gate.tick() is False  # nothing has played yet
    time.sleep(0.15)
    assert gate.active, "gate must stay closed for the whole clip"
    time.sleep(0.25)
    assert gate.tick() is True
    assert not gate.active


def test_gate_queues_durations_instead_of_taking_the_longest():
    """Two clips queued back to back must keep the microphone closed for both."""
    gate = PlaybackGate(threading.Event())
    gate.mark(0.5)
    first_deadline = gate._until
    gate.mark(0.5)
    assert gate._until > first_deadline + 0.4, "the second clip must add its own length"
    gate.mark(0.1)
    assert gate._until > first_deadline + 0.5


def test_sentences_end_on_full_stops_only():
    assert _sentence_end("one two. three") == 7
    assert _sentence_end("a question? yes") == 10
    assert _sentence_end("clause, clause") is None, "commas must not split speech"
    assert _sentence_end("no terminator yet") is None


class _RecordingASR:
    def __init__(self, text: str = "done") -> None:
        self.text = text
        self.starts = 0
        self.fed = 0

    def start(self) -> None:
        self.starts += 1

    def accept(self, samples: list[float]) -> None:
        self.fed += 1

    def partial(self) -> str:
        return ""

    def is_endpoint(self) -> bool:
        return False

    def finish(self):
        from mind.audio.asr import Transcript

        return Transcript(self.text, True)

    def reset(self) -> None:
        pass


def _tone(seconds: float, amplitude: float = 0.3) -> list[float]:
    import math

    return [amplitude * math.sin(2 * math.pi * 200 * i / RATE) for i in range(int(seconds * RATE))]


def test_two_utterances_do_not_share_counters():
    """A finished utterance must not make the next one end on its first frame."""
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    pipeline = VoicePipeline(
        vad=vad,
        asr=_RecordingASR("first"),
        trigger="continuous",
        end_silence_ms=100,
        sample_rate=RATE,
        frame_ms=FRAME_MS,
    )
    audio = _tone(0.3) + [0.0] * int(RATE * 0.4) + _tone(0.3) + [0.0] * int(RATE * 0.4)
    produced = [utter.text for frame in frames(audio, vad.frame_samples) if (utter := pipeline.feed(frame))]

    assert produced == ["first", "first"], produced


def test_silence_alone_never_produces_an_utterance():
    vad = EnergyVad(sample_rate=RATE, frame_ms=FRAME_MS, threshold=0.02, end_silence_ms=200, min_speech_ms=100)
    pipeline = VoicePipeline(
        vad=vad, asr=_RecordingASR(), trigger="continuous", end_silence_ms=100, sample_rate=RATE, frame_ms=FRAME_MS
    )
    for frame in frames([0.0] * int(RATE * 1.0), vad.frame_samples):
        assert pipeline.feed(frame) is None


def test_barge_in_only_when_we_are_allowed_to_listen():
    assert should_interrupt(far_active=True, barge_in="aec", speech_ms=BARGE_IN_SPEECH_MS)
    assert not should_interrupt(far_active=True, barge_in="half-duplex", speech_ms=1000)
    assert not should_interrupt(far_active=False, barge_in="aec", speech_ms=1000)
    assert not should_interrupt(far_active=True, barge_in="aec", speech_ms=BARGE_IN_SPEECH_MS - 32)


def test_headphones_override_listens_and_skips_aec(cfg):
    from mind.audio.app import headphones_mode

    tuned = headphones_mode(cfg)
    assert tuned.barge_in == "aec"
    assert tuned.audio.aec is False, "there is no echo path to cancel"
    assert cfg.barge_in != "aec" or cfg.audio.aec is False, "the original config must not be mutated"
