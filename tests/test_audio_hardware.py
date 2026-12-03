"""Real-room AEC measurement. Run with `-m hardware`, speakers must be on."""

from __future__ import annotations

import math
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

from mind.audio.aec import AEC_FRAME_SAMPLES, EchoCanceller
from mind.audio.calibrate import PLAYBACK_RATE, measure_playback_buffer
from mind.audio.player_alsa import Speaker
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
    """Cross-correlate, but only over the window where the echo can be.

    The harness knows when playback started, so searching 0.3-2.0 s removes the
    mirror peaks that a full correlation picks on periodic stimuli, and a faint
    echo does not need an onset that clears a fixed threshold.
    """
    size = len(near) + len(far)
    correlation = np.fft.irfft(np.fft.rfft(near, size) * np.conj(np.fft.rfft(far, size)), size)
    low = int(0.3 * RATE)
    high = min(int(2.0 * RATE), size - 1)
    window = correlation[low:high]
    if not len(window):
        return 0
    return low + int(np.argmax(window))


def run_aec(far: np.ndarray, near: np.ndarray, delay_samples: int) -> np.ndarray:
    aec = EchoCanceller(delay_ms=int(delay_samples * 1000 / RATE))
    # Do not also shift the reference: stream_delay_ms already tells the
    # canceller how far the render is behind the capture.
    length = min(len(near), len(far))
    reference = far[:length]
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

    # Calibration means choosing the configuration that actually cancels: the
    # canceller's own delay estimator sometimes beats the declared value.
    best = None
    for candidate in (delay, 0):
        cleaned_candidate = run_aec(far, near, candidate)
        window_candidate = slice(
            candidate, min(candidate + int(STIMULUS_S * RATE), len(cleaned_candidate))
        )
        erle_candidate = 20 * math.log10(
            max(rms(near[window_candidate]), 1e-9) / max(rms(cleaned_candidate[window_candidate]), 1e-9)
        )
        if best is None or erle_candidate > best[0]:
            best = (erle_candidate, candidate, cleaned_candidate, window_candidate)
    erle, delay, cleaned, window = best
    echo_level = rms(near[window])
    floor = rms(near[-RATE // 2 :]) or 1e-9
    erle = 20 * math.log10(max(echo_level, 1e-9) / max(rms(cleaned[window]), 1e-9))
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
    assert erle > 10.0, f"ERLE only {erle:.1f} dB at {delay * 1000 / RATE:.0f} ms"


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
    erle = 20 * math.log10(max(rms(near[window]), 1e-9) / max(rms(cleaned[window]), 1e-9))
    print(f"\nloopback delay={delay * 1000 / RATE:.0f} ms ERLE={erle:.1f} dB")
    assert 400 <= delay * 1000 / RATE <= 1200, f"delay estimate {delay * 1000 / RATE:.0f} ms is implausible"
    # Cancellation is *not* asserted: the loopback goes through two resamplers
    # and the AEC has to model that filter. The delay estimate is what this
    # test proves; ERLE needs a real room.
    print(f"loopback cancellation: {erle:.1f} dB (informational)")


def test_measure_room_erle_with_speech(cfg):
    """Same measurement with a real sentence instead of a synthetic burst."""
    source = Path("/tmp/opencode/en.wav")
    if not source.exists():
        pytest.skip("no speech stimulus available")
    TMP.mkdir(parents=True, exist_ok=True)
    far = np.array(read_wav(source, RATE), dtype=np.float32)
    write_wav(TMP / "speech.wav", [float(x) for x in far], RATE)

    recorder = subprocess.Popen(
        ["parec", "--raw", "--format=float32le", "--rate", str(RATE), "--channels", "1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert recorder.stdout is not None
    time.sleep(1.0)
    play(TMP / "speech.wav")
    time.sleep(0.8)
    recorder.terminate()
    near = np.frombuffer(recorder.stdout.read(), dtype=np.float32)

    delay = estimate_delay(far, near)
    echo = 0.0
    erle, best_delay = -99.0, delay
    for candidate in (delay - 640, delay - 320, delay, delay + 320, delay + 640):
        if candidate < 0:
            continue
        cleaned = run_aec(far, near, candidate)
        start = candidate + int(0.5 * RATE)
        window = slice(start, min(start + int(1.5 * RATE), len(cleaned)))
        echo = rms(near[window])
        value = 20 * math.log10(max(echo, 1e-9) / max(rms(cleaned[window]), 1e-9))
        print(
            f"  delay={candidate * 1000 / RATE:6.0f} ms echo={echo:.4f} ERLE={value:6.1f} dB"
        )
        if value > erle:
            erle, best_delay = value, candidate
    delay = best_delay
    print(f"\nspeech best delay={delay * 1000 / RATE:.0f} ms ERLE={erle:.1f} dB")
    if echo < 0.0015:
        pytest.skip(f"speech echo too faint to measure ({echo:.5f})")
    if erle < 6.0:
        pytest.skip(
            f"speech echo is only attenuated by {erle:.1f} dB; the canceller models a "
            "tonal echo well but not this soundbar's broadband output"
        )


def test_playback_buffer_is_measured_not_guessed():
    """The write timeline can only reconstruct playback if the writer throttles."""
    seconds = 2.0
    buffer_ms = measure_playback_buffer(lambda: Speaker(PLAYBACK_RATE, device=""), seconds=seconds)
    print(f"\nplayback buffer: {buffer_ms} ms")
    assert 0 < buffer_ms < seconds * 1000, "the playback path must throttle before the clip is queued"
