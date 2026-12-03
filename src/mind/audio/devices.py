"""Audio sources: wav files for tests, ALSA capture for a real room."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

from .wavfile import read_wav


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


def _decode(raw: bytes) -> list[float]:
    import array
    import sys

    values = array.array("h")
    values.frombytes(raw)
    if sys.byteorder == "big":
        values.byteswap()
    return [value / 32768.0 for value in values]
