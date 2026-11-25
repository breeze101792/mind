"""Frame-driven voice pipeline: VAD decides when an utterance starts and ends."""

from __future__ import annotations

import os
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from .asr import StreamingASR
from .display import terminal
from .vad import EnergyVad, VadEvent


@dataclass
class Utterance:
    text: str
    partials: list[str] = field(default_factory=list)


class VoicePipeline:
    """Trigger-agnostic. `continuous` ends on silence, `ptt` ends on `finish()`."""

    def __init__(
        self,
        *,
        vad: EnergyVad,
        asr: StreamingASR,
        on_partial: Callable[[str], None] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        trigger: str = "continuous",
        pre_roll_ms: int = 300,
        tail_pad_ms: int = 600,
        sample_rate: int = 16000,
        frame_ms: int = 32,
        end_silence_ms: int = 1200,
        vad_threshold: float = 0.02,
    ) -> None:
        self._vad = vad
        self._asr = asr
        self._on_partial = on_partial
        self._on_speech_start = on_speech_start
        self._trigger = trigger
        self._capturing = trigger == "ptt"
        self._sample_rate = sample_rate
        self._frame_ms = frame_ms
        # The recogniser is not ready until it has seen this much silence, and
        # VAD only fires after min_speech_ms, so both the silence and the
        # buffered head are needed to keep the first word.
        self._lead_silence = [0.0] * int(sample_rate * pre_roll_ms / 1000)
        self._end_silence_ms = end_silence_ms
        self._stable_before_end_ms = min(end_silence_ms, 300)
        self._vad_threshold = vad_threshold
        self._low_energy_ms = 0
        self._tail_pad_frames = max(1, tail_pad_ms // max(frame_ms, 1))
        self._pre_roll: deque[list[float]] = deque(
            maxlen=max(1, pre_roll_ms // max(frame_ms, 1))
        )
        self._quiet_ms = 0
        self._vad_ended = False
        self._partials: list[str] = []
        self._last_partial = ""
        if self._capturing:
            # Push-to-talk has no VAD to trigger start(), so it must prime the
            # recogniser itself; without the lead silence it returns nothing.
            self._asr.start()
            self._asr.accept(self._lead_silence)
            self._fed_frames = len(self._pre_roll)
            if os.environ.get("MIND_AUDIO_DEBUG"):
                terminal.line(f"[start] preroll={len(self._pre_roll)} low={self._low_energy_ms}", err=True)

    @property
    def capturing(self) -> bool:
        return self._capturing

    def start(self) -> None:
        if not self._capturing:
            self._capturing = True
            self._partials = []
            self._last_partial = ""
            self._asr.start()
            self._asr.accept(self._lead_silence)
            self._fed_frames = len(self._pre_roll)
            if os.environ.get("MIND_AUDIO_DEBUG"):
                terminal.line(f"[start] preroll={len(self._pre_roll)} low={self._low_energy_ms}", err=True)
            for buffered in list(self._pre_roll):
                self._asr.accept(buffered)
            self._pre_roll.clear()

    def feed(self, frame: list[float]) -> Utterance | None:
        if not self._capturing:
            self._pre_roll.append(frame)
            if self._vad.feed(frame) is VadEvent.START:
                # start() replays the pre-roll, which already ends with this frame.
                self.start()
                if self._on_speech_start is not None:
                    self._on_speech_start()
                return None
            return None

        self._asr.accept(frame)
        self._fed_frames += 1
        before = self._last_partial
        self._emit_partial()

        if self._trigger == "ptt":
            return None

        # End on silence *and* a stable transcript. Silence alone cut sentences
        # at quiet syllables; transcript staleness alone split them at natural
        # pauses, because the decoder only updates in chunks.
        if self._last_partial == before:
            self._quiet_ms += self._frame_ms
        else:
            self._quiet_ms = 0
        self._vad.feed(frame)
        # Measure silence here rather than reading VAD events: END is an edge,
        # and SPEECH covers both speech and hangover.
        if _rms(frame) < self._vad_threshold:
            self._low_energy_ms += self._frame_ms
        else:
            self._low_energy_ms = 0
        if self._low_energy_ms >= self._end_silence_ms and self._quiet_ms >= self._stable_before_end_ms:
            return self._finalize()
        return None

    def finish(self) -> Utterance:
        return self._finalize()

    def discard(self) -> None:
        """Throw away whatever is being captured: it was not the user talking.

        A tentative barge-in that turns out to be a cough has already fed a few
        frames into the recogniser. Left in flight, they end an utterance of
        their own once playback stops, and a stray syllable becomes a turn.
        """
        self._asr.reset()
        if self._trigger == "ptt":
            # Push-to-talk owns its capture: leave it primed rather than dead.
            self._asr.start()
            self._asr.accept(self._lead_silence)
            self._capturing = True
            self._fed_frames = 0
        else:
            self._capturing = False
            self._vad.reset()
        self._partials = []
        self._last_partial = ""
        self._quiet_ms = 0
        self._low_energy_ms = 0
        self._vad_ended = False
        self._pre_roll.clear()

    def _finalize(self) -> Utterance:
        silence = [0.0] * (self._sample_rate * self._frame_ms // 1000)
        for _ in range(self._tail_pad_frames):
            self._asr.accept(silence)
        transcript = self._asr.finish()
        if os.environ.get("MIND_AUDIO_DEBUG"):
            ms = self._fed_frames * self._frame_ms
            terminal.line(f"[finalize] fed={ms}ms chars={len(transcript.text)} {transcript.text[:60]!r}", err=True)
        utter = Utterance(transcript.text.strip(), list(self._partials))
        self._capturing = self._trigger == "ptt"
        self._partials = []
        self._last_partial = ""
        # These counters belong to one utterance. Leaving them set made the next
        # capture end on its first frame: the first sentence vanished and the
        # second was cut into pieces.
        self._quiet_ms = 0
        self._low_energy_ms = 0
        self._vad_ended = False
        if self._trigger == "continuous":
            self._vad.reset()
        else:
            self._asr.start()
        return utter

    def _emit_partial(self) -> None:
        text = self._asr.partial()
        if text and text != self._last_partial:
            self._last_partial = text
            self._partials.append(text)
            if self._on_partial is not None:
                self._on_partial(text)


def _rms(samples: list[float]) -> float:
    if not samples:
        return 0.0
    return (sum(value * value for value in samples) / len(samples)) ** 0.5
