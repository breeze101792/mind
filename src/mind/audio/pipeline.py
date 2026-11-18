"""Frame-driven voice pipeline: VAD decides when an utterance starts and ends."""

from __future__ import annotations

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
    ) -> None:
        self._vad = vad
        self._asr = asr
        self._on_partial = on_partial
        self._trigger = trigger
        self._capturing = trigger == "ptt"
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

    def feed(self, frame: list[float]) -> Utterance | None:
        if not self._capturing:
            if self._vad.feed(frame) is VadEvent.START:
                self.start()
                self._asr.accept(frame)
                return None
            return None

        self._asr.accept(frame)
        self._emit_partial()

        if self._trigger == "ptt":
            return None

        event = self._vad.feed(frame)
        if event is VadEvent.END:
            return self._finalize()
        return None

    def finish(self) -> Utterance:
        return self._finalize()

    def _finalize(self) -> Utterance:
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
