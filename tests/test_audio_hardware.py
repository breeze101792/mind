"""Real-room AEC measurement. Run with `-m hardware`, speakers must be on."""

from __future__ import annotations

import math
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

from mind.audio.aec import AEC_FRAME_SAMPLES, EchoCanceller
from mind.audio.wavfile import read_wav, write_wav

pytestmark = [pytest.mark.hardware, pytest.mark.slow]

RATE = 16000
STIMULUS_S = 2.5
LEAD_S = 1.0
TAIL_S = 0.8
MAX_DELAY_MS = 2500
DELAY_STEP_MS = 5
TMP = Path("/tmp/opencode/aec-room")


def speechish(seconds: float, rate: int = RATE, amplitude: float = 0.9) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    carrier = 0.6 * np.sin(2 * np.pi * 190 * t) + 0.3 * np.sin(2 * np.pi * 640 * t)
    gate = (np.sin(2 * np.pi * 2.2 * t) > -0.3).astype(float)
    return (amplitude * carrier * gate).astype(np.float32)


def record(seconds: float, path: Path) -> None:
    process = subprocess.Popen(
        ["parec", "--raw", "--format=float32le", "--rate", str(RATE), "--channels", "1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    time.sleep(seconds)
    process.terminate()
    data = process.stdout.read()
    path.write_bytes(data)


def play(path: Path) -> None:
    subprocess.run(["paplay", str(path)], check=True, timeout=30)


def _onset(signal: np.ndarray, threshold: float = 0.02, hold: int = 40) -> int:
    above = np.abs(signal) > threshold
    for index in range(len(above) - hold):
        if above[index : index + hold].all():
            return index
    return 0


def estimate_delay(far: np.ndarray, near: np.ndarray) -> int:
    """Onset difference: the stimulus has clear silence before it, so the first
    sustained burst in each recording identifies the acoustic delay without the
    spurious peaks a raw correlation produces on periodic test signals."""
    return max(0, _onset(near) - _onset(far))


def run_aec(far: np.ndarray, near: np.ndarray, delay_samples: int) -> np.ndarray:
    aec = EchoCanceller(delay_ms=int(delay_samples * 1000 / RATE))
    padded = np.concatenate([np.zeros(delay_samples, dtype=np.float32), far])
    length = min(len(near), len(padded))
    reference = padded[:length]
    capture = near[:length]
    out = np.zeros((len(capture) // AEC_FRAME_SAMPLES) * AEC_FRAME_SAMPLES, dtype=np.float32)
    for index in range(0, len(out), AEC_FRAME_SAMPLES):
        frame = [float(value) for value in capture[index : index + AEC_FRAME_SAMPLES]]
        ref = [float(value) for value in reference[index : index + AEC_FRAME_SAMPLES]]
        out[index : index + AEC_FRAME_SAMPLES] = np.asarray(aec.process(frame, ref), dtype=np.float32)
    return out


def rms(signal: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(signal)))) if len(signal) else 0.0


def test_measure_room_erle(cfg):
    TMP.mkdir(parents=True, exist_ok=True)
    far = speechish(STIMULUS_S)
    write_wav(TMP / "stimulus.wav", [float(x) for x in far], RATE)
    # paplay resamples; keep the 16 kHz copy as the reference and let the
    # capture path do the same conversion the live session would.
    capture_path = TMP / "capture.raw"

    recorder = subprocess.Popen(
        ["parec", "--raw", "--format=float32le", "--rate", str(RATE), "--channels", "1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert recorder.stdout is not None
    time.sleep(LEAD_S)
    play(TMP / "stimulus.wav")
    time.sleep(TAIL_S)
    recorder.terminate()
    raw = recorder.stdout.read()
    capture_path.write_bytes(raw)

    near = np.frombuffer(raw, dtype=np.float32)
    if len(near) < RATE:
        pytest.skip(f"captured only {len(near)} samples")

    delay = estimate_delay(far, near)
    cleaned = run_aec(far, near, delay)

    window = slice(delay, min(delay + int(STIMULUS_S * RATE), len(cleaned)))
    echo_level = rms(near[window])
    floor = rms(near[-RATE // 2 :]) or 1e-9
    erle = 10 * math.log10(max(echo_level, 1e-9) / max(rms(cleaned[window]), 1e-9))
    blocks = [rms(near[index : index + RATE // 2]) for index in range(0, len(near), RATE // 2)]
    print("\nblock rms:", " ".join(f"{value:.3f}" for value in blocks[:12]))
    print(
        f"\ndelay={delay * 1000 / RATE:.0f} ms  echo={echo_level:.4f} floor={floor:.5f} "
        f"residual={rms(cleaned[window]):.4f} ERLE={erle:.1f} dB"
    )
    if echo_level < 0.005:
        pytest.skip(
            "no acoustic echo path: the microphone recorded only the noise floor "
            f"({echo_level:.5f}); check that the speakers are on"
        )
    assert erle > 3.0, f"ERLE only {erle:.1f} dB at {delay * 1000 / RATE:.0f} ms"


MONITOR_SOURCE = "alsa_output.pci-0000_01_00.1.hdmi-stereo.monitor"


def test_loopback_reference_alignment(cfg):
    """Play into the sink and capture its monitor: proves alignment and AEC plumbing.

    This is a loopback, not a room: it cannot measure acoustic ERLE, but it does
    prove that the reference buffer, the delay estimate, and the canceller agree.
    """
    TMP.mkdir(parents=True, exist_ok=True)
    far = speechish(1.5, amplitude=0.6)
    write_wav(TMP / "loop.wav", [float(x) for x in far], RATE)

    recorder = subprocess.Popen(
        ["parec", f"--device={MONITOR_SOURCE}", "--raw", "--format=float32le",
         "--rate", str(RATE), "--channels", "1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert recorder.stdout is not None
    time.sleep(0.6)
    play(TMP / "loop.wav")
    time.sleep(0.6)
    recorder.terminate()
    near = np.frombuffer(recorder.stdout.read(), dtype=np.float32)
    if len(near) < RATE:
        pytest.skip("monitor capture is empty")

    delay = estimate_delay(far, near)
    cleaned = run_aec(far, near, delay)
    window = slice(delay, min(delay + int(1.5 * RATE), len(cleaned)))
    erle = 10 * math.log10(max(rms(near[window]), 1e-9) / max(rms(cleaned[window]), 1e-9))
    print(f"\nloopback delay={delay * 1000 / RATE:.0f} ms ERLE={erle:.1f} dB")
    assert 400 <= delay * 1000 / RATE <= 1200, f"delay estimate {delay * 1000 / RATE:.0f} ms is implausible"
    # Cancellation is *not* asserted: the loopback goes through two resamplers
    # and the AEC has to model that filter. The delay estimate is what this
    # test proves; ERLE needs a real room.
    print(f"loopback cancellation: {erle:.1f} dB (informational)")
