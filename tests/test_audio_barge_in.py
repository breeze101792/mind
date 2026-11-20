"""The capture side of barge-in: judging on the residual, and degrading safely.

`_session` is the only place that decides whether loud audio during playback is
the assistant hearing itself or the user talking over it. The microphone, the
socket, the engines and the player are faked; the decision order is the real one.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from mind.audio import app
from mind.audio.aec import ReferenceBuffer
from mind.audio.asr import Transcript

CAPTURE_RATE = 16000
FRAME_SAMPLES = 512  # 32 ms at 16 kHz, the audio frontend's frame
LOUD = 0.3
BARGE_IN_FRAMES = app.BARGE_IN_SPEECH_MS // 32 + 1
WAIT_S = 3.0
POLL_S = 0.002
TURN = "turn-echo"
ANSWER = "A long answer that is still being played."
# One answer, still open: `turn.end` is withheld so the capture loop's decision is
# observable synchronously as `turn.cancel` instead of only through the 50 ms loop.
PLAYING_EVENTS = [
    {"type": "turn.start", "turn_id": TURN},
    {"type": "assistant.delta", "turn_id": TURN, "text": ANSWER},
    {"type": "assistant.end", "turn_id": TURN, "display_text": ANSWER},
]


class _StubSupervisor:
    managed = 0

    def start_all(self) -> None:
        pass

    def stop_all(self) -> None:
        pass


class _SessionSocket:
    """One fake daemon connection: replays events and records what we send."""

    def __init__(self, events: list[dict] | bytes = ()) -> None:
        self.incoming = (
            events if isinstance(events, bytes) else b"".join(json.dumps(event).encode() + b"\n" for event in events)
        )
        self.sent: list[dict] = []
        self.closed = False

    def connect(self, path) -> None:
        pass

    def recv(self, size: int) -> bytes:
        data, self.incoming = self.incoming[:size], self.incoming[size:]
        return data

    def sendall(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            if line.strip():
                self.sent.append(json.loads(line))

    def close(self) -> None:
        self.closed = True


class _SilentASR:
    """Nothing is recognised: these tests are about the decision, not the words."""

    def start(self) -> None:
        pass

    def accept(self, samples) -> None:
        pass

    def partial(self) -> str:
        return ""

    def is_endpoint(self) -> bool:
        return False

    def finish(self) -> Transcript:
        return Transcript("", False)

    def reset(self) -> None:
        pass


class _StubCanceller:
    """Stands in for AEC: `residual_gain` is the share of the near end that survives.

    Zero is perfect cancellation (only our own echo came back); one is double
    talk (the user's voice is untouched by the canceller).
    """

    def __init__(self, residual_gain: float = 0.0) -> None:
        self.residual_gain = residual_gain

    def process_chunk(self, chunk, reference):
        return [sample * self.residual_gain for sample in chunk]


class _SessionPlayer:
    def __init__(self, rate: int, device: str = "", *, state) -> None:
        self.rate = rate
        self.state = state
        self.writes: list[int] = []
        self.aborted = 0

    def write(self, samples, *, cancel=None) -> int:
        self.writes.append(len(samples))
        self.state.playing.set()
        return len(samples)

    def abort(self) -> None:
        self.aborted += 1
        self.state.aborts += 1
        self.state.abort_at = time.monotonic()

    def close(self) -> None:
        pass


class _SessionTTS:
    def __init__(self, seconds: float = 3.0, *, rate: int = CAPTURE_RATE) -> None:
        self.seconds = seconds
        self.rate = rate

    def synthesize(self, text: str, *, speaker: int = 0, speed: float = 1.0):
        samples = [0.1] * int(self.seconds * self.rate)
        return SimpleNamespace(samples=samples, sample_rate=self.rate, duration_s=len(samples) / self.rate)


class Rig:
    def __init__(self) -> None:
        self.playing = threading.Event()
        self.aborts = 0
        self.abort_at: float | None = None
        self.ledger: _RecordingLedger | None = None
        self.phases: list[tuple[str, int, tuple[tuple[str, str], ...]]] = []


class _RecordingLedger(app.PlaybackLedger):
    """The real ledger, recording what the interrupt path asked it to report."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[tuple[str, str]] = []

    def request(self, turn_id: str, reason: str) -> None:
        self.requests.append((turn_id, reason))
        super().request(turn_id, reason)


def _run_session(monkeypatch, cfg, *, frames, canceller=None, reference_factory=None, events=()):
    """Run one `_session` against fakes; returns the rig once it exits."""
    rig = Rig()
    connection = _SessionSocket(events)

    def make_ledger() -> _RecordingLedger:
        rig.ledger = _RecordingLedger()
        return rig.ledger

    monkeypatch.setattr(app, "PlaybackLedger", make_ledger)
    monkeypatch.setattr(app, "_supervise", lambda loaded: _StubSupervisor())
    monkeypatch.setattr(
        app,
        "socket",
        SimpleNamespace(AF_UNIX=None, SOCK_STREAM=None, socket=lambda *args: connection),
    )
    monkeypatch.setattr(app, "_asr", lambda loaded: _SilentASR())
    monkeypatch.setattr(app, "_tts", lambda loaded: _SessionTTS())
    monkeypatch.setattr(app, "wav_frames", lambda *args, **kwargs: frames())
    monkeypatch.setattr(app, "Speaker", lambda rate, device="": _SessionPlayer(rate, device, state=rig))
    if canceller is not None:
        monkeypatch.setattr(app, "_open_aec", lambda loaded: canceller)
    if reference_factory is not None:
        monkeypatch.setattr(app, "ReferenceBuffer", reference_factory)

    tuning = replace(
        cfg,
        barge_in="aec",
        llm=replace(cfg.llm, request_timeout_ms=200),
        audio=replace(cfg.audio, playback_margin_ms=0, end_silence_ms=1200),
    )
    finished = threading.Event()

    def run() -> None:
        try:
            app._session(tuning, wav=Path("session.wav"))
        finally:
            finished.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return rig, connection, thread, finished


def _loud_frames(count: int) -> list[list[float]]:
    return [[LOUD] * FRAME_SAMPLES for _ in range(count)]


def _wait_until(predicate, timeout: float = WAIT_S) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(POLL_S)
    return predicate()


# T-AUD-14
def test_loud_playback_is_judged_on_the_residual_not_the_near_signal(cfg, monkeypatch):
    canceller = _StubCanceller(residual_gain=0.0)

    def cancels() -> int:
        return sum(1 for message in connection.sent if message.get("type") == "turn.cancel")

    def snapshot(name: str) -> None:
        requests = tuple(rig.ledger.requests) if rig.ledger is not None else ()
        rig.phases.append((name, cancels(), requests))

    def frames():
        rig.playing.wait(timeout=WAIT_S)
        # Our own echo comes back loud; AEC removes all of it.
        yield from _loud_frames(BARGE_IN_FRAMES * 2)
        snapshot("echo")
        # A quieter residual that is still under the double-talk ratio.
        canceller.residual_gain = 0.3
        yield from _loud_frames(BARGE_IN_FRAMES * 2)
        snapshot("under-the-ratio")
        # Double talk: the user's voice survives cancellation untouched.
        canceller.residual_gain = 1.0
        yield from _loud_frames(BARGE_IN_FRAMES)
        _wait_until(
            lambda: rig.ledger is not None and (TURN, "barge_in") in rig.ledger.requests, timeout=1.0
        )
        snapshot("double-talk")
        # One more frame, so the capture thread sends the report before it stops.
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, canceller=canceller, events=PLAYING_EVENTS
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.playing.is_set(), "the answer must have been played"
    assert [name for name, _, _ in rig.phases] == ["echo", "under-the-ratio", "double-talk"]
    echo, under, double_talk = rig.phases
    assert echo[1] == 0, "pure echo must not interrupt the turn"
    assert echo[2] == (), "pure echo must not request a cut report"
    assert under[1] == 0, "a residual under the double-talk ratio is still our own echo"
    assert under[2] == ()
    assert double_talk[1] >= 1, "double talk is the one case that interrupts"
    assert (TURN, "barge_in") in double_talk[2]
    assert _wait_until(lambda: rig.aborts >= 1)

    reports = [message for message in connection.sent if message.get("type") == "speech.report"]
    assert [(message["turn_id"], message["reason"]) for message in reports] == [(TURN, "barge_in")]


# T-AUD-25
def test_an_unusable_reference_rate_degrades_the_session_to_half_duplex(cfg, monkeypatch, capsys, caplog):
    def broken_reference(rate: int) -> ReferenceBuffer:
        class _Unusable(ReferenceBuffer):
            def push(self, samples, src_rate: int) -> bool:
                return super().push(samples, 0)

        return _Unusable(rate)

    def frames():
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(BARGE_IN_FRAMES * 4)

    # An AEC that would accept the user (residual untouched): with the reference
    # unusable the session must stop judging, not keep judging without it.
    rig, connection, thread, finished = _run_session(
        monkeypatch,
        cfg,
        frames=frames,
        canceller=_StubCanceller(residual_gain=1.0),
        reference_factory=broken_reference,
        events=PLAYING_EVENTS,
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    err = capsys.readouterr().err
    assert "ERR-AUD-007" in err
    assert "half-duplex" in err
    assert "unusable source rate" in caplog.text, "the push must have been attempted and refused"
    assert rig.aborts == 0, "a session without a usable reference must not judge barge-in at all"
    assert [message for message in connection.sent if message.get("type") in ("speech.report", "turn.cancel")] == []


def test_an_unusable_source_rate_is_refused(caplog):
    buffer = ReferenceBuffer(CAPTURE_RATE)
    assert buffer.push([0.5] * 100, 0) is False
    assert len(buffer) == 0
    assert "unusable source rate" in caplog.text
    assert buffer.push([0.5] * 100, CAPTURE_RATE) is True
