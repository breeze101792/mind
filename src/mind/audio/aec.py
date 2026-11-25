"""Acoustic echo cancellation and the double-talk gate.

WebRTC's AEC3 needs a far-end reference aligned with the near-end capture.
`ReferenceBuffer` carries that reference from playback to capture; the delay
between them is a property of the device and must be calibrated on hardware.
"""

from __future__ import annotations

import logging
import threading
from collections import deque

logger = logging.getLogger(__name__)

AEC_FRAME_MS = 10
AEC_FRAME_SAMPLES = 160
PCM16_SCALE = 32767.0
DEFAULT_MAX_REFERENCE_S = 3.0


class EchoCanceller:
    def __init__(self, *, sample_rate: int = 16000, delay_ms: int = 0) -> None:
        from pywebrtc_audio import EchoCanceller as _WebrtcAec

        self._aec = _WebrtcAec()
        self._sample_rate = sample_rate
        if delay_ms:
            self._aec.stream_delay_ms = delay_ms
        self._frame = int(sample_rate * AEC_FRAME_MS / 1000)
        self._capture_carry: list[float] = []
        # The cleaned stream lags capture by up to one frame. Priming the emit
        # side with one frame of silence lets `process_chunk` return exactly as
        # many samples as it was given; without it the reference timeline would
        # have to read a partial frame, which is how it drifted 1.25x.
        self._cleaned_carry: list[float] = self._silent_carry()
        # Set by the playback threads, consumed by the capture thread. The
        # carries are only ever touched here, on the capture thread, because a
        # reset landing inside the frame loop spliced 159 zeros into a chunk and
        # then had its own work overwritten by the carry update below.
        self._idle_pending = False

    @property
    def frame(self) -> int:
        return self._frame

    def process(self, capture: list[float], reference: list[float]) -> list[float]:
        """Clean one 10 ms capture frame against one reference frame.

        The capture comes first; the reference is what we are playing. The
        argument order was determined by feeding a mix as the first argument and
        one component as the second: the other component survives.
        """
        import numpy as np

        if len(capture) != self._frame:
            raise ValueError(f"expected {self._frame} samples, got {len(capture)}")
        if len(reference) != self._frame:
            raise ValueError(f"expected {self._frame} reference samples, got {len(reference)}")
        captured = np.asarray(capture, dtype=np.float32)
        reference = np.asarray(reference, dtype=np.float32)
        # The binding is far more effective on int16 than on float32: measured
        # 23 dB against 7 dB on the same recording. Convert at the boundary.
        cleaned = self._aec.process(_to_pcm16(captured), _to_pcm16(reference))
        return [float(value) / PCM16_SCALE for value in cleaned]

    def process_chunk(self, chunk: list[float], reference: "ReferenceBuffer") -> list[float]:
        """Cancel echo on a capture chunk of any length, preserving its length.

        Both sides run in whole 10 ms frames, carried across calls: N captured
        samples consume exactly N reference samples (over the frame cycle), one
        reference read per processed frame.
        """
        # An idle transition requested while we were busy takes effect here, at
        # the start of a call: never in the middle of one, where it would splice
        # silence into the chunk and then be overwritten by the carry update.
        if self._idle_pending:
            self._idle_pending = False
            self._capture_carry = []
            self._cleaned_carry = self._silent_carry()
        pending = self._capture_carry + list(chunk)
        index = 0
        cleaned: list[float] = []
        while index + self._frame <= len(pending):
            frame = pending[index : index + self._frame]
            cleaned.extend(self.process(frame, reference.read(self._frame)))
            index += self._frame
        self._capture_carry = pending[index:]
        emitted = self._cleaned_carry + cleaned
        out, self._cleaned_carry = emitted[: len(chunk)], emitted[len(chunk) :]
        return out

    def flush(self) -> list[float]:
        """The cleaned samples still held back, for the end of the stream.

        `process_chunk` returns exactly what it was given, so up to one frame of
        cleaned audio is still held when capture stops, and the last 10-20 ms of
        an utterance lives there. The capture carry is dropped: it never made a
        whole frame, so the canceller never saw it.
        """
        tail, self._cleaned_carry = self._cleaned_carry, self._silent_carry()
        self._capture_carry = []
        return tail

    def mark_idle(self) -> None:
        """Nothing is playing: the carried samples belong to the previous answer.

        Replayed into the next answer they would prepend a stale fragment of the
        old echo to it, and `flush` would emit one at the end of the session.

        Called from the playback threads, so it only raises a flag; the capture
        thread applies the reset at the top of its next `process_chunk`. Touching
        the carries from here raced the frame loop: a reset landing mid-loop
        spliced silence into the chunk, and one landing before the loop's own
        carry update was overwritten by it, so the stale tail survived anyway.
        """
        self._idle_pending = True

    def _silent_carry(self) -> list[float]:
        return [0.0] * (self._frame - 1)


class ReferenceBuffer:
    """What we are playing, in the order the microphone will hear it.

    The buffer owns the capture rate; playback samples are resampled on the way
    in. Resampling is stateful across pushes, because a per-call linear
    resample breaks at every seam and walks the timeline.
    """

    def __init__(self, rate: int, *, max_seconds: float = DEFAULT_MAX_REFERENCE_S) -> None:
        self._rate = rate
        self._capacity = max(1, int(rate * max_seconds))
        self._samples: deque[float] = deque()
        self._lock = threading.Lock()
        self._position = 0.0
        self._previous = 0.0
        self._primed = False

    def push(self, samples: list[float], src_rate: int) -> bool:
        """Append playback samples, resampled to the capture rate.

        Returns False when the source rate is unusable (ERR-AUD-007); the caller
        must stop pushing and degrade the session to half-duplex.
        """
        if not samples:
            return True
        if src_rate <= 0:
            logger.warning("reference buffer: unusable source rate %r, dropped %s samples", src_rate, len(samples))
            return False
        resampled = self._resample(samples, src_rate)
        with self._lock:
            self._samples.extend(resampled)
            # Drop from the tail: the head is what the microphone is hearing.
            for _ in range(len(self._samples) - self._capacity):
                self._samples.pop()
        return True

    def _resample(self, samples: list[float], src_rate: int) -> list[float]:
        ratio = self._rate / src_rate
        if ratio == 1.0:
            self._previous = samples[-1]
            self._primed = True
            self._position = 0.0
            return list(samples)
        # `_position` is the next output sample's place in input-sample units,
        # kept across pushes, so the output timeline never restarts.
        extended = [self._previous, *samples] if self._primed else [samples[0], *samples]
        self._primed = True
        span = len(samples)
        step = 1.0 / ratio
        position = self._position
        out: list[float] = []
        while int(position) < span:
            left = int(position)
            weight = position - left
            out.append(extended[left] * (1.0 - weight) + extended[left + 1] * weight)
            position += step
        self._position = position - span
        self._previous = samples[-1]
        return out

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


class DoorGate:
    """While the far end is active, only the level above our own echo counts.

    The threshold is the echo of our own voice at this microphone, times the
    margin calibration measured. It is deliberately applied to the raw frame,
    not the residual: the number was measured on the raw signal, and a room
    like this swings from 0.6 to 21 dB of ERLE, which is no basis for a
    threshold. `residual_rms` and `far_active` exist only so this can stand in
    for `EchoGate`.
    """

    def __init__(self, *, threshold: float) -> None:
        self._threshold = threshold

    @property
    def threshold(self) -> float:
        return self._threshold

    def is_user_speech(self, *, near_rms: float, residual_rms: float, far_active: bool) -> bool:
        return near_rms > self._threshold


def apply_to_chunk(
    aec: EchoCanceller,
    chunk: list[float],
    reference: "ReferenceBuffer",
    far_active: "threading.Event",
) -> list[float]:
    """Cancel echo on one capture chunk, preserving its length.

    Skipped entirely while nothing is playing: AEC needs a far-end reference,
    and running it without one only risks damaging the capture. The first idle
    chunk after playback resets the carried samples, so nothing from the answer
    that just ended reaches the next one.
    """
    if not far_active.is_set():
        aec.mark_idle()
        return chunk
    return aec.process_chunk(chunk, reference)


def _to_pcm16(samples: "object") -> "object":
    import numpy as np

    scaled = np.clip(np.asarray(samples, dtype=np.float32) * PCM16_SCALE, -32768, 32767)
    return scaled.astype(np.int16)
