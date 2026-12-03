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
import threading
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..core.config import BARGE_IN_MODES, PLAYER_MINIAUDIO
from .aec import AEC_FRAME_SAMPLES, EchoCanceller
from .capture import CAPTURE_PERIOD_MS, open_capture
from .player import Speaker, open_speaker, select_backend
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

ERLE_AEC_DB = 30.0
ECHO_PATH_FACTOR = 3.0   # echo above this multiple of the noise floor means speakers

CALIBRATION_NAME = "calibration.toml"

PLAYBACK_RATE = 24000
PLAYBACK_TONE_HZ = 440.0
PLAYBACK_TONE_AMPLITUDE = 0.05
PLAYBACK_PROBE_SECONDS = 5.0
PLAYBACK_SETTLE_S = 0.2
PLAYBACK_CLOSE_MARGIN_S = 2.0

# One VAD frame: the capture port's item size at `RATE`.
CAPTURE_FRAME_SAMPLES = RATE * CAPTURE_PERIOD_MS // 1000

# ADR-0023: delay = the port's lag plus the acoustic path, so 0.3 s would put a
# laptop's own echo outside the search window. Both platforms use 20 ms.
DELAY_SEARCH_MIN_MS = 20
DELAY_SEARCH_MAX_S = 2.0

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

# How far the user's voice must rise above what AEC leaves of our own playback
# for the door gate to count it. The calibration pair is frame-aligned, while
# the live path relies on the reference buffer and measures about 4 dB worse;
# 2.0 (+6 dB) absorbs that difference and the sentence-to-sentence spread.
DOOR_RESIDUAL_MARGIN = 2.0


@dataclass(frozen=True)
class Ports:
    """Where a step sends and reads audio: the same port the session runs on.

    `capture(seconds)` is what the microphone heard for that long;
    `play_and_capture(stimulus)` plays a wav and records the room's answer;
    `open_speaker()` opens the probe player. A test hands in fakes instead.
    """

    capture: Callable[[float], np.ndarray]
    play_and_capture: Callable[[Path], np.ndarray]
    open_speaker: Callable[[], Speaker]


CALIBRATION_KEYS = (
    "calibrated_at",
    "noise_floor_rms",
    "speech_level_rms",
    "echo_residual_rms",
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


def open_ports(cfg=None) -> Ports:
    """The ports this host would run on; Linux keeps `parec`/`paplay` (ADR-0023)."""
    backend = select_backend(_audio_setting(cfg, "player", "auto"))
    if backend == PLAYER_MINIAUDIO:
        return Ports(
            capture=lambda seconds: _port_capture(cfg, seconds),
            play_and_capture=lambda stimulus: _port_play_and_capture(cfg, stimulus),
            open_speaker=lambda: _open_default_speaker(cfg),
        )
    return Ports(
        capture=_parec_capture,
        play_and_capture=_paplay_capture,
        open_speaker=lambda: _open_default_speaker(cfg),
    )


def _audio_setting(cfg, name: str, default):
    audio = getattr(cfg, "audio", None)
    return getattr(audio, name, default)


def _open_default_speaker(cfg=None) -> Speaker:
    return open_speaker(
        PLAYBACK_RATE,
        device=_audio_setting(cfg, "output_device", ""),
        player=_audio_setting(cfg, "player", "auto"),
        margin_ms=_audio_setting(cfg, "playback_margin_ms", 0),
    )


def _port_capture(cfg, seconds: float) -> np.ndarray:
    port = open_capture(
        rate=RATE,
        frame_samples=CAPTURE_FRAME_SAMPLES,
        device=_audio_setting(cfg, "input_device", ""),
        backend=_audio_setting(cfg, "player", "auto"),
    )
    try:
        return _collect(port.frames(), seconds)
    finally:
        port.close()


def _port_play_and_capture(cfg, stimulus: Path) -> np.ndarray:
    """Play through the port while the port records: one path, one clock."""
    samples = read_wav(stimulus, PLAYBACK_RATE)
    port = open_capture(
        rate=RATE,
        frame_samples=CAPTURE_FRAME_SAMPLES,
        device=_audio_setting(cfg, "input_device", ""),
        backend=_audio_setting(cfg, "player", "auto"),
    )
    player = _open_default_speaker(cfg)
    frames = port.frames()
    try:
        head = _collect(frames, LEAD_SECONDS)
        writer = threading.Thread(target=_play, args=(player, samples), name="cal-play", daemon=True)
        writer.start()
        # The capture stream is consumed for the whole playback: left in its
        # queue the later periods would be dropped as a slow consumer.
        tail = _collect(frames, len(samples) / PLAYBACK_RATE + TAIL_SECONDS)
        writer.join(timeout=len(samples) / PLAYBACK_RATE + PLAYBACK_CLOSE_MARGIN_S)
    finally:
        player.close(drain=True)
        port.close()
    return np.concatenate([head, tail])


def _play(player: Speaker, samples: list[float]) -> None:
    try:
        player.write(samples)
    except OSError as exc:
        logging.getLogger(__name__).warning("calibration stimulus stopped: %s", exc)


def _collect(frames: Iterator[list[float]], seconds: float) -> np.ndarray:
    samples: list[float] = []
    deadline = time.monotonic() + seconds
    for frame in frames:
        samples.extend(frame)
        if time.monotonic() >= deadline:
            break
    return np.asarray(samples, dtype=np.float32)


def measure_playback_buffer(open_player, *, seconds: float = PLAYBACK_PROBE_SECONDS) -> int:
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
    speaker = open_player()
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
    if "barge_in_door" not in values or "echo_residual_rms" in fresh:
        door = barge_in_door(values)
        if door is not None:
            out["barge_in_door"] = door
    return out


def barge_in_door(values: Mapping[str, object]) -> float | None:
    """The AEC residual the user must beat to be heard over our own playback.

    It is what our voice leaves after cancellation, times the margin that covers
    the live path's worse alignment. The gate judges the same signal, so the two
    numbers describe one measurement rather than two instruments.
    """
    residual = _number(values, "echo_residual_rms")
    if residual is None or residual <= 0:
        return None
    return round(residual * DOOR_RESIDUAL_MARGIN, 6)


def _parec_capture(seconds: float) -> np.ndarray:
    process = subprocess.Popen(
        ["parec", "--raw", "--format=float32le", "--rate", str(RATE), "--channels", "1", LATENCY_ARG],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    time.sleep(seconds)
    process.terminate()
    return np.frombuffer(process.stdout.read(), dtype=np.float32)


def _paplay_capture(stimulus: Path) -> np.ndarray:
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
    low = int(DELAY_SEARCH_MIN_MS * RATE / 1000)
    high = min(int(DELAY_SEARCH_MAX_S * RATE), size - 1)
    window = correlation[low:high]
    if not len(window):
        return 0
    return low + int(np.argmax(window))


def cancel_echo(far: np.ndarray, near: np.ndarray, delay_samples: int) -> np.ndarray:
    """Run AEC3 over the whole pair; the result is aligned with `near` sample for sample.

    The peak found by `estimate_delay` is the measurement lead plus the real
    delay. Rather than hand that offset to AEC3 as a hint — a 1.2 s hint on a
    laptop whose true delay is 0.2 s made the same recording cancel 18 dB one
    run and 0.7 dB the next — the capture is shifted so the two timelines line
    up by construction, and AEC3 only has to absorb the residual. The session
    still passes the measured delay as its initial hint, which is the same
    number minus the lead; what changed here is that the *measurement* is
    frame-aligned, so its ERLE is reproducible.
    """
    aligned = near[delay_samples:]
    aec = EchoCanceller(delay_ms=0)
    length = min(len(aligned), len(far)) // AEC_FRAME_SAMPLES * AEC_FRAME_SAMPLES
    cleaned = np.zeros(length, dtype=np.float32)
    for index in range(0, length, AEC_FRAME_SAMPLES):
        frame = [float(value) for value in aligned[index : index + AEC_FRAME_SAMPLES]]
        reference = [float(value) for value in far[index : index + AEC_FRAME_SAMPLES]]
        cleaned[index : index + AEC_FRAME_SAMPLES] = np.asarray(
            aec.process(frame, reference), dtype=np.float32
        )
    return cleaned


def erle_db(far: np.ndarray, near: np.ndarray, delay_samples: int) -> float:
    """Echo return loss over the steady part of the sentence, in dB.

    `cancel_echo` returns a signal aligned with `near[delay_samples:]`, so the
    window is measured against that slice, not against the raw capture.
    """
    cleaned = cancel_echo(far, near, delay_samples)
    aligned = near[delay_samples:]
    window = _speech_window(len(cleaned))
    return _erle(aligned[window], cleaned[window])


def _speech_window(length: int) -> slice:
    """The steady part of the sentence: past the warm-up, inside the capture."""
    start = int(WARMUP_SECONDS * RATE)
    stop = min(start + int(MEASURE_SECONDS * RATE), length)
    return slice(start, max(start, stop))


def _erle(aligned: "np.ndarray", cleaned: "np.ndarray") -> float:
    """Echo return loss in dB: amplitude ratio, so 20*log10, not 10*log10."""
    if not len(cleaned):
        return 0.0
    return 20 * math.log10(max(_rms(aligned), 1e-9) / max(_rms(cleaned), 1e-9))


def measure_noise(ports: Ports | None = None) -> dict[str, object]:
    """Step 1: how loud the room is when nobody and nothing makes a sound."""
    active = ports or open_ports()
    quiet = active.capture(NOISE_SECONDS)
    # PipeWire returns zeros until the source wakes up; drop that prefix.
    woke = quiet[int(WARMUP_CAPTURE_SECONDS * RATE) :]
    noise_floor = _rms(woke) if len(woke) else 0.0
    if noise_floor <= 0:
        noise_floor = DEFAULT_NOISE_FLOOR
    return {"noise_floor_rms": round(float(noise_floor), 6)}


def measure_echo(stimulus: Path, ports: Ports | None = None) -> dict[str, object]:
    """Step 2: play one sentence and read what the microphone makes of it.

    The ERLE and the residual come from one `cancel_echo` result over one
    window, so the door threshold and the reported ERLE describe the same
    measurement.
    """
    active = ports or open_ports()
    near = active.play_and_capture(stimulus)
    far = np.array(read_wav(stimulus, RATE), dtype=np.float32)
    delay = estimate_delay(far, near)
    cleaned = cancel_echo(far, near, delay)
    aligned = near[delay:]
    window = _speech_window(len(cleaned))
    speech_level = _rms(aligned[window])
    residual_level = _rms(cleaned[window])
    return {
        "delay_ms": int(live_delay_samples(delay) * 1000 / RATE),
        "speech_level_rms": round(float(speech_level), 6),
        "echo_residual_rms": round(float(residual_level), 6),
        "echo_erle_db": round(float(_erle(aligned[window], cleaned[window])), 2),
    }


def live_delay_samples(measured: int) -> int:
    """The write→hear delay, without the measurement's lead.

    `play_and_capture` starts the capture `LEAD_SECONDS` before the stimulus,
    so the correlation peak sits at lead + delay. That lead belongs to the
    measurement, not to the session; storing it made `aec_delay_ms` a second
    too large on both platforms. The session's reference buffer already holds
    the queued audio, so what is left is the residual delay AEC3 may adjust.

    ERLE and the speech window keep using the raw peak: they are computed on
    this capture, which does include the lead.
    """
    return max(0, measured - int(LEAD_SECONDS * RATE))


def measure_buffer(ports: Ports | None = None) -> dict[str, object]:
    """Step 3: how much audio the playback path buffers."""
    active = ports or open_ports()
    buffer_ms = measure_playback_buffer(active.open_speaker)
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

