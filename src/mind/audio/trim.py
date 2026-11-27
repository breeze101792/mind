"""Trim the silence a TTS provider pads around every clip (ADR-0021).

Edge returns 0.16-0.35 s of silence before the first word and 0.74-0.86 s
after the last one; a 0.93 s sentence arrives as a 2.06 s file. Playing that
padding is what leaves a dead second at every sentence boundary. The rule here
is "remove what is certainly silence": only samples below the threshold are
dropped, and the provider's `lead_ms` is a hold window, not a trim limit, so a
service that pads more than declared still never gets its dead air played.
"""

from __future__ import annotations

from collections import deque

TRIM_SILENCE_RMS = 0.001
TRIM_GUARD_MS = 40
NO_PADDING = (0, 0)


class SilenceTrimmer:
    """Streaming head/tail silence trimmer.

    `feed()` returns the samples that are safe to play now: speech is passed
    through immediately, and only trailing silence is held back (at most
    `tail_ms` of it) so `finish()` can drop it. A clip with no sample above the
    threshold returns nothing at all, which the caller reports as a failed
    synthesis rather than as a played sentence.
    """

    def __init__(
        self,
        *,
        rate: int,
        lead_ms: int,
        tail_ms: int,
        threshold: float = TRIM_SILENCE_RMS,
        guard_ms: int = TRIM_GUARD_MS,
    ) -> None:
        self._rate = max(1, int(rate))
        self._lead = self._samples(lead_ms)
        self._tail = self._samples(tail_ms)
        self._guard = self._samples(guard_ms)
        self._threshold = float(threshold)
        self._head: list[float] = []
        self._hold: deque[float] = deque()
        self._started = False
        self._voice_seen = False

    def _samples(self, milliseconds: int) -> int:
        return max(0, round(self._rate * int(milliseconds) / 1000))

    def feed(self, samples: list[float]) -> list[float]:
        if samples and any(abs(sample) > self._threshold for sample in samples):
            self._voice_seen = True
        if not self._started:
            self._head.extend(samples)
            # `lead_ms` is a hold window, not a trim limit: silence in front is
            # dropped forever (playing it is the defect), and the window bounds
            # the memory a service that pads seconds can cost.
            first = _first_voice(self._head, self._threshold) if self._lead else 0
            if first is None:
                if len(self._head) > self._lead:
                    del self._head[: len(self._head) - self._lead]
                return []
            self._started = True
            del self._head[: max(0, first - self._guard)]
            samples, self._head = self._head, []
        return self._feed_body(samples)

    def _feed_body(self, samples: list[float]) -> list[float]:
        """Speech goes out at once; only the trailing run of silence is held."""
        out: list[float] = []
        for sample in samples:
            if abs(sample) > self._threshold:
                if self._hold:
                    out.extend(self._hold)
                    self._hold.clear()
                out.append(sample)
                continue
            self._hold.append(sample)
            if len(self._hold) > self._tail:
                out.append(self._hold.popleft())
        return out

    def finish(self) -> list[float]:
        hold = list(self._hold)
        self._hold.clear()
        if not self._started or not self._voice_seen or not hold:
            return []
        # Drop the trailing silence, but keep the guard so the clip does not end
        # on a hard cut.
        return hold[: self._guard]


def _first_voice(samples: list[float], threshold: float) -> int | None:
    for index, sample in enumerate(samples):
        if abs(sample) > threshold:
            return index
    return None
