"""Minimal 16-bit PCM wav helpers built on the standard library."""

from __future__ import annotations

import wave
from pathlib import Path


def read_wav(path: Path, target_rate: int = 16000) -> list[float]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        if width != 2:
            raise ValueError(f"expected 16-bit audio, got {width * 8}-bit")
        raw = handle.readframes(handle.getnframes())
    samples = _decode_pcm16(raw, channels)
    return _resample(samples, rate, target_rate) if rate != target_rate else samples


def write_wav(path: Path, samples: list[float], rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(_encode_pcm16(samples))


def _decode_pcm16(raw: bytes, channels: int) -> list[float]:
    import array
    import sys

    values = array.array("h")
    values.frombytes(raw)
    if sys.byteorder == "big":
        values.byteswap()
    if channels == 1:
        return [value / 32768.0 for value in values]
    mono = []
    for index in range(0, len(values), channels):
        chunk = values[index : index + channels]
        mono.append(sum(chunk) / len(chunk) / 32768.0)
    return mono


def _encode_pcm16(samples: list[float]) -> bytes:
    import array
    import sys

    values = array.array("h", (max(-32768, min(32767, int(sample * 32767))) for sample in samples))
    if sys.byteorder == "big":
        values.byteswap()
    return values.tobytes()


def _resample(samples: list[float], src_rate: int, dst_rate: int) -> list[float]:
    if not samples:
        return []
    ratio = dst_rate / src_rate
    count = int(len(samples) * ratio)
    out = []
    for index in range(count):
        position = index / ratio
        left = int(position)
        right = min(left + 1, len(samples) - 1)
        weight = position - left
        out.append(samples[left] * (1 - weight) + samples[right] * weight)
    return out


def duration_s(samples: list[float], rate: int) -> float:
    return len(samples) / rate if rate else 0.0


def rms(samples: list[float]) -> float:
    if not samples:
        return 0.0
    return (sum(sample * sample for sample in samples) / len(samples)) ** 0.5


def samples_from_wav_bytes(data: bytes, target_rate: int | None = None) -> tuple[list[float], int]:
    """Decode a wav payload returned by an HTTP TTS service."""
    import io

    with wave.open(io.BytesIO(data), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    if width != 2:
        raise ValueError(f"expected 16-bit audio, got {width * 8}-bit")
    samples = _decode_pcm16(raw, channels)
    if target_rate and rate != target_rate:
        samples = _resample(samples, rate, target_rate)
        rate = target_rate
    return samples, rate
