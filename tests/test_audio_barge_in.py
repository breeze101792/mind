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

import pytest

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


class _ScheduledCanceller(_StubCanceller):
    """Perfect on the onset frames, heavy afterwards.

    Models the real case the ratio gate mishandles: once the writer is paused the
    user's voice is the only thing left, but it is quieter than the tail we were
    playing, so `residual / near` stays low even though the residual is real speech.
    """

    def __init__(self, *, onset_calls: int, onset_gain: float = 1.0, after_gain: float = 0.1) -> None:
        super().__init__(residual_gain=onset_gain)
        self._onset_calls = onset_calls
        self._after_gain = after_gain
        self._calls = 0

    def process_chunk(self, chunk, reference):
        gain = self.residual_gain if self._calls < self._onset_calls else self._after_gain
        self._calls += 1
        return [sample * gain for sample in chunk]


class _RaisingCanceller(_StubCanceller):
    """Double talk until the given call, then the native canceller fails."""

    def __init__(self, *, fail_after: int) -> None:
        super().__init__(residual_gain=1.0)
        self.fail_after = fail_after
        self.calls = 0

    def process_chunk(self, chunk, reference):
        self.calls += 1
        if self.calls >= self.fail_after:
            raise RuntimeError("aec failed")
        return super().process_chunk(chunk, reference)


class _SessionPlayer:
    def __init__(self, rate: int, device: str = "", *, state) -> None:
        self.rate = rate
        self.state = state
        self.writes: list[int] = []
        self.aborted = 0
        self.error: Exception | None = None

    def write(self, samples, *, cancel=None, pause=None) -> int:
        self.writes.append(len(samples))
        self.state.playing.set()
        return len(samples)

    def abort(self) -> None:
        self.aborted += 1
        self.state.aborts += 1
        self.state.abort_at = time.monotonic()

    def close(self, drain: bool = True) -> None:
        pass

    def take_underrun(self) -> bool:
        return False


class _SessionTTS:
    def __init__(self, seconds: float = 3.0, *, rate: int = CAPTURE_RATE) -> None:
        self.seconds = seconds
        self.rate = rate

    def synthesize(self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0):
        samples = [0.1] * int(self.seconds * self.rate)
        return SimpleNamespace(samples=samples, sample_rate=self.rate, duration_s=len(samples) / self.rate)


class Rig:
    def __init__(self) -> None:
        self.playing = threading.Event()
        self.aborts = 0
        self.abort_at: float | None = None
        self.ledger: _RecordingLedger | None = None
        self.player: _SessionPlayer | None = None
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
    no_aec=False,
    reference_factory=None,
    events=(),
    barge_in="aec",
    door=0.0,
    asr=None,
    tts=None,
):
    """Run one `_session` against fakes; returns the rig once it exits."""
    rig = Rig()
    connection = _SessionSocket(events)

    def make_ledger() -> _RecordingLedger:
        rig.ledger = _RecordingLedger()
        return rig.ledger

    def make_player(rate: int, device: str = "", *, player: str = "auto", margin_ms: int = 0) -> _SessionPlayer:
        rig.player = _SessionPlayer(rate, device, state=rig)
        return rig.player

    monkeypatch.setattr(app, "PlaybackLedger", make_ledger)
    monkeypatch.setattr(app, "_supervise", lambda loaded: _StubSupervisor())
    monkeypatch.setattr(
        app,
        "socket",
        SimpleNamespace(AF_UNIX=None, SOCK_STREAM=None, socket=lambda *args: connection),
    )
    monkeypatch.setattr(app, "_asr", lambda loaded: asr if asr is not None else _SilentASR())
    monkeypatch.setattr(app, "_tts", lambda loaded: tts if tts is not None else _SessionTTS())
    monkeypatch.setattr(app, "wav_frames", lambda *args, **kwargs: frames(rig))
    monkeypatch.setattr(app, "_open_player", make_player)
    monkeypatch.setattr(app, "_probe_audio", lambda cfg, **kwargs: None)
    if no_aec:
        monkeypatch.setattr(app, "_open_aec", lambda loaded: None)
    elif canceller is not None:
        monkeypatch.setattr(app, "_open_aec", lambda loaded: canceller)
    elif barge_in == "door":
        # Door mode needs the canceller; this stand-in leaves the near end
        # untouched, which is double talk without an echo path.
        pass_through = _StubCanceller(residual_gain=1.0)
        monkeypatch.setattr(app, "_open_aec", lambda loaded: pass_through)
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

    def frames(rig):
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

    def frames(rig):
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


# T-AUD-30b
def test_raw_capture_above_the_old_threshold_does_not_count_when_the_residual_is_low(
    cfg, monkeypatch
):
    """The laptop case: our own echo is as loud as the user, so the raw frame lies."""
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)
    # The calibration pair would have put the old raw threshold at 0.24, so a
    # 0.3 near frame passed it. AEC leaves 1% of that, well under the door.
    canceller = _StubCanceller(residual_gain=0.01)

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(COMMIT_FRAMES)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch,
        cfg,
        frames=frames,
        canceller=canceller,
        events=PLAYING_EVENTS,
        barge_in="door",
        door=DOOR,
        asr=_WordASR(),
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.aborts == 0
    assert [m for m in connection.sent if m.get("type") in (
        "turn.cancel", "input.text"
    )] == []
    assert canceller.residual_gain == 0.01
    assert _SpyPipeline.fed == [], "the residual is the frame the door judges"


# T-AUD-31
def test_a_burst_under_the_pause_threshold_does_nothing(cfg, monkeypatch):
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)

    def frames(rig):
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

    def frames(rig):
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
    asr = _WordASR()

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        # One cough clears the gate; nothing follows it.
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        time.sleep(app.BARGE_IN_GRACE_MS / 1000 + 0.2)
        # After the pause a below-door level is ordinary speech, so the stream
        # has to be silent here — that is what a resumed alarm looks like.
        yield from [[0.0] * FRAME_SAMPLES for _ in range(2)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=asr
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.playing.is_set(), "the answer was still playing"
    assert rig.aborts == 0, "a cough must not kill the answer"
    assert asr.reset_calls >= 1, "the resume must clear the recogniser"
    assert not [m for m in connection.sent if m.get("type") == "turn.cancel"]
    assert rig.ledger is not None and rig.ledger.requests == []


# T-AUD-47
def test_speech_that_resumes_after_a_pause_still_commits(cfg, monkeypatch):
    def frames(rig):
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


def test_door_mode_keeps_echo_cancellation_on(cfg):
    from dataclasses import replace

    tuned = replace(cfg, barge_in="door", barge_in_door=0.2, audio=replace(cfg.audio, aec=True))
    assert app.door_mode(tuned).audio.aec is True
    # The mode itself and the threshold must survive: the session prints both.
    assert app.door_mode(tuned).barge_in == "door"
    assert app.door_mode(tuned).barge_in_door == 0.2


def test_door_without_the_canceller_degrades_to_half_duplex(cfg, monkeypatch, capsys):
    """The door now judges the residual; with no canceller it has no threshold."""
    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(COMMIT_FRAMES)

    rig, connection, thread, finished = _run_session(
        monkeypatch,
        cfg,
        frames=frames,
        no_aec=True,
        events=PLAYING_EVENTS,
        barge_in="door",
        door=DOOR,
        asr=_WordASR(),
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    err = capsys.readouterr().err
    assert "ERR-AUD-007" in err
    assert "door mode has no threshold without echo cancellation" in err
    assert rig.aborts == 0, "a door with no residual must not judge barge-in"
    assert [m for m in connection.sent if m.get("type") in ("turn.cancel", "input.text")] == []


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

    def frames(rig):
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

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        # One stray syllable clears the gate, then nothing follows it.
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        time.sleep(app.BARGE_IN_GRACE_MS / 1000 + 0.2)
        yield from [[0.0] * FRAME_SAMPLES for _ in range(4)]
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

    def frames(rig):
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


# T-AUD-60
def test_door_mode_counts_the_whole_segment_after_the_pause(cfg, monkeypatch):
    """The door protects the onset; the moment the writer pauses, the vad decides."""
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        # Above the vad threshold, below the door. From the pause on this is the
        # user's own segment: it counts and it reaches the recogniser.
        yield from [[QUIET] * FRAME_SAMPLES for _ in range(COMMIT_FRAMES + 4)]
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        _wait_until(lambda: rig.aborts >= 1, timeout=1.0)
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=_WordASR()
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.aborts == 1, "a normal-volume sentence is an interruption"
    assert len([m for m in connection.sent if m.get("type") == "turn.cancel"]) == 1
    assert [m for m in connection.sent if m.get("type") == "input.text"]
    assert any(abs(level - QUIET) < 1e-9 for level in _SpyPipeline.fed), (
        "the continuation must reach the recogniser"
    )


# T-AUD-61
def test_a_cough_plus_the_buffered_echo_stays_under_the_floor(cfg, monkeypatch):
    """224 ms of voice plus ~200 ms of our own tail is still short of 500."""
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)
    asr = _ScriptedASR(["為"])

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        # The device is still playing us: six frames of below-door level.
        yield from [[QUIET] * FRAME_SAMPLES for _ in range(6)]
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=asr
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    kinds = [message.get("type") for message in connection.sent]
    assert rig.aborts == 0, "224 ms plus the tail must not cut the answer"
    assert "turn.cancel" not in kinds and "input.text" not in kinds
    assert asr.finalised == ["為"], "the cough was recognised and then dropped"
    assert any(abs(level - QUIET) < 1e-9 for level in _SpyPipeline.fed), (
        "the paused segment now reaches the recogniser"
    )


# T-AUD-118
def test_aec_mode_counts_the_quiet_continuation_after_the_pause(cfg, monkeypatch):
    """After the pause the ratio gate would drop a quiet voice; the level gate must not."""
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(PAUSE_FRAMES)]
        # Residual 0.03: above vad_threshold (0.02), below 0.35 * near (0.07).
        # The voice is quieter than the tail we were playing, which is exactly
        # what the ratio gate would reject.
        yield from [[0.2] * FRAME_SAMPLES for _ in range(COMMIT_FRAMES + 4)]
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        _wait_until(lambda: rig.aborts >= 1, timeout=1.0)
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch,
        cfg,
        frames=frames,
        canceller=_ScheduledCanceller(onset_calls=PAUSE_FRAMES, after_gain=0.15),
        events=PLAYING_EVENTS,
        asr=_WordASR(),
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.aborts == 1, "a quiet but real continuation must still interrupt"
    assert len([m for m in connection.sent if m.get("type") == "turn.cancel"]) == 1


# --- ADR-0017: the rest of a cut turn is silent ---------------------------------


class _ScriptedASR(_WordASR):
    """Returns the next text from a script on each finalise, and records it."""

    def __init__(self, texts: list[str]) -> None:
        super().__init__()
        self.texts = list(texts)
        self.finalised: list[str] = []

    def finish(self):
        text = self.texts[len(self.finalised)] if len(self.finalised) < len(self.texts) else ""
        self.finalised.append(text)
        return Transcript(text, True)


# 12 × 32 ms = 384 ms: past the 224 ms pause gate, short of the 500 ms floor.
UNDER_FLOOR_FRAMES = 12
SIX_CHARS = "六個字的句子"
FIRST_WORDS = "第一句"
SECOND_WORDS = "第二句"
# Short enough that a pause can land while its last samples are still buffered.
TAIL_ANSWER_S = 0.3


# T-AUD-62
def test_door_mode_drops_a_recognised_fragment_under_the_commit_floor(cfg, monkeypatch):
    """Words do not override the 500 ms floor: 384 ms pauses, then loses them."""
    asr = _ScriptedASR([SIX_CHARS])

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from [[LOUD_VOICE] * FRAME_SAMPLES for _ in range(UNDER_FLOOR_FRAMES)]
        # Silence until the recogniser finalises the fragment.
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=asr
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    kinds = [message.get("type") for message in connection.sent]
    assert rig.playing.is_set(), "the answer must have been playing"
    assert "turn.cancel" not in kinds, "384 ms is not enough to end the answer"
    assert "input.text" not in kinds, "the words do not override the 500 ms floor"
    assert rig.aborts == 0
    assert asr.finalised == [SIX_CHARS], "the fragment was recognised and then dropped"


# T-AUD-68
def test_half_duplex_plays_the_whole_answer_and_ignores_the_voice_over(cfg, monkeypatch):
    _SpyPipeline.fed = []
    monkeypatch.setattr(app, "VoicePipeline", _SpyPipeline)
    answer_s = 1.0

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(COMMIT_FRAMES + PAUSE_FRAMES)
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch,
        cfg,
        frames=frames,
        events=PLAYING_EVENTS,
        barge_in="half-duplex",
        asr=_WordASR(),
        tts=_SessionTTS(seconds=answer_s),
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.playing.is_set(), "the answer must have been playing"
    assert rig.aborts == 0, "half-duplex never cuts the answer"
    assert [m for m in connection.sent if m.get("type") in ("turn.cancel", "input.text")] == []
    assert [m for m in connection.sent if m.get("type") == "input.state" and m.get("capturing")] == [], (
        "the microphone never opens while the answer plays"
    )
    assert all(abs(level) < 1e-9 for level in _SpyPipeline.fed), (
        "the overlapping voice never reaches the recogniser"
    )
    assert rig.player is not None
    assert sum(rig.player.writes) == int(answer_s * CAPTURE_RATE), "the whole answer reached the player"


# T-AUD-69
def test_a_second_utterance_after_a_commit_becomes_a_second_turn(cfg, monkeypatch):
    asr = _ScriptedASR([FIRST_WORDS, SECOND_WORDS])

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(COMMIT_FRAMES)
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        # The interrupt path has run, so the gate is open and the turn is cut.
        _wait_until(lambda: rig.ledger is not None and (TURN, "barge_in") in rig.ledger.requests, timeout=1.0)
        yield from _loud_frames(COMMIT_FRAMES)
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=asr
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert [m["text"] for m in connection.sent if m.get("type") == "input.text"] == [FIRST_WORDS, SECOND_WORDS]
    assert len([m for m in connection.sent if m.get("type") == "turn.cancel"]) == 1
    assert len(asr.finalised) == 2, "the second sentence is judged as a turn of its own"


# T-AUD-70
def test_a_pause_in_the_last_samples_of_the_answer_still_commits(cfg, monkeypatch):
    """The buffered tail plays out while paused; the words still cut the turn."""

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        # The pause lands while the answer's last samples are still buffered.
        yield from _loud_frames(PAUSE_FRAMES)
        time.sleep(TAIL_ANSWER_S + 0.2)
        yield from _loud_frames(COMMIT_FRAMES)
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        _wait_until(lambda: rig.aborts >= 1, timeout=1.0)
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch,
        cfg,
        frames=frames,
        events=PLAYING_EVENTS,
        barge_in="door",
        door=DOOR,
        asr=_WordASR(),
        tts=_SessionTTS(seconds=TAIL_ANSWER_S),
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert len([m for m in connection.sent if m.get("type") == "turn.cancel"]) == 1
    assert [m for m in connection.sent if m.get("type") == "input.text"], "the fragment becomes a turn"
    reports = [m for m in connection.sent if m.get("type") == "speech.report"]
    # The cut point is the end of the answer: there was no audio left to resume.
    assert [(m["turn_id"], m["reason"], m["heard_chars"]) for m in reports] == [(TURN, "barge_in", len(ANSWER))]


# T-AUD-67
@pytest.mark.skip(
    reason=(
        "unverified: not reachable deterministically. _speak_loop's watchdog calls gate.hold() "
        "before gate.tick() in the same 50 ms iteration, and hold() makes tick() refuse even when "
        "the deadline has already passed (test_a_held_gate_keeps_the_microphone_closed_until_it_resumes), "
        "so far_active cannot clear while paused. The paused->answer-over branch needs the gate to "
        "expire in the sub-iteration window between the hold check and the tick, which a test cannot "
        "open without faking hold() itself. The observable half (a pause near the end of the answer) "
        "is covered by T-AUD-70."
    )
)
def test_the_timeline_expiring_while_paused_leaves_the_fragment_as_a_turn():
    """The row is in docs/architecture/conversation-state-machine.md §3.5, last line."""


# --- thresholds, commits, and the reader's cut cell ------------------------------


# T-AUD-74
def test_the_pause_and_commit_thresholds_are_inclusive_at_the_frame():
    """200 ms and 500 ms are `>=`; one 32 ms frame under each must do nothing."""
    # A 100 ms frame can land exactly on the boundary.
    exact = app.BargeInArbiter(frame_ms=100)
    assert exact.feed(True, 0.1) is None, "100 ms is one frame under the pause gate"
    assert exact.feed(True, 0.2) == "pause", "200 ms is exactly the pause gate"
    assert exact.feed(True, 0.3) is None
    assert exact.feed(True, 0.4) is None, "400 ms is one frame under the commit gate"
    assert exact.feed(True, 0.5) == "ready", "500 ms is exactly the commit gate"

    # The real 32 ms frame: 192 ms is not a pause, 224 ms is.
    under = app.BargeInArbiter(frame_ms=32)
    first = [under.feed(True, index * 0.032) for index in range(1, 7)]
    assert first == [None] * 6, "6 frames are 192 ms, under the 200 ms gate"
    assert under.feed(True, 7 * 0.032) == "pause"

    # 480 ms of speech is one 32 ms frame under the 500 ms floor.
    short = app.BargeInArbiter(frame_ms=32)
    decisions = [short.feed(True, index * 0.032) for index in range(1, 16)]
    assert "ready" not in decisions, "15 frames are 480 ms, under the 500 ms floor"
    assert short.feed(True, 16 * 0.032) == "ready"


# T-AUD-75
def test_a_second_pause_in_the_same_answer_starts_a_fresh_burst():
    arbiter = app.BargeInArbiter(frame_ms=32)
    now = 0.0
    decisions: list[str | None] = []
    for _ in range(PAUSE_FRAMES):
        now += 0.032
        decisions.append(arbiter.feed(True, now))
    assert decisions.count("pause") == 1
    assert arbiter.burst_ms == 224

    now += app.BARGE_IN_GRACE_MS / 1000 + 0.1
    assert arbiter.feed(False, now) == "resume"
    assert not arbiter.paused

    for _ in range(PAUSE_FRAMES):
        now += 0.032
        decisions.append(arbiter.feed(True, now))

    assert decisions.count("pause") == 2, "a resumed alarm may pause again in the same answer"
    assert arbiter.burst_ms == 224, "the second burst is its own, not the sum of both"


class _OrderedEvent(threading.Event):
    """An Event whose `set()` can assert the state the caller must have reached first."""

    def __init__(self, check) -> None:
        super().__init__()
        self._check = check

    def set(self) -> None:
        self._check()
        super().set()


# T-AUD-76
def test_a_commit_cuts_first_and_a_commit_without_a_turn_cancels_nothing():
    connection = _SessionSocket()
    cut_turn = [None]

    def cut_cell_is_already_set() -> None:
        assert cut_turn[0] == "turn-live", "the reader must be muted before the interrupt is set"

    interrupt = _OrderedEvent(cut_cell_is_already_set)
    pause = threading.Event()
    pause.set()

    app._commit_barge_in(connection, "turn-live", interrupt, pause, cut_turn)

    assert cut_turn == ["turn-live"]
    assert interrupt.is_set()
    assert not pause.is_set(), "a committed pause would hold the next answer"
    assert connection.sent == [{"type": "turn.cancel", "id": "audio", "turn_id": "turn-live"}]

    # A `job.report` turn's audio plays after its `turn.end`, so there is no
    # active turn to cancel; cutting it must still stop playback.
    connection = _SessionSocket()
    cut_turn = [None]
    interrupt = threading.Event()
    pause = threading.Event()
    pause.set()

    app._commit_barge_in(connection, None, interrupt, pause, cut_turn)

    assert connection.sent == [], "there is no turn to cancel"
    assert cut_turn == [None], "there is no turn to mute"
    assert interrupt.is_set(), "the player still has to stop"
    assert not pause.is_set()


class _UtterOnPausePipeline:
    """Stands in for `VoicePipeline` so the finalising frame is exact."""

    def __init__(self, *, finalise_on: int, text: str, **kwargs) -> None:
        self._finalise_on = finalise_on
        self._text = text
        self._fed = 0
        self.capturing = False
        self.discarded = 0

    def feed(self, chunk):
        self._fed += 1
        if self._fed == self._finalise_on:
            return app.Utterance(self._text, [])
        return None

    def finish(self):
        return app.Utterance("", [])

    def discard(self) -> None:
        self.discarded += 1


# T-AUD-77
def test_an_utterance_finalising_on_the_pause_frame_is_dropped(cfg, monkeypatch):
    """The pause sets on the same frame the recogniser ends; the burst is still short."""
    monkeypatch.setattr(
        app,
        "VoicePipeline",
        lambda **kwargs: _UtterOnPausePipeline(finalise_on=PAUSE_FRAMES, text=SIX_CHARS),
    )

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(PAUSE_FRAMES + 2)
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    kinds = [message.get("type") for message in connection.sent]
    assert "turn.cancel" not in kinds, "224 ms is below the 500 ms floor"
    assert "input.text" not in kinds
    assert rig.aborts == 0


# T-AUD-78
def test_a_whitespace_only_transcript_is_not_words(cfg, monkeypatch):
    """The pipeline strips a transcript, so spaces are the same as nothing."""
    asr = _ScriptedASR(["   "])

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(COMMIT_FRAMES)
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, events=PLAYING_EVENTS, barge_in="door", door=DOOR, asr=asr
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert asr.finalised == ["   "], "the fragment was recognised and then stripped"
    kinds = [message.get("type") for message in connection.sent]
    assert "turn.cancel" not in kinds, "spaces are not words to commit an interruption"
    assert "input.text" not in kinds
    assert rig.aborts == 0


REPORT_TURN = "turn-report-live"
REPORT_TEXT = "The lookup finished and the answer is forty two."
# The daemon finalises a report turn before it announces it: `assistant.end`,
# then `turn.end`, then `job.report`. The audio therefore starts after the turn
# is over, which is the state this case pins.
REPORT_DONE_EVENTS = [
    {"type": "turn.start", "turn_id": REPORT_TURN, "kind": "report"},
    {"type": "assistant.end", "turn_id": REPORT_TURN, "display_text": REPORT_TEXT},
    {"type": "turn.end", "turn_id": REPORT_TURN, "reason": "complete"},
    {"type": "job.report", "turn_id": REPORT_TURN, "text": REPORT_TEXT},
]


# T-AUD-79
def test_cutting_a_reports_audio_after_its_turn_end_cancels_nothing(cfg, monkeypatch):
    """The report's `turn.end` precedes its audio, so there is no active turn."""

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(COMMIT_FRAMES)
        yield from [[0.0] * FRAME_SAMPLES for _ in range(45)]
        _wait_until(
            lambda: rig.ledger is not None and (REPORT_TURN, "barge_in") in rig.ledger.requests,
            timeout=1.0,
        )
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch,
        cfg,
        frames=frames,
        events=REPORT_DONE_EVENTS,
        barge_in="door",
        door=DOOR,
        asr=_WordASR(),
        tts=_SessionTTS(seconds=3.0),
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert rig.aborts == 1, "the report's audio is still cut"
    assert not [m for m in connection.sent if m.get("type") == "turn.cancel"], (
        "a turn that already ended has nothing to cancel"
    )
    assert [m for m in connection.sent if m.get("type") == "input.text"], (
        "the words are still the user's next turn"
    )
    reports = [m for m in connection.sent if m.get("type") == "speech.report"]
    assert [(m["turn_id"], m["reason"], m["heard_chars"]) for m in reports] == [
        (REPORT_TURN, "barge_in", 0)
    ], "the report still says where its playback was cut"


# T-AUD-80
def test_degrading_to_half_duplex_while_paused_releases_the_pause(cfg, monkeypatch):
    seen: dict[str, threading.Event | None] = {}
    original = app._write

    def spy(player, samples, cancel, pause=None):
        seen["pause"] = pause
        return original(player, samples, cancel, pause)

    monkeypatch.setattr(app, "_write", spy)
    canceller = _RaisingCanceller(fail_after=PAUSE_FRAMES + 1)

    def frames(rig):
        rig.playing.wait(timeout=WAIT_S)
        yield from _loud_frames(PAUSE_FRAMES)
        yield from _loud_frames(2)  # the canceller raises here
        yield from _loud_frames(2)  # half-duplex now: the session just skips these
        yield [0.0] * FRAME_SAMPLES

    rig, connection, thread, finished = _run_session(
        monkeypatch, cfg, frames=frames, canceller=canceller, events=PLAYING_EVENTS
    )
    assert finished.wait(timeout=WAIT_S), "the session must finish"
    thread.join(timeout=WAIT_S)

    assert seen.get("pause") is not None
    assert not seen["pause"].is_set(), "a pause left over after the mode changed freezes the session"
