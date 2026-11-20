"""Audio sources and sinks: wav files for tests, ALSA tools for a real room."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from .wavfile import read_wav

WRITE_SLICE_MS = 20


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


class Speaker:
    """One long-lived playback process instead of one per sentence.

    Spawning `aplay` per chunk leaves a gap of tens to hundreds of milliseconds
    between sentences, which is heard as choppiness even when the synthesis is
    continuous.
    """

    def __init__(self, rate: int, device: str = "") -> None:
        command = ["aplay", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw"]
        if device:
            command[1:1] = ["-D", device]
        self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._rate = rate

    @property
    def rate(self) -> int:
        return self._rate

    def write(self, samples: list[float], *, cancel: threading.Event | None = None) -> int:
        """Write in 20 ms slices and return how many samples actually went out.

        A whole-sentence write blocks for seconds, so the interrupt flag was
        only ever seen after the sentence had been spoken. Slicing bounds that
        to one slice: the caller calls `abort()` once this returns early.
        """
        if self._process.stdin is None:
            return 0
        step = write_slice_samples(self._rate)
        written = 0
        for index in range(0, len(samples), step):
            if cancel is not None and cancel.is_set():
                break
            piece = samples[index : index + step]
            self._process.stdin.write(_encode(piece))
            self._process.stdin.flush()
            written += len(piece)
        return written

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
