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
PAUSE_FRAMES = app.BARGE_IN_SPEECH_MS // 32 + 1  # 224 ms: pauses, does not commit
COMMIT_FRAMES = app.BARGE_IN_COMMIT_MS // 32 + 1  # 512 ms: kills the turn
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

    def write(self, samples, *, cancel=None, pause=None) -> int:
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


def _run_session(
    monkeypatch,
    cfg,
    *,
    frames,
    canceller=None,
    reference_factory=None,
    events=(),
    barge_in="aec",
    door=0.0,
    asr=None,
):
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
    monkeypatch.setattr(app, "_asr", lambda loaded: asr if asr is not None else _SilentASR())
    monkeypatch.setattr(app, "_tts", lambda loaded: _SessionTTS())
    monkeypatch.setattr(app, "wav_frames", lambda *args, **kwargs: frames())
    monkeypatch.setattr(app, "Speaker", lambda rate, device="": _SessionPlayer(rate, device, state=rig))
    if canceller is not None:
        monkeypatch.setattr(app, "_open_aec", lambda loaded: canceller)
    if reference_factory is not None:
        monkeypatch.setattr(app, "ReferenceBuffer", reference_factory)

    tuning = replace(
        cfg,
        barge_in=barge_in,
        barge_in_door=door,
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
        yield from _loud_frames(PAUSE_FRAMES * 2)
        snapshot("echo")
        # A quieter residual that is still under the double-talk ratio.
        canceller.residual_gain = 0.3
        yield from _loud_frames(PAUSE_FRAMES * 2)
        snapshot("under-the-ratio")
        # Double talk: the user's voice survives cancellation untouched. It
        # pauses, and the words it produces are what ends the turn.
        canceller.residual_gain = 1.0
        yield from _loud_frames(COMMIT_FRAMES)
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        _wait_until(
            lambda: rig.ledger is not None and (TURN, "barge_in") in rig.ledger.requests, timeout=1.0
        )
        snapshot("double-talk")
        # One more frame, so the capture thread sends the report before it stops.
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, canceller=canceller, events=PLAYING_EVENTS, asr=_WordASR()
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


class _SpyPipeline(app.VoicePipeline):
    """The real pipeline, recording the first sample of every fed chunk."""

    fed: list[float] = []

    def feed(self, chunk):
        _SpyPipeline.fed.append(chunk[0])
        return super().feed(chunk)


DOOR = 0.2
QUIET = 0.05   # below the door: our own echo
LOUD_VOICE = 0.3  # above the door: the user


# T-AUD-30
def test_door_mode_never_feeds_the_recogniser_below_the_threshold(cfg, monkeypatch):
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)

    def frames():
        rig.playing.wait(timeout=WAIT_S)
        yield from [[QUIET] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES * 3)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.playing.is_set(), "the answer must have been played"
    assert not [message for message in connection.sent if message.get("type") == "turn.cancel"]
    assert rig.aborts == 0
    # Everything below the door was discarded, so it never reached the recogniser.
    assert _SpyPipeline.fed == []


# T-AUD-31
def test_a_burst_under_the_pause_threshold_does_nothing(cfg, monkeypatch):
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)

    def frames():
        rig.playing.wait(timeout=WAIT_S)
        # Six chunks is 192 ms: under the 200 ms gate, so no pause and no cut.
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(6)]
        yield from [[QUIET] * FRAME_SAMPLES for _ in range(2)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.aborts == 0
    assert not [m for m in connection.sent if m.get("type") == "turn.cancel"]
    assert rig.ledger is not None and rig.ledger.requests == []


# T-AUD-34
def test_door_mode_cuts_the_turn_once_the_user_keeps_talking(cfg, monkeypatch):
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)

    def frames():
        rig.playing.wait(timeout=WAIT_S)
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(COMMIT_FRAMES)]
        # The words land when the recogniser finishes, after the silence.
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        _wait_until(
            lambda: rig.ledger is not None and (TURN, "barge_in") in rig.ledger.requests, timeout=1.0
        )
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=_WordASR()
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.aborts == 1, "512 ms above the door is a real interruption"
    assert [m for m in connection.sent if m.get("type") == "turn.cancel"] == [
        {"type": "turn.cancel", "id": "audio", "turn_id": TURN}
    ]
    # The user-visible part: the cut is reported once, for this turn.
    reports = [m for m in connection.sent if m.get("type") == "speech.report"]
    assert [(m["turn_id"], m["reason"]) for m in reports] == [(TURN, "barge_in")]
    # The frames above the door are the user, so they do reach the recogniser.
    assert any(abs(level - LOUD_VOICE) < 1e-9 for level in _SpyPipeline.fed)


# T-AUD-46
def test_a_false_alarm_pauses_and_then_resumes_without_cutting_the_turn(cfg, monkeypatch):
    def frames():
        rig.playing.wait(timeout=WAIT_S)
        # One cough clears the gate; nothing follows it.
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        time.sleep(app.BARGE_IN_GRACE_MS / 1000 + 0.2)
        yield from [[QUIET] * FRAME_SAMPLES for _ in range(2)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.playing.is_set(), "the answer was still playing"
    assert rig.aborts == 0, "a cough must not kill the answer"
    assert not [m for m in connection.sent if m.get("type") == "turn.cancel"]
    assert rig.ledger is not None and rig.ledger.requests == []


# T-AUD-47
def test_speech_that_resumes_after_a_pause_still_commits(cfg, monkeypatch):
    def frames():
        rig.playing.wait(timeout=WAIT_S)
        # A pause, a gap shorter than the grace window, then a real interruption.
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        yield from [[QUIET] * FRAME_SAMPLES for _ in range(4)]
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(COMMIT_FRAMES)]
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        _wait_until(lambda: rig.aborts >= 1, timeout=1.0)
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=_WordASR()
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.aborts == 1
    assert len([m for m in connection.sent if m.get("type") == "turn.cancel"]) == 1


def test_door_mode_turns_echo_cancellation_off(cfg):
    from dataclasses import replace

    tuned = replace(cfg, barge_in="door", barge_in_door=0.2, audio=replace(cfg.audio, aec=True))
    assert app.door_mode(tuned).audio.aec is False
    # The mode itself and the threshold must survive: the session prints both.
    assert app.door_mode(tuned).barge_in == "door"
    assert app.door_mode(tuned).barge_in_door == 0.2


def test_headphones_still_override_the_mode_and_turn_aec_off(cfg):
    from dataclasses import replace

    tuned = replace(cfg, barge_in="door", barge_in_door=0.2, audio=replace(cfg.audio, aec=True))
    headphones = app.headphones_mode(tuned)
    assert headphones.barge_in == "aec"
    assert headphones.audio.aec is False


# T-AUD-25
def test_an_unusable_reference_rate_degrades_the_session_to_half_duplex(cfg, monkeypatch, capsys, caplog):
    def broken_reference(rate: int) -> ReferenceBuffer:
        class _Unusable(ReferenceBuffer):
            def push(self, samples, src_rate: int) -> bool:
                return super().push(samples, 0)

        return _Unusable(rate)

    def frames():
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(PAUSE_FRAMES * 4)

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


# T-AUD-48
def test_the_arbiter_pauses_then_says_the_burst_is_long_enough():
    arbiter = app.BargeInArbiter(frame_ms=32)
    decisions = [arbiter.feed(True, index * 0.032) for index in range(1, 17)]

    assert decisions.index("pause") == 6, "224 ms is the first frame over the gate"
    assert decisions.index("ready") == 15, "512 ms is enough for words to count"
    assert decisions.count("pause") == 1
    assert decisions.count("ready") == 1
    # Still paused: only the recogniser can turn "long enough" into a decision.
    assert arbiter.paused
    assert arbiter.burst_ms == 512


def test_the_arbiter_resumes_after_the_grace_window():
    arbiter = app.BargeInArbiter(frame_ms=32)
    now = 0.0
    for _ in range(PAUSE_FRAMES):
        now += 0.032
        arbiter.feed(True, now)
    assert arbiter.paused

    assert arbiter.feed(False, now + 0.5) is None
    assert arbiter.feed(False, now + 1.4) is None
    assert arbiter.feed(False, now + 1.6) == "resume"
    assert not arbiter.paused


def test_speech_after_a_pause_continues_the_same_count():
    arbiter = app.BargeInArbiter(frame_ms=32)
    now = 0.0
    for _ in range(PAUSE_FRAMES):
        now += 0.032
        assert arbiter.feed(True, now) in (None, "pause")
    # A gap shorter than the grace window resets the counter, so the next burst
    # has to reach the commit threshold on its own.
    now += 0.4
    assert arbiter.feed(False, now) is None
    decisions = []
    for _ in range(PAUSE_FRAMES):
        now += 0.032
        decisions.append(arbiter.feed(True, now))
    assert "ready" not in decisions
    # ...and one more burst on top of the paused one is long enough.
    for _ in range(COMMIT_FRAMES):
        now += 0.032
        decisions.append(arbiter.feed(True, now))
    assert "ready" in decisions
    assert arbiter.burst_ms >= COMMIT_FRAMES * 32


def test_reset_drops_a_pause_that_can_no_longer_apply():
    arbiter = app.BargeInArbiter(frame_ms=32)
    now = 0.0
    for _ in range(PAUSE_FRAMES):
        now += 0.032
        arbiter.feed(True, now)
    assert arbiter.paused

    arbiter.reset()
    assert not arbiter.paused
    assert arbiter.feed(True, now + 10.0) is None, "the count starts again from zero"


class _WordASR:
    """Recognises '為' whenever it was fed anything: the stray-syllable case."""

    def __init__(self) -> None:
        self.accepted = 0
        self.reset_calls = 0

    def start(self) -> None:
        self.accepted = 0

    def accept(self, samples) -> None:
        self.accepted += 1

    def partial(self) -> str:
        return ""

    def is_endpoint(self) -> bool:
        return False

    def finish(self):
        return Transcript("為" if self.accepted else "", True)

    def reset(self) -> None:
        self.reset_calls += 1
        self.accepted = 0


# T-AUD-51
def test_a_false_alarm_never_becomes_a_turn(cfg, monkeypatch):
    asr = _WordASR()

    def frames():
        rig.playing.wait(timeout=WAIT_S)
        # One stray syllable clears the gate, then nothing follows it.
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        time.sleep(app.BARGE_IN_GRACE_MS / 1000 + 0.2)
        yield from [[QUIET] * FRAME_SAMPLES for _ in range(4)]
        yield from [[0.0] * FRAME_SAMPLES for _ in range(8)]

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=asr
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.aborts == 0
    assert asr.reset_calls >= 1, "the resume must clear the recogniser"
    assert [m for m in connection.sent if m.get("type") == "input.text"] == [], (
        "a cough must not become a user message"
    )


# T-AUD-52
def test_an_utterance_that_completes_while_paused_is_dropped(cfg, monkeypatch):
    asr = _WordASR()

    def frames():
        rig.playing.wait(timeout=WAIT_S)
        # Enough to pause, then 1.3 s of audio silence: with AEC on, the
        # recogniser sees it and endpoints while we are still deciding.
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch,
        cfg,
        frames=frames,
        canceller=_StubCanceller(residual_gain=1.0),
        events=PLAYING_EVENTS,
        asr=asr,
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert [m for m in connection.sent if m.get("type") == "input.text"] == []
