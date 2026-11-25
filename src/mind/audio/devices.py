"""Audio sources and sinks: wav files for tests, ALSA tools for a real room."""

from __future__ import annotations

import fcntl
import logging
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from .wavfile import read_wav

WRITE_SLICE_MS = 20
# Stopping the writer is how a tentative barge-in pauses playback, so what sits
# in the pipe is the delay between "stop" and silence at the speaker. The
# default pipe holds about two seconds of 24 kHz mono, far too much; 4 KiB is
# about 85 ms, plus the player's own 150 ms buffer. F_SETPIPE_SZ is Linux-only
# and may be refused; playback then keeps the old, slower pause.
SPEAKER_PIPE_BYTES = 4096
SPEAKER_BUFFER_US = 150_000
SPEAKER_PERIOD_US = 25_000
PAUSE_POLL_S = 0.005


def write_slice_samples(rate: int) -> int:
    """How many samples one cancellable write slice holds at this rate."""
    return max(1, int(rate * WRITE_SLICE_MS / 1000))


def wav_frames(path: Path, frame_samples: int, *, realtime: bool, rate: int = 16000) -> Iterator[list[float]]:
    samples = read_wav(path, rate)
    step = frame_samples
    for index in range(0, len(samples), step):
        yield samples[index : index + step]
        if realtime:
            time.sleep(step / rate)


def microphone_frames(
    *,
    rate: int = 16000,
    frame_samples: int = 512,
    device: str = "",
) -> Iterator[list[float]]:
    command = ["arecord", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw"]
    if device:
        command[1:1] = ["-D", device]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert process.stdout is not None
    bytes_per_frame = frame_samples * 2
    try:
        while True:
            chunk = process.stdout.read(bytes_per_frame)
            if not chunk or len(chunk) < bytes_per_frame:
                return
            yield _decode(chunk)
    finally:
        process.terminate()
        process.wait(timeout=2)


def play(samples: list[float], rate: int, *, device: str = "") -> None:
    command = ["aplay", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw"]
    if device:
        command[1:1] = ["-D", device]
    process = subprocess.run(command, input=_encode(samples), timeout=120)
    process.check_returncode()


def _decode(raw: bytes) -> list[float]:
    import array
    import sys

    values = array.array("h")
    values.frombytes(raw)
    if sys.byteorder == "big":
        values.byteswap()
    return [value / 32768.0 for value in values]


def _encode(samples: list[float]) -> bytes:
    import array
    import sys

    values = array.array("h", (max(-32768, min(32767, int(sample * 32767))) for sample in samples))
    if sys.byteorder == "big":
        values.byteswap()
    return values.tobytes()


def _cap_pipe(stream) -> None:
    """Shrink the OS pipe so stopping the writer is heard within ~250 ms."""
    if stream is None:
        return
    try:
        fcntl.fcntl(stream.fileno(), fcntl.F_SETPIPE_SZ, SPEAKER_PIPE_BYTES)
    except (AttributeError, OSError) as exc:
        logging.getLogger(__name__).warning(
            "could not cap the playback pipe (%s); pausing playback will be slow", exc
        )


def write_slices(
    sink,
    samples: list[float],
    rate: int,
    *,
    cancel: threading.Event | None = None,
    pause: threading.Event | None = None,
) -> int:
    """Write in 20 ms slices, standing still at a boundary while `pause` is set.

    Pausing instead of killing the player is what makes a false barge-in
    recoverable: the queued audio stays queued and the loop resumes at the next
    slice, so the sentence continues where it stopped rather than being
    repeated. `cancel` still wins: it is the committed interrupt.
    """
    step = write_slice_samples(rate)
    written = 0
    for index in range(0, len(samples), step):
        if cancel is not None and cancel.is_set():
            break
        while pause is not None and pause.is_set():
            if cancel is not None and cancel.is_set():
                return written
            time.sleep(PAUSE_POLL_S)
        piece = samples[index : index + step]
        sink.write(_encode(piece))
        sink.flush()
        written += len(piece)
    return written


class Speaker:
    """One long-lived playback process instead of one per sentence.

    Spawning `aplay` per chunk leaves a gap of tens to hundreds of milliseconds
    between sentences, which is heard as choppiness even when the synthesis is
    continuous.
    """

    def __init__(self, rate: int, device: str = "") -> None:
        command = [
            "aplay", "-q",
            "--buffer-time", str(SPEAKER_BUFFER_US),
            "--period-time", str(SPEAKER_PERIOD_US),
            "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw",
        ]
        if device:
            command[1:1] = ["-D", device]
        self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._rate = rate
        _cap_pipe(self._process.stdin)

    @property
    def rate(self) -> int:
        return self._rate

    def write(
        self,
        samples: list[float],
        *,
        cancel: threading.Event | None = None,
        pause: threading.Event | None = None,
    ) -> int:
        """Write in 20 ms slices and return how many samples actually went out.

        A whole-sentence write blocks for seconds, so the interrupt flag was
        only ever seen after the sentence had been spoken. Slicing bounds that
        to one slice: the caller calls `abort()` once this returns early.
        """
        if self._process.stdin is None:
            return 0
        return write_slices(
            self._process.stdin, samples, self._rate, cancel=cancel, pause=pause
        )

    def abort(self) -> None:
        """Stop mid-sentence: used when the user starts talking over us."""
        if self._process.poll() is None:
            self._process.kill()
        if self._process.stdin is not None:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        self._process.wait(timeout=5)

    def close(self) -> None:
        if self._process.stdin is not None:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        self._process.wait(timeout=10)
