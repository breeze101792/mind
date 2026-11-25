from __future__ import annotations

import math
import threading

from mind.audio.aec import (
    AEC_FRAME_SAMPLES,
    DoorGate,
    EchoCanceller,
    EchoGate,
    ReferenceBuffer,
    apply_to_chunk,
)

ECHO_SCALE = 0.5
DECLARED_DELAY_MS = 20
ERLE_FLOOR_DB = 2.0
RATE = 16000


def bursts(seconds: float, amplitude: float = 0.3, rate: int = 16000) -> list[float]:
    out = []
    samples = int(seconds * rate)
    for index in range(samples):
        t = index / rate
        if math.sin(2 * math.pi * 1.5 * t) <= -0.2:
            out.append(0.0)
            continue
        out.append(amplitude * (0.6 * math.sin(2 * math.pi * 210 * t) + 0.3 * math.sin(2 * math.pi * 730 * t)))
    return out


def rms(samples: list[float]) -> float:
    if not samples:
        return 0.0
    return (sum(value * value for value in samples) / len(samples)) ** 0.5


def test_aec_reduces_echo_when_the_delay_is_declared():
    """Smoke check, not proof.

    The binding reaches about 3.4 dB on this synthetic echo. Real-room ERLE
    depends on speaker, microphone, and the declared delay, and can only be
    measured on hardware; REQ-VOICE-008 stays unverified until then.
    """
    total = AEC_FRAME_SAMPLES * 300
    far = bursts(3.0)[:total]
    shift = int(16000 * DECLARED_DELAY_MS / 1000)
    near = [0.0] * shift + [ECHO_SCALE * value for value in far[: total - shift]]

    aec = EchoCanceller(delay_ms=DECLARED_DELAY_MS)
    cleaned: list[float] = []
    for index in range(0, total, AEC_FRAME_SAMPLES):
        cleaned.extend(aec.process(near[index : index + AEC_FRAME_SAMPLES], far[index : index + AEC_FRAME_SAMPLES]))

    tail = slice(total // 2, total)
    erle = 10 * math.log10(max(rms(near[tail]), 1e-9) / max(rms(cleaned[tail]), 1e-9))
    assert erle > ERLE_FLOOR_DB, f"ERLE only {erle:.1f} dB"


def test_caller_bypasses_aec_when_the_far_end_is_silent():
    reference = ReferenceBuffer(RATE)
    far_active = threading.Event()  # not playing
    aec = EchoCanceller()
    chunk = bursts(0.32, amplitude=0.1)
    cleaned = apply_to_chunk(aec, chunk, reference, far_active)
    assert cleaned == chunk


def test_gate_rejects_echo_and_accepts_double_talk():
    gate = EchoGate()
    assert gate.is_user_speech(near_rms=0.05, residual_rms=0.005, far_active=True) is False
    assert gate.is_user_speech(near_rms=0.30, residual_rms=0.25, far_active=True) is True
    assert gate.is_user_speech(near_rms=0.03, residual_rms=0.03, far_active=False) is True
    assert gate.is_user_speech(near_rms=0.001, residual_rms=0.001, far_active=False) is False


def test_door_gate_judges_the_raw_capture_against_one_threshold():
    gate = DoorGate(threshold=0.08)
    # Our own echo sits under the door; only louder audio is the user.
    assert gate.is_user_speech(near_rms=0.07, residual_rms=0.07, far_active=True) is False
    assert gate.is_user_speech(near_rms=0.09, residual_rms=0.01, far_active=True) is True
    # The residual is ignored on purpose: it is not what the threshold was measured on.
    assert gate.is_user_speech(near_rms=0.09, residual_rms=0.0, far_active=True) is True
    assert gate.threshold == 0.08


def test_reference_buffer_pads_with_silence_when_empty():
    buffer = ReferenceBuffer(RATE)
    buffer.push([0.1, 0.2, 0.3], RATE)
    assert buffer.read(2) == [0.1, 0.2]
    padded = buffer.read(3)
    assert padded[0] == 0.3 and padded[1:] == [0.0, 0.0]


def test_cancel_echo_reads_the_reference_only_while_playing():
    reference = ReferenceBuffer(RATE)
    reference.push([0.0] * (AEC_FRAME_SAMPLES * 4), RATE)
    far_active = threading.Event()
    far_active.set()
    aec = EchoCanceller()
    chunk = bursts(0.32, amplitude=0.1)
    cleaned = apply_to_chunk(aec, chunk, reference, far_active)
    assert len(cleaned) == len(chunk)
