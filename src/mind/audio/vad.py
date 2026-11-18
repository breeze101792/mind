"""Energy VAD with an adaptive noise floor and a silence hangover."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

NOISE_FLOOR_RISE = 0.002
NOISE_FLOOR_DECAY = 0.05
SPEECH_GAP_MS = 120


class VadEvent(str, Enum):
    SILENCE = "silence"
    START = "start"
    SPEECH = "speech"
    END = "end"


@dataclass
class EnergyVad:
    """Frame-based VAD.

    Silero is the intended upgrade (see `docs/architecture/modules/audio-pipeline.md`).
    This one is dependency-free and deterministic, which is what makes the
    endpoint logic testable without a microphone.
    """

    sample_rate: int = 16000
    frame_ms: int = 32
    threshold: float = 0.02
    end_silence_ms: int = 500
    min_speech_ms: int = 200
    _noise: float = field(default=0.002, init=False)
    _speech_ms: int = field(default=0, init=False)
    _silence_ms: int = field(default=0, init=False)
    _gap_ms: int = field(default=0, init=False)
    _in_speech: bool = field(default=False, init=False)

    @property
    def frame_samples(self) -> int:
        return int(self.sample_rate * self.frame_ms / 1000)

    def reset(self) -> None:
        self._speech_ms = 0
        self._silence_ms = 0
        self._gap_ms = 0
        self._in_speech = False

    def feed(self, frame: list[float]) -> VadEvent:
        energy = _rms(frame)
        speech = energy > max(self.threshold, self._noise * 3.0)
        if not speech:
            self._noise += (energy - self._noise) * NOISE_FLOOR_DECAY
        else:
            self._noise = min(self._noise + NOISE_FLOOR_RISE, self.threshold)

        if not self._in_speech:
            if speech:
                self._speech_ms += self.frame_ms
                self._gap_ms = 0
                if self._speech_ms >= self.min_speech_ms:
                    self._in_speech = True
                    self._silence_ms = 0
                    return VadEvent.START
            else:
                # Speech has gaps between syllables; reset only after a real pause.
                self._gap_ms += self.frame_ms
                if self._gap_ms >= SPEECH_GAP_MS:
                    self._speech_ms = 0
            return VadEvent.SILENCE

        if speech:
            self._silence_ms = 0
            return VadEvent.SPEECH
        self._silence_ms += self.frame_ms
        if self._silence_ms >= self.end_silence_ms:
            self._in_speech = False
            self._speech_ms = 0
            return VadEvent.END
        return VadEvent.SPEECH


def frames(samples: list[float], size: int) -> list[list[float]]:
    return [samples[index : index + size] for index in range(0, len(samples), size)]


def _rms(frame: list[float]) -> float:
    if not frame:
        return 0.0
    return (sum(sample * sample for sample in frame) / len(frame)) ** 0.5
