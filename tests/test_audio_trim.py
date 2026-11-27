"""Trimming the silence a provider pads around a clip (ADR-0021).

The numbers are small enough to assert exactly: one sample per millisecond, so
a millisecond count is a sample count.
"""

from __future__ import annotations

from mind.audio.trim import SilenceTrimmer

RATE = 1000
TONE = 0.5
SILENCE = 0.0


def _feed(trimmer: SilenceTrimmer, samples: list[float], *, chunk: int = 37) -> list[float]:
    out: list[float] = []
    for start in range(0, len(samples), chunk):
        out.extend(trimmer.feed(samples[start : start + chunk]))
    out.extend(trimmer.finish())
    return out


# T-AUD-93
def test_the_head_and_tail_are_trimmed_to_the_guard():
    """200 ms of silence, 100 ms of speech, 900 ms of silence -> 180 ms."""
    trimmer = SilenceTrimmer(rate=RATE, lead_ms=200, tail_ms=900, guard_ms=40)
    samples = [SILENCE] * 200 + [TONE] * 100 + [SILENCE] * 900

    out = _feed(trimmer, samples)

    assert out == [SILENCE] * 40 + [TONE] * 100 + [SILENCE] * 40


# T-AUD-93
def test_padding_beyond_the_declared_window_is_still_dropped():
    """The declared value bounds the hold, not the trim: silence is the defect."""
    trimmer = SilenceTrimmer(rate=RATE, lead_ms=50, tail_ms=50, guard_ms=0)
    samples = [SILENCE] * 300 + [TONE] * 10

    out = _feed(trimmer, samples)

    assert out == [TONE] * 10, "no dead air in front, however long the padding is"


# T-AUD-93
def test_no_declared_padding_leaves_the_clip_alone():
    trimmer = SilenceTrimmer(rate=RATE, lead_ms=0, tail_ms=0, guard_ms=0)
    samples = [SILENCE, TONE, SILENCE]

    assert _feed(trimmer, samples) == samples


# T-AUD-94
def test_a_clip_of_pure_silence_produces_nothing():
    """The caller reports this as a failed synthesis, not as a spoken sentence."""
    trimmer = SilenceTrimmer(rate=RATE, lead_ms=100, tail_ms=300)

    assert _feed(trimmer, [SILENCE] * 1000) == []


def test_the_tail_is_held_until_the_stream_ends():
    trimmer = SilenceTrimmer(rate=RATE, lead_ms=0, tail_ms=100, guard_ms=20)

    first = trimmer.feed([TONE] * 150 + [SILENCE] * 100)
    assert len(first) == 150, "the tail budget stays in hand until finish()"

    tail = trimmer.finish()
    assert tail == [SILENCE] * 20, "speech plus the guard, and not one sample more"
