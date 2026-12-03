"""The capture port: whole VAD frames out, one backend per platform (ADR-0023).

The device hands over whole periods and the port promises exactly
`frame_samples` samples per item, so the playback side never sees a partial
frame. `arecord` already reads fixed frames and stays byte for byte as it was;
miniaudio's callback drops periods into one bounded queue that the consumer
re-blocks with a carry of its own.
"""

from __future__ import annotations

import queue
from collections.abc import Iterator

from ..core.config import PLAYER_ALSA
from .devices import _decode, microphone_frames
from .player import BYTES_PER_S16_SAMPLE, select_backend

# One VAD frame at 16 kHz; equal to the default `[audio] frame_ms`.
CAPTURE_PERIOD_MS = 32
CAPTURE_CHANNELS = 1
# Deep enough to absorb scheduling jitter and nothing more (128 ms at 16 kHz).
# It is the whole buffer: the consumer holds only one partial frame.
CAPTURE_QUEUE_PERIODS = 4
FRAME_GET_TIMEOUT_S = 0.2


class FrameBridge:
    """Device periods in, fixed frames out; the audio thread never blocks.

    The queue is bounded and the consumer keeps no buffer beyond one partial
    frame, so nothing stale can pile up unnoticed. A full queue drops the oldest
    period and counts it: dropping is a symptom of a consumer that cannot keep
    up, and the count is what `session --debug` prints.
    """

    def __init__(self, frame_samples: int, *, periods: int = CAPTURE_QUEUE_PERIODS) -> None:
        self.frame_bytes = frame_samples * BYTES_PER_S16_SAMPLE
        self._periods: "queue.Queue[bytes]" = queue.Queue(maxsize=periods)
        self._carry = bytearray()
        self._closed = False
        self.dropped = 0

    def push(self, raw: bytes) -> None:
        """Called from the device callback; must never block."""
        try:
            self._periods.put_nowait(raw)
            return
        except queue.Full:
            self.dropped += 1
        try:
            self._periods.get_nowait()
        except queue.Empty:
            pass
        try:
            self._periods.put_nowait(raw)
        except queue.Full:
            pass

    def frames(self) -> Iterator[list[float]]:
        """Whole frames in order; only the consumer thread touches the carry."""
        while not self._closed:
            try:
                raw = self._periods.get(timeout=FRAME_GET_TIMEOUT_S)
            except queue.Empty:
                continue
            self._carry += raw
            while len(self._carry) >= self.frame_bytes:
                block = bytes(self._carry[: self.frame_bytes])
                del self._carry[: self.frame_bytes]
                yield _decode(block)

    def discard(self) -> None:
        """Drop the queued periods and the partial frame; a rejected barge-in."""
        _drain(self._periods)
        self._carry.clear()

    def close(self) -> None:
        self._closed = True


class ArecordCapture:
    """The Linux backend: `arecord` blocks until a whole frame is read."""

    dropped = 0

    def __init__(self, *, rate: int, frame_samples: int, device: str = "") -> None:
        self._stream = microphone_frames(rate=rate, frame_samples=frame_samples, device=device)

    def frames(self) -> Iterator[list[float]]:
        return self._stream

    def discard(self) -> None:
        """Nothing is buffered here: `arecord` blocks on the device itself."""

    def close(self) -> None:
        self._stream.close()


class MiniaudioCapture:
    """The macOS backend: a capture device behind the frame bridge."""

    def __init__(self, *, rate: int, frame_samples: int, device: str = "") -> None:
        from miniaudio import CaptureDevice, MiniaudioError, SampleFormat

        from .player_miniaudio import device_id

        self._bridge = FrameBridge(frame_samples)
        self._device: CaptureDevice | None = None
        self._generator: Iterator[None] | None = None
        try:
            self._device = CaptureDevice(
                input_format=SampleFormat.SIGNED16,
                nchannels=CAPTURE_CHANNELS,
                sample_rate=rate,
                buffersize_msec=CAPTURE_PERIOD_MS,
                device_id=device_id(device, kind="input"),
            )
            self._generator = self._callback()
            next(self._generator)
            self._device.start(self._generator)
        except MiniaudioError as exc:
            self._close_device()
            self._bridge.close()
            raise OSError(f"miniaudio cannot record from device {device or 'default'}: {exc}") from exc

    def frames(self) -> Iterator[list[float]]:
        return self._bridge.frames()

    @property
    def dropped(self) -> int:
        return self._bridge.dropped

    def discard(self) -> None:
        self._bridge.discard()

    def close(self) -> None:
        self._close_device()
        self._bridge.close()

    def _close_device(self) -> None:
        device, self._device = self._device, None
        self._generator = None
        if device is not None:
            try:
                device.stop()
            finally:
                device.close()

    def _callback(self) -> Iterator[None]:
        samples = yield
        while True:
            self._bridge.push(samples.tobytes())
            samples = yield


def open_capture(
    *, rate: int, frame_samples: int, device: str = "", backend: str = "auto"
) -> ArecordCapture | MiniaudioCapture:
    """Open the capture device behind the port, or refuse loudly (ERR-CFG-004)."""
    resolved = select_backend(backend)
    if resolved == PLAYER_ALSA:
        return ArecordCapture(rate=rate, frame_samples=frame_samples, device=device)
    return MiniaudioCapture(rate=rate, frame_samples=frame_samples, device=device)


def _drain(target: "queue.Queue[bytes]") -> None:
    while True:
        try:
            target.get_nowait()
        except queue.Empty:
            return
