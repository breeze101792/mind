"""Measure the room and derive audio settings from it.

Everything here is device-dependent: the delay between playback and capture,
how much echo the microphone actually hears, and the noise floor. The result is
written to `.mind/calibration.toml` and merged over `[audio]` at load time, so
`mind.toml` keeps the user's comments and intent.
"""

from __future__ import annotations

import math
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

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
ERLE_TRANSCRIPT_DB = 6.0

CALIBRATION_NAME = "calibration.toml"

PLAYBACK_RATE = 24000
PLAYBACK_TONE_HZ = 440.0
PLAYBACK_TONE_AMPLITUDE = 0.05
PLAYBACK_PROBE_SECONDS = 5.0
PLAYBACK_SETTLE_S = 0.2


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


@dataclass
class Calibration:
    calibrated_at: str
    noise_floor_rms: float
    speech_level_rms: float
    echo_erle_db: float
    echo_path: bool
    delay_ms: int
    vad_threshold: float
    barge_in: str
    sample_rate: int = RATE
    playback_buffer_ms: int = 0

    def to_toml(self) -> str:
        lines = ["schema_version = 1", ""]
        for key, value in asdict(self).items():
            if isinstance(value, bool):
                lines.append(f"{key} = {'true' if value else 'false'}")
            elif isinstance(value, str):
                lines.append(f'{key} = "{value}"')
            elif isinstance(value, float):
                lines.append(f"{key} = {value:.6f}")
            else:
                lines.append(f"{key} = {value}")
        return "\n".join(lines) + "\n"


def calibration_path(data_dir: Path) -> Path:
    return data_dir / CALIBRATION_NAME


def load_overrides(path: Path) -> dict[str, object]:
    import tomllib

    if not path.exists():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {key: value for key, value in data.items() if key not in ("schema_version", "calibrated_at")}


def decide_barge_in(erle_db: float, *, echo_path: bool = True) -> str:
    """Headphones make the decision trivial: no echo to cancel, so listen freely."""
    if not echo_path:
        return "aec"
    if erle_db >= ERLE_AEC_DB:
        return "aec"
    if erle_db >= ERLE_TRANSCRIPT_DB:
        return "transcript"
    return "half-duplex"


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


def erle_db(far: np.ndarray, near: np.ndarray, delay_samples: int) -> float:
    aec = EchoCanceller(delay_ms=int(delay_samples * 1000 / RATE))
    length = min(len(near), len(far)) // AEC_FRAME_SAMPLES * AEC_FRAME_SAMPLES
    cleaned = np.zeros(length, dtype=np.float32)
    for index in range(0, length, AEC_FRAME_SAMPLES):
        frame = [float(value) for value in near[index : index + AEC_FRAME_SAMPLES]]
        reference = [float(value) for value in far[index : index + AEC_FRAME_SAMPLES]]
        cleaned[index : index + AEC_FRAME_SAMPLES] = np.asarray(
            aec.process(frame, reference), dtype=np.float32
        )
    start = delay_samples + int(WARMUP_SECONDS * RATE)
    stop = min(start + int(MEASURE_SECONDS * RATE), length)
    if stop <= start:
        return 0.0
    window = slice(start, stop)
    return 10 * math.log10(max(_rms(near[window]), 1e-9) / max(_rms(cleaned[window]), 1e-9))


def run_measurements(*, stimulus: Path, out_dir: Path, open_speaker=None) -> Calibration:
    """Plays audio twice: once for noise, once for the echo measurement."""
    out_dir.mkdir(parents=True, exist_ok=True)

    quiet = capture(NOISE_SECONDS)
    # PipeWire returns zeros until the source wakes up; drop that prefix.
    woke = quiet[int(WARMUP_CAPTURE_SECONDS * RATE) :]
    noise_floor = _rms(woke) if len(woke) else 0.0
    if noise_floor <= 0:
        noise_floor = DEFAULT_NOISE_FLOOR

    near = capture_during_playback(stimulus)
    far = np.array(read_wav(stimulus, RATE), dtype=np.float32)
    delay = estimate_delay(far, near)

    speech_start = delay + int(WARMUP_SECONDS * RATE)
    speech_end = min(speech_start + int(MEASURE_SECONDS * RATE), len(near))
    speech_level = _rms(near[speech_start:speech_end]) if speech_end > speech_start else 0.0

    measured = erle_db(far, near, delay)
    echo_path = speech_level > noise_floor * ECHO_PATH_FACTOR
    buffer_ms = measure_playback_buffer(open_speaker or _default_speaker)
    return Calibration(
        calibrated_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        noise_floor_rms=round(float(noise_floor), 6),
        speech_level_rms=round(float(speech_level), 6),
        echo_erle_db=round(float(measured), 2),
        echo_path=echo_path,
        delay_ms=int(delay * 1000 / RATE),
        playback_buffer_ms=buffer_ms,
        vad_threshold=decide_vad_threshold(float(noise_floor), float(speech_level)),
        barge_in=decide_barge_in(float(measured), echo_path=echo_path),
    )


def write(calibration: Calibration, data_dir: Path) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = calibration_path(data_dir)
    path.write_text(calibration.to_toml(), encoding="utf-8")
    return path


def _rms(samples: "np.ndarray") -> float:
    if not len(samples):
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples))))


def build_stimulus(tts, out_dir: Path) -> Path:
    path = out_dir / "calibration-stimulus.wav"
    spoken = tts.synthesize("I need you to check the build logs and summarize the failure.")
    write_wav(path, spoken.samples, spoken.sample_rate)
    return path
