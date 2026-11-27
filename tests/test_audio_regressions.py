"""Regression tests for the audio frontend.

Each test here corresponds to a defect that actually shipped: the microphone
picking up the assistant, an utterance ending on its first frame, and speech
being split at commas.
"""

from __future__ import annotations

import threading
import time

from mind.audio.app import PlaybackGate, should_cue_turn
from mind.audio.split import sentence_end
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


def test_gate_margin_is_charged_once_not_per_chunk():
    """Streaming synthesis marks every chunk; the margin must not accumulate.

    20 chunks of 50 ms is one second of audio. A margin per chunk held the
    microphone closed for 1 + 20 * 0.2 s, which the user heard as the answer
    ending and then a long silence before they were allowed to talk.
    """
    active = threading.Event()
    gate = PlaybackGate(active)
    for _ in range(20):
        gate.mark(0.05)
    time.sleep(0.9)
    assert gate.active, "still playing"
    time.sleep(0.45)
    assert gate.tick() is True, "one second of audio plus one margin, not twenty"


def test_gate_margin_is_configurable():
    active = threading.Event()
    gate = PlaybackGate(active, margin_s=0.5)
    gate.mark(0.1)
    time.sleep(0.35)
    assert gate.active, "a longer margin keeps the microphone closed longer"
    time.sleep(0.4)
    assert gate.tick() is True


def test_debug_flag_prints_timestamped_lines(capsys):
    from mind.audio import app

    assert app.build_parser().parse_args(["session", "--debug"]).debug
    previous = app.DEBUG
    try:
        app.DEBUG = True
        app._dbg("hello")
    finally:
        app.DEBUG = previous
    err = capsys.readouterr().err
    assert err.startswith("[") and "hello" in err and err.count(":") >= 2


def test_turn_cue_only_when_the_answer_is_actually_over():
    """The ack clip ends its playback while the answer is still running."""
    assert should_cue_turn(turn_active=False, pending_speech=False)
    assert not should_cue_turn(turn_active=True, pending_speech=False)
    assert not should_cue_turn(turn_active=False, pending_speech=True)


def test_sentences_end_on_full_stops_only():
    assert sentence_end("one two. three") == 7
    assert sentence_end("a question? yes") == 10
    assert sentence_end("clause, clause") is None, "commas must not split speech"
    assert sentence_end("no terminator yet") is None


def test_a_decimal_or_a_version_number_does_not_end_a_sentence():
    """REQ-VOICE-026: "1.0" was spoken as "one." and then "zero ..."."""
    assert sentence_end("版本 1.0 已安裝。") == "版本 1.0 已安裝。".index("。")
    assert sentence_end("upgraded to 2.4.1 today. Then it works.") == 23


def test_an_abbreviation_does_not_end_a_sentence():
    """The list is data (`data/abbreviations.toml`), not a hard-coded string."""
    assert sentence_end("see e.g. this one.") == len("see e.g. this one.") - 1
    assert sentence_end("ask Dr. Chen about it.") == len("ask Dr. Chen about it.") - 1


def test_a_line_break_is_a_boundary():
    """A bullet list must not wait for `assistant.end` to be spoken."""
    assert sentence_end("- first\n- second\n") == len("- first")


def test_a_trailing_period_waits_only_for_a_number_or_an_abbreviation():
    """A word ending in a period is an end now; "1." may still become "1.0"."""
    assert sentence_end("the build is done.") == len("the build is done.") - 1
    assert sentence_end("version 1.") is None
    assert sentence_end("e.g.") is None
    assert sentence_end("version 1.", final=True) == len("version 1.") - 1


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


def test_headphones_override_listens_and_skips_aec(cfg):
    from mind.audio.app import headphones_mode

    tuned = headphones_mode(cfg)
    assert tuned.barge_in == "aec"
    assert tuned.audio.aec is False, "there is no echo path to cancel"
    assert cfg.barge_in != "aec" or cfg.audio.aec is False, "the original config must not be mutated"
