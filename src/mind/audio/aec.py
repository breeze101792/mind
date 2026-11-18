"""Acoustic echo cancellation and the double-talk gate.

WebRTC's AEC3 needs a far-end reference aligned with the near-end capture.
`ReferenceBuffer` carries that reference from playback to capture; the delay
between them is a property of the device and must be calibrated on hardware.
"""

from __future__ import annotations

import threading
from collections import deque

AEC_FRAME_MS = 10
AEC_FRAME_SAMPLES = 160


class EchoCanceller:
    def __init__(self, *, sample_rate: int = 16000, delay_ms: int = 0) -> None:
        from pywebrtc_audio import EchoCanceller as _WebrtcAec

        self._aec = _WebrtcAec()
        self._sample_rate = sample_rate
        if delay_ms:
            self._aec.stream_delay_ms = delay_ms
        self._frame = int(sample_rate * AEC_FRAME_MS / 1000)

    def process(self, far: list[float], near: list[float]) -> list[float]:
        """Both arguments must be one 10 ms frame; returns the cleaned near end."""
        import numpy as np

        if len(near) != self._frame:
            raise ValueError(f"expected {self._frame} samples, got {len(near)}")
        reference = np.zeros(self._frame, dtype=np.float32)
        if far:
            reference[: min(len(far), self._frame)] = np.asarray(far[: self._frame], dtype=np.float32)
        captured = np.asarray(near, dtype=np.float32)
        # pywebrtc-audio takes the capture stream first and the reference second.
        cleaned = self._aec.process(captured, reference)
        return [float(value) for value in cleaned]


class ReferenceBuffer:
    """What we are playing, in the order the microphone will hear it."""

    def __init__(self) -> None:
        self._samples: deque[float] = deque()
        self._lock = threading.Lock()

    def push(self, samples: list[float]) -> None:
        with self._lock:
            self._samples.extend(samples)

    def read(self, count: int) -> list[float]:
        with self._lock:
            chunk = [self._samples.popleft() for _ in range(min(count, len(self._samples)))]
        return chunk + [0.0] * (count - len(chunk))

    def clear(self) -> None:
        with self._lock:
            self._samples.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._samples)


class EchoGate:
    """While the far end is active, only strong residual counts as the user."""

    def __init__(self, *, residual_ratio: float = 0.35, floor: float = 0.01) -> None:
        self._ratio = residual_ratio
        self._floor = floor

    def is_user_speech(self, *, near_rms: float, residual_rms: float, far_active: bool) -> bool:
        if not far_active:
            return near_rms > self._floor
        if residual_rms <= self._floor:
            return False
        return residual_rms > near_rms * self._ratio


def apply_to_chunk(
    aec: EchoCanceller,
    chunk: list[float],
    reference: "ReferenceBuffer",
    far_active: "threading.Event",
) -> list[float]:
    """Cancel echo on one capture chunk, preserving its length.

    Skipped entirely while nothing is playing: AEC needs a far-end reference,
    and running it without one only risks damaging the capture.
    """
    if not far_active.is_set():
        return chunk
    cleaned: list[float] = []
    for index in range(0, len(chunk), AEC_FRAME_SAMPLES):
        frame = chunk[index : index + AEC_FRAME_SAMPLES]
        if len(frame) < AEC_FRAME_SAMPLES:
            frame = frame + [0.0] * (AEC_FRAME_SAMPLES - len(frame))
        cleaned.extend(aec.process(frame, reference.read(AEC_FRAME_SAMPLES)))
    return cleaned[: len(chunk)]
