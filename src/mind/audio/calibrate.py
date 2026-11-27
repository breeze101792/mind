"""Measure the room and derive audio settings from it.

Everything here is device-dependent: the delay between playback and capture,
how much echo the microphone actually hears, and the noise floor. The result is
written to `.mind/calibration.toml` and merged over `[audio]` at load time, so
`mind.toml` keeps the user's comments and intent.

The measurement is three independent steps. Each writes only the fields it
measured and leaves the rest of the file alone, so one of them can be re-run on
its own; the values derived from the measurements are recomputed from whatever
the file then holds.
"""

from __future__ import annotations

import logging
import math
import os
import subprocess
import time
import tomllib
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from ..core.config import BARGE_IN_MODES
from .aec import AEC_FRAME_SAMPLES, EchoCanceller
from .wavfile import read_wav, write_wav

RATE = 16000
WARMUP_CAPTURE_SECONDS = 0.4
DEFAULT_NOISE_FLOOR = 0.005
NOISE_SECONDS = 1.5
SPEECH_SECONDS = 2.5
LEAD_SECONDS = 1.0
TAIL_SECONDS = 0.8
WARMUP_SECONDS = 0.6
MEASURE_SECONDS = 1.4

# PipeWire holds back a capture buffer that never reaches the pipe if the
# process is terminated first; a short request latency flushes it continuously.
LATENCY_ARG = "--latency-msec=50"

VAD_FLOOR = 0.004
VAD_CEILING = 0.15
VAD_NOISE_FACTOR = 6.0
VAD_SPEECH_FRACTION = 0.4

ERLE_AEC_DB = 15.0
ECHO_PATH_FACTOR = 3.0   # echo above this multiple of the noise floor means speakers

CALIBRATION_NAME = "calibration.toml"

PLAYBACK_RATE = 24000
PLAYBACK_TONE_HZ = 440.0
PLAYBACK_TONE_AMPLITUDE = 0.05
PLAYBACK_PROBE_SECONDS = 5.0
PLAYBACK_SETTLE_S = 0.2

STIMULUS_SENTENCE = "I need you to check the build logs and summarize the failure."

# Steps run in this order.
STEP_NOISE = "noise"
STEP_ECHO = "echo"
STEP_BUFFER = "buffer"

STEPS = (STEP_NOISE, STEP_ECHO, STEP_BUFFER)
STEP_BY_NUMBER = {
    "1": STEP_NOISE,
    "2": STEP_ECHO,
    "3": STEP_BUFFER,
}
STEP_TITLES = {
    STEP_NOISE: "noise floor, nothing playing",
    STEP_ECHO: "echo path, one sentence played",
    STEP_BUFFER: "playback buffer, a 5 s tone",
}

# How far the user's voice must rise above the echo of our own playback for an
# energy gate to count it. The room decides the echo; this decides the safety
# margin, and it also absorbs the variation a single sentence does not show.
BARGE_IN_MARGIN = 2.0

CALIBRATION_KEYS = (
    "calibrated_at",
    "noise_floor_rms",
    "speech_level_rms",
    "echo_erle_db",
    "echo_path",
    "delay_ms",
    "vad_threshold",
    "barge_in",
    "barge_in_door",
    "sample_rate",
    "playback_buffer_ms",
)


def resolve_steps(names: list[str]) -> tuple[str, ...]:
    """Accept numbers or names, keep the canonical order, drop duplicates."""
    if not names:
        return STEPS
    chosen: set[str] = set()
    for name in names:
        key = name.strip().lower().replace("_", "-")
        step = STEP_BY_NUMBER.get(key, key)
        if step not in STEPS:
            raise ValueError(f"unknown calibration step {name!r}; choose from {', '.join(STEPS)}")
        chosen.add(step)
    return tuple(step for step in STEPS if step in chosen)


def _default_speaker():
    from .devices import Speaker

    return Speaker(PLAYBACK_RATE)


def measure_playback_buffer(open_speaker, *, seconds: float = PLAYBACK_PROBE_SECONDS) -> int:
    """How much audio the playback path accepts before it starts throttling, in ms.

    Writing N seconds takes N minus what the pipe and the sound server hold;
    `aplay` blocks once that buffer is full. Measured here so the number is not
    guessed, and because it shows why the microphone gate needs no constant: the
    write timeline already reconstructs the real end of playback (5 s of audio
    written in 3.2 s still ends at 5.0 s, measured 2026-11-19).
    """
    samples = [
        PLAYBACK_TONE_AMPLITUDE * math.sin(2 * math.pi * PLAYBACK_TONE_HZ * index / PLAYBACK_RATE)
        for index in range(int(PLAYBACK_RATE * seconds))
    ]
    speaker = open_speaker()
    try:
        time.sleep(PLAYBACK_SETTLE_S)
        started = time.monotonic()
        speaker.write(samples)
        elapsed = time.monotonic() - started
    finally:
        speaker.close()
    return int(max(0.0, seconds - elapsed) * 1000)


def calibration_path(data_dir: Path) -> Path:
    return data_dir / CALIBRATION_NAME


def load_calibration(path: Path) -> dict[str, object]:
    """Everything the file holds, including its timestamp; the schema key is not data.

    A file this cannot parse is reported and treated as absent. The daemon
    ignores such a file anyway (`config._calibration_overrides`), and refusing
    to start would leave the user no way to rewrite it.
    """
    if not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        logging.getLogger(__name__).warning("ignoring unreadable %s (%s)", path, exc)
        return {}
    return {key: value for key, value in data.items() if key != "schema_version"}


def load_overrides(path: Path) -> dict[str, object]:
    values = load_calibration(path)
    values.pop("calibrated_at", None)
    return values


def decide_barge_in(erle_db: float, *, echo_path: bool = True) -> str:
    """Headphones make the decision trivial: no echo to cancel, so listen freely.

    Below the ERLE a residual gate needs, the echo is still loud enough to
    decide on level alone, so the room gets the energy gate (`door`) rather
    than silence.
    """
    if not echo_path:
        return "aec"
    if erle_db >= ERLE_AEC_DB:
        return "aec"
    return "door"


def decide_vad_threshold(noise_floor: float, speech_level: float) -> float:
    """A threshold between the noise and the speech, never above 40% of speech.

    The earlier version clamped to a floor of 0.02 after applying the speech
    cap, so a quiet microphone produced a threshold above its own speech level
    and the VAD never fired.
    """
    threshold = max(noise_floor * VAD_NOISE_FACTOR, VAD_FLOOR)
    if speech_level > 0:
        threshold = min(threshold, speech_level * VAD_SPEECH_FRACTION)
    return round(min(max(threshold, VAD_FLOOR), VAD_CEILING), 4)


def derive(values: Mapping[str, object], *, fresh: frozenset[str] = frozenset()) -> dict[str, object]:
    """Recompute a derived setting when its inputs are known and this run touched one.

    A value already in the file is only recomputed when one of the measurements
    it follows was taken in this run. Otherwise a stale ERLE — 21 dB, from the
    synthetic stimulus — would re-enable barge-in after someone had judged the
    room and written `half-duplex` by hand.
    """
    out: dict[str, object] = {}
    noise = _number(values, "noise_floor_rms")
    speech = _number(values, "speech_level_rms")
    echo_inputs = {"noise_floor_rms", "speech_level_rms"}
    if noise is not None and speech is not None:
        if "echo_path" not in values or fresh & echo_inputs:
            out["echo_path"] = speech > noise * ECHO_PATH_FACTOR
        if "vad_threshold" not in values or fresh & echo_inputs:
            out["vad_threshold"] = decide_vad_threshold(noise, speech)
    erle = _number(values, "echo_erle_db")
    echo_path = out.get("echo_path", values.get("echo_path"))
    if erle is not None and isinstance(echo_path, bool):
        # A mode this build no longer knows is rewritten even when nothing was
        # measured: leaving it in the file makes every load warn and fall back.
        stale = values.get("barge_in") not in BARGE_IN_MODES
        if "barge_in" not in values or stale or "echo_erle_db" in fresh:
            out["barge_in"] = decide_barge_in(erle, echo_path=echo_path)
    if "barge_in_door" not in values or "speech_level_rms" in fresh:
        door = barge_in_door(values)
        if door is not None:
            out["barge_in_door"] = door
    return out


def barge_in_door(values: Mapping[str, object]) -> float | None:
    """The capture level the user must beat to be heard over our own playback.

    It is the echo of our voice at the microphone times a margin. The gate never
    needs to know how loud the user normally speaks, only how loud the room
    makes us — and this uses the raw echo, not the AEC residual, so a bad ERLE
    measurement cannot move it.
    """
    speech = _number(values, "speech_level_rms")
    if speech is None:
        return None
    return round(speech * BARGE_IN_MARGIN, 6)


def capture(seconds: float) -> np.ndarray:
    process = subprocess.Popen(
        ["parec", "--raw", "--format=float32le", "--rate", str(RATE), "--channels", "1", LATENCY_ARG],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    time.sleep(seconds)
    process.terminate()
    return np.frombuffer(process.stdout.read(), dtype=np.float32)


def capture_during_playback(stimulus: Path) -> np.ndarray:
    process = subprocess.Popen(
        ["parec", "--raw", "--format=float32le", "--rate", str(RATE), "--channels", "1", LATENCY_ARG],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    time.sleep(LEAD_SECONDS)
    subprocess.run(["paplay", str(stimulus)], check=True, timeout=60)
    time.sleep(TAIL_SECONDS)
    process.terminate()
    return np.frombuffer(process.stdout.read(), dtype=np.float32)


def estimate_delay(far: np.ndarray, near: np.ndarray) -> int:
    size = len(near) + len(far)
    correlation = np.fft.irfft(np.fft.rfft(near, size) * np.conj(np.fft.rfft(far, size)), size)
    low = int(0.3 * RATE)
    high = min(int(2.0 * RATE), size - 1)
    window = correlation[low:high]
    if not len(window):
        return 0
    return low + int(np.argmax(window))


def cancel_echo(far: np.ndarray, near: np.ndarray, delay_samples: int) -> np.ndarray:
    """Run AEC3 over the whole pair; the result is aligned with `near` sample for sample."""
    aec = EchoCanceller(delay_ms=int(delay_samples * 1000 / RATE))
    length = min(len(near), len(far)) // AEC_FRAME_SAMPLES * AEC_FRAME_SAMPLES
    cleaned = np.zeros(length, dtype=np.float32)
    for index in range(0, length, AEC_FRAME_SAMPLES):
        frame = [float(value) for value in near[index : index + AEC_FRAME_SAMPLES]]
        reference = [float(value) for value in far[index : index + AEC_FRAME_SAMPLES]]
        cleaned[index : index + AEC_FRAME_SAMPLES] = np.asarray(
            aec.process(frame, reference), dtype=np.float32
        )
    return cleaned


def erle_db(far: np.ndarray, near: np.ndarray, delay_samples: int) -> float:
    cleaned = cancel_echo(far, near, delay_samples)
    start = delay_samples + int(WARMUP_SECONDS * RATE)
    stop = min(start + int(MEASURE_SECONDS * RATE), len(cleaned))
    if stop <= start:
        return 0.0
    window = slice(start, stop)
    return 10 * math.log10(max(_rms(near[window]), 1e-9) / max(_rms(cleaned[window]), 1e-9))


def measure_noise() -> dict[str, object]:
    """Step 1: how loud the room is when nobody and nothing makes a sound."""
    quiet = capture(NOISE_SECONDS)
    # PipeWire returns zeros until the source wakes up; drop that prefix.
    woke = quiet[int(WARMUP_CAPTURE_SECONDS * RATE) :]
    noise_floor = _rms(woke) if len(woke) else 0.0
    if noise_floor <= 0:
        noise_floor = DEFAULT_NOISE_FLOOR
    return {"noise_floor_rms": round(float(noise_floor), 6)}


def measure_echo(stimulus: Path) -> dict[str, object]:
    """Step 2: play one sentence and read what the microphone makes of it."""
    near = capture_during_playback(stimulus)
    far = np.array(read_wav(stimulus, RATE), dtype=np.float32)
    delay = estimate_delay(far, near)
    speech_start = delay + int(WARMUP_SECONDS * RATE)
    speech_end = min(speech_start + int(MEASURE_SECONDS * RATE), len(near))
    speech_level = _rms(near[speech_start:speech_end]) if speech_end > speech_start else 0.0
    return {
        "delay_ms": int(delay * 1000 / RATE),
        "speech_level_rms": round(float(speech_level), 6),
        "echo_erle_db": round(float(erle_db(far, near, delay)), 2),
    }


def measure_buffer(open_speaker=None) -> dict[str, object]:
    """Step 3: how much audio the playback path buffers."""
    buffer_ms = measure_playback_buffer(open_speaker or _default_speaker)
    return {"playback_buffer_ms": buffer_ms}


def write_values(values: Mapping[str, object], data_dir: Path) -> Path:
    """Write the whole file: the caller passes the merged result, this only formats it.

    Written beside the target and renamed, so an interrupted run cannot leave
    half a file that `config` silently ignores and this tool cannot repair.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    path = calibration_path(data_dir)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(_to_toml(values), encoding="utf-8")
    os.replace(temporary, path)
    return path


def _to_toml(values: Mapping[str, object]) -> str:
    merged: dict[str, object] = dict(values)
    merged["calibrated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    merged.setdefault("sample_rate", RATE)
    ordered = list(CALIBRATION_KEYS) + [key for key in merged if key not in CALIBRATION_KEYS]
    lines = ["schema_version = 1", ""]
    for key in ordered:
        value = merged.get(key)
        # Only scalars can be written; a hand-added table stays out of the file
        # rather than turning into Python repr and an unparseable document.
        if value is None or not isinstance(value, (bool, int, float, str)):
            continue
        lines.append(_toml_line(key, value))
    return "\n".join(lines) + "\n"


def _toml_line(key: str, value: object) -> str:
    if isinstance(value, bool):
        return f"{key} = {'true' if value else 'false'}"
    if isinstance(value, str):
        return f'{key} = "{_escape(value)}"'
    if isinstance(value, float):
        return f"{key} = {value:.6f}"
    return f"{key} = {value}"


def _escape(text: str) -> str:
    """TOML basic strings escape the quote and the backslash; nothing else is written."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _number(values: Mapping[str, object], key: str) -> float | None:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _rms(samples: "np.ndarray") -> float:
    if not len(samples):
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples))))


def build_stimulus(tts, out_dir: Path, *, language: str | None = None) -> Path:
    path = out_dir / "calibration-stimulus.wav"
    # The measured level and the ERLE belong to the voice the session speaks
    # with (ADR-0020); measuring the English default while playback uses the
    # Chinese voice would tune the barge-in door to the wrong signal.
    spoken = tts.synthesize(STIMULUS_SENTENCE, language=language)
    write_wav(path, spoken.samples, spoken.sample_rate)
    return path

