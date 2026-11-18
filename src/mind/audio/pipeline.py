"""Frame-driven voice pipeline: VAD decides when an utterance starts and ends."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from .asr import StreamingASR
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
        trigger: str = "continuous",
        pre_roll_ms: int = 300,
        tail_pad_ms: int = 300,
        sample_rate: int = 16000,
        frame_ms: int = 32,
        end_silence_ms: int = 800,
    ) -> None:
        self._vad = vad
        self._asr = asr
        self._on_partial = on_partial
        self._trigger = trigger
        self._capturing = trigger == "ptt"
        self._sample_rate = sample_rate
        self._frame_ms = frame_ms
        # The recogniser is not ready until it has seen this much silence, and
        # VAD only fires after min_speech_ms, so both the silence and the
        # buffered head are needed to keep the first word.
        self._lead_silence = [0.0] * int(sample_rate * pre_roll_ms / 1000)
        self._end_silence_ms = end_silence_ms
        self._tail_pad_frames = max(1, tail_pad_ms // max(frame_ms, 1))
        self._pre_roll: deque[list[float]] = deque(
            maxlen=max(1, pre_roll_ms // max(frame_ms, 1))
        )
        self._quiet_ms = 0
        self._partials: list[str] = []
        self._last_partial = ""
        if self._capturing:
            self._asr.start()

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
            for buffered in list(self._pre_roll):
                self._asr.accept(buffered)
            self._pre_roll.clear()

    def feed(self, frame: list[float]) -> Utterance | None:
        if not self._capturing:
            self._pre_roll.append(frame)
            if self._vad.feed(frame) is VadEvent.START:
                # start() replays the pre-roll, which already ends with this frame.
                self.start()
                return None
            return None

        self._asr.accept(frame)
        before = self._last_partial
        self._emit_partial()

        if self._trigger == "ptt":
            return None

        # End the utterance when the *transcript* stops changing, not when the
        # energy drops. Energy dips inside sentences; the transcript does not.
        if self._last_partial == before:
            self._quiet_ms += self._frame_ms
        else:
            self._quiet_ms = 0
        if self._quiet_ms >= self._end_silence_ms:
            return self._finalize()
        return None

    def finish(self) -> Utterance:
        return self._finalize()

    def _finalize(self) -> Utterance:
        silence = [0.0] * (self._sample_rate * self._frame_ms // 1000)
        for _ in range(self._tail_pad_frames):
            self._asr.accept(silence)
        transcript = self._asr.finish()
        utter = Utterance(transcript.text.strip(), list(self._partials))
        self._capturing = self._trigger == "ptt"
        self._partials = []
        self._last_partial = ""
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
