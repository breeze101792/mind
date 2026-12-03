"""The macOS backend: miniaudio playback behind the port (ADR-0023).

`PlaybackDevice.start()` is a pull: the device's own thread asks the generator
for exactly `required_frames` and the binding copies back the bytes it returns.
The generator therefore only moves data that was already encoded on the playback
thread — no resampling, no float-to-int conversion, no sanitising (RISK-0005).
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Iterator
from typing import Any

from _miniaudio import ffi, lib
from miniaudio import MiniaudioError, PlaybackDevice, SampleFormat

from .player import (
    BYTES_PER_S16_SAMPLE,
    PAUSE_POLL_S,
    WRITE_SLICE_MS,
    DeviceInfo,
    _encode,
    write_slice_samples,
)

CHANNELS = 1
# `buffersize_msec` is the period, not the total buffer; `callback_periods` is
# how many of them the device holds, so 20 ms * 2 = 40 ms of device latency.
PERIOD_MS = 20
CALLBACK_PERIODS = 2
QUEUE_PERIODS = 3
# A player that misses this many periods in a row while the writer is running is
# not starving, it is gone. One miss is only a padded slice (ERR-AUD-009).
UNDERRUN_LIMIT = 10
DRAIN_POLL_S = 0.005
# The device should pull one period well inside its own lag; a `put` that waits
# this long without progress means it stopped pulling but still says running.
STALL_TIMEOUT_S = (QUEUE_PERIODS * WRITE_SLICE_MS + PERIOD_MS * CALLBACK_PERIODS) / 1000
KIND_BY_DEVICE_TYPE = {
    int(lib.ma_device_type_playback): "output",
    int(lib.ma_device_type_capture): "input",
}


class Speaker:
    """miniaudio playback: 20 ms slices queued between the writer and the device."""

    def __init__(self, rate: int, device: str = "", *, margin_ms: int = 0) -> None:
        self._rate = rate
        self._margin_ms = margin_ms
        self._slice_samples = write_slice_samples(rate)
        self._slice_bytes = self._slice_samples * BYTES_PER_S16_SAMPLE
        self._silence = bytes(self._slice_bytes)
        self._queue: "queue.Queue[bytes]" = queue.Queue(maxsize=QUEUE_PERIODS)
        self._carry = b""
        self._paused = False
        self._writing = False
        self._aborting = False
        self._closing = False
        self._underrun = False
        self._missed_periods = 0
        self._error: Exception | None = None
        self._device: PlaybackDevice | None = None
        self._generator: Iterator[bytes] | None = None
        try:
            self._device = _open_playback(rate, device)
            self._generator = self._callback()
            next(self._generator)
            self._device.start(self._generator)
        except MiniaudioError as exc:
            self._close_quietly()
            raise OSError(f"miniaudio cannot play on device {device or 'default'}: {exc}") from exc

    @property
    def rate(self) -> int:
        return self._rate

    @property
    def lag_ms(self) -> float:
        """Queued slices plus the device's own buffer, in milliseconds."""
        return QUEUE_PERIODS * WRITE_SLICE_MS + PERIOD_MS * CALLBACK_PERIODS

    @property
    def error(self) -> Exception | None:
        return self._error

    def take_underrun(self) -> bool:
        flag, self._underrun = self._underrun, False
        return flag

    def write(
        self,
        samples: list[float],
        *,
        cancel: threading.Event | None = None,
        pause: threading.Event | None = None,
    ) -> int:
        """Queue 20 ms slices; block while `pause` is set instead of consuming.

        The device keeps running throughout: `pause` only stops the writer, so
        the queue is not consumed and the next call continues at the same
        sample. `abort()` sets a flag the blocked `put` polls, which is what
        lets an interrupted write return.
        """
        written = 0
        self._writing = True
        try:
            for index in range(0, len(samples), self._slice_samples):
                if cancel is not None and cancel.is_set():
                    break
                while pause is not None and pause.is_set():
                    self._paused = True
                    if self._error is not None or self._aborting:
                        return written
                    if cancel is not None and cancel.is_set():
                        return written
                    time.sleep(PAUSE_POLL_S)
                self._paused = False
                piece = samples[index : index + self._slice_samples]
                if not self._put(_encode(piece)):
                    break
                written += len(piece)
        finally:
            self._paused = False
            self._writing = False
        return written

    def abort(self) -> None:
        """Drop the queue and feed silence; a blocked `put` sees the flag.

        Terminal: the caller closes the player after this. Writing again is a
        no-op that returns 0, never a reopen.
        """
        self._aborting = True
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def close(self, drain: bool = True) -> None:
        """Stop the device; `drain` first lets what it already holds play out.

        The device keeps pulling during the drain window, so the queue empties at
        the rate it plays. The wait is bounded by `lag_ms + margin_ms`; past that
        the tail is cut rather than holding the session open.
        """
        if drain and self._device is not None:
            deadline = time.monotonic() + (self.lag_ms + self._margin_ms) / 1000
            while not self._queue.empty() and time.monotonic() < deadline:
                time.sleep(DRAIN_POLL_S)
            # The device still holds what it already pulled, so one lag of
            # silence is not a cut short.
            left = deadline - time.monotonic()
            if left > 0:
                time.sleep(min(left, self.lag_ms / 1000))
        self._closing = True
        self._close_quietly()

    def _callback(self) -> Iterator[bytes]:
        required = yield b""
        while True:
            required = yield self._next_bytes(required)

    def _next_bytes(self, required: int) -> bytes:
        """Exactly `required` frames; silence only while paused or aborting.

        `_closing` deliberately does not short-circuit: `close(drain=True)` lets
        the device keep pulling the queue dry before it stops.
        """
        needed = required * BYTES_PER_S16_SAMPLE
        if self._aborting or self._paused:
            return self._silence_for(needed)
        block = self._take(needed)
        if block is None:
            self._note_missed_period()
            return self._silence_for(needed)
        self._missed_periods = 0
        return block

    def _take(self, needed: int) -> bytes | None:
        while len(self._carry) < needed:
            try:
                self._carry += self._queue.get_nowait()
            except queue.Empty:
                return None
        block, self._carry = self._carry[:needed], self._carry[needed:]
        return block

    def _silence_for(self, needed: int) -> bytes:
        return self._silence if needed == self._slice_bytes else bytes(needed)

    def _note_missed_period(self) -> None:
        if not self._writing or self._closing:
            # Between sentences, and while draining, the queue is empty by
            # design, not starved.
            return
        self._missed_periods += 1
        self._underrun = True
        if self._missed_periods >= UNDERRUN_LIMIT and self._error is None:
            self._error = OSError(
                f"output device stopped consuming audio ({self._missed_periods} missed periods)"
            )

    def _put(self, block: bytes) -> bool:
        waited = 0.0
        while True:
            if self._aborting or self._error is not None:
                return False
            if self._device is None or not self._device.running:
                self._fail(OSError("output device stopped"))
                return False
            try:
                self._queue.put(block, timeout=PAUSE_POLL_S)
                return True
            except queue.Full:
                # A full queue is normal for a moment; a full queue that never
                # drains means the device stopped pulling while still claiming to
                # run, which would block the speak thread forever.
                waited += PAUSE_POLL_S
                if waited >= STALL_TIMEOUT_S:
                    self._fail(OSError("output device stopped consuming audio (queue full)"))
                    return False

    def _fail(self, exc: Exception) -> None:
        if self._error is None:
            self._error = exc

    def _close_quietly(self) -> None:
        device, self._device = self._device, None
        self._generator = None
        if device is None:
            return
        for step in (device.stop, device.close):
            try:
                step()
            except MiniaudioError as exc:
                self._fail(exc)


def _open_playback(rate: int, device: str) -> PlaybackDevice:
    """The one device constructor; tests replace it with a fake device."""
    return PlaybackDevice(
        output_format=SampleFormat.SIGNED16,
        nchannels=CHANNELS,
        sample_rate=rate,
        buffersize_msec=PERIOD_MS,
        device_id=device_id(device, kind="output"),
        callback_periods=CALLBACK_PERIODS,
    )


def list_devices() -> tuple[list[DeviceInfo], list[DeviceInfo]]:
    """Playback and capture devices from the miniaudio context, with the default marked.

    The public `miniaudio.Devices` helper does not return `isDefault`, so this
    walks the same C context through its enumeration callback instead.
    """
    context = ffi.new("ma_context*")
    if lib.ma_context_init(ffi.NULL, 0, ffi.NULL, context) != lib.MA_SUCCESS:
        raise MiniaudioError("cannot init the miniaudio context")
    outputs: list[DeviceInfo] = []
    inputs: list[DeviceInfo] = []

    def collect(pContext, device_type, info, user_data) -> int:
        kind = KIND_BY_DEVICE_TYPE.get(int(device_type))
        if kind is not None:
            found = outputs if kind == "output" else inputs
            found.append(
                DeviceInfo(
                    kind=kind,
                    index=len(found),
                    name=ffi.string(info.name).decode(),
                    default=bool(info.isDefault),
                    selector=ffi.new("ma_device_id *", info.id),
                )
            )
        return 1

    callback = ffi.callback("ma_enum_devices_callback_proc")(collect)
    try:
        result = lib.ma_context_enumerate_devices(context, callback, ffi.NULL)
        if result != lib.MA_SUCCESS:
            raise MiniaudioError("cannot enumerate audio devices", result)
    finally:
        lib.ma_context_uninit(context)
    return outputs, inputs


def device_id(selector: str, *, kind: str) -> Any:
    """The miniaudio id for a `[audio] input_device`/`output_device` selector.

    The selector is the index or the exact name `mind-audio devices` prints;
    empty means the system default.
    """
    if not selector:
        return None
    outputs, inputs = list_devices()
    devices = outputs if kind == "output" else inputs
    if selector.isdigit() and int(selector) < len(devices):
        return devices[int(selector)].selector
    for device in devices:
        if device.name == selector:
            return device.selector
    raise OSError(f"no {kind} device matches {selector!r}; run `mind-audio devices` to list them")
