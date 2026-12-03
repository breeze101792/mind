"""ADR-0015: no sentence starts while the user is still speaking.

Two layers are covered here. The speak loop holds every queued sentence until
the capture thread clears `capture_active` (T-AUD-55, T-AUD-58, T-AUD-59), and
the capture thread owns the `input.state` edges: start, release, and one release
for each end path that produces no `input.text` (T-AUD-56, T-AUD-57).

All engines are fakes: the fake sink records sample counts, the fake socket
records every line sent to the daemon, and the fake synthesizer records what it
was asked to say. Threads are driven by events, never by a long sleep.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from mind.audio import app
from mind.audio.app import SpeechItem

from test_audio_barge_in import (
    DOOR,
    FRAME_SAMPLES,
    LOUD,
    PAUSE_FRAMES,
    QUIET,
    PLAYING_EVENTS,
    _RecordingLedger,
    _SessionPlayer,
    _SilentASR,
    _StubCanceller,
    _StubSupervisor,
    _WordASR,
)
from test_audio_playback import RATE, FakeTTS, SpeakRig, _wait_until

TICK_S = app.WATCHDOG_TICK_S
# `audio-pipeline.md`: the release must reach the synthesizer within two ticks.
# The extra tick absorbs scheduler jitter; the implementation polls every 50 ms.
RELEASE_BUDGET_S = 0.15
POLL_S = 0.005
WARMUP_TEXT = "ok"
# Short enough that a test frame list spans one utterance in a few frames.
CAPTURE_MIN_SPEECH_MS = 64
CAPTURE_END_SILENCE_MS = 100
# A 10 ms clip at the fake synthesizer's rate.
CLIP_S = 0.01
CLIP_SAMPLES = int(CLIP_S * RATE)


def _sleep_ticks(count: int) -> None:
    """Let the watchdog tick the given number of times; never one long sleep."""
    for _ in range(count):
        time.sleep(TICK_S)


def _collect_stderr(capsys, needle: str, *, timeout: float = 2.0) -> str:
    """Poll stderr until `needle` appears, returning everything seen so far."""
    seen = ""
    deadline = time.monotonic() + timeout
    while needle not in seen and time.monotonic() < deadline:
        seen += capsys.readouterr().err
        if needle in seen:
            break
        time.sleep(POLL_S)
    return seen


def _loud(count: int) -> list[list[float]]:
    return [[LOUD] * FRAME_SAMPLES for _ in range(count)]


def _quiet(count: int) -> list[list[float]]:
    return [[0.0] * FRAME_SAMPLES for _ in range(count)]


def _below_door(count: int) -> list[list[float]]:
    """Above the silence threshold, under the door: neither speech nor silence."""
    return [[QUIET] * FRAME_SAMPLES for _ in range(count)]


# T-AUD-55
def test_a_queued_sentence_waits_for_the_utterance_and_starts_within_the_budget(
    cfg, monkeypatch
):
    capture_active = threading.Event()
    capture_active.set()
    write_times: list[float] = []

    def on_player(player, _index: int) -> None:
        player.observe = lambda: write_times.append(time.monotonic())

    tts = FakeTTS(seconds=CLIP_S)
    rig = SpeakRig(cfg, monkeypatch, tts, capture_active=capture_active, player_hook=on_player)
    try:
        queued = ["First sentence.", "Second sentence.", "Third sentence."]
        for text in queued:
            rig.speech.put(SpeechItem(f"turn-{text[0]}", text, len(text)))

        # The speak thread takes the first item before it checks the gate, so a
        # cleared `idle` is the honest "it is holding now" signal.
        assert _wait_until(lambda: not rig.idle.is_set()), "the speak thread must reach the gate"
        _sleep_ticks(4)

        assert rig.players == [], "no player may be opened while the user is speaking"
        assert write_times == [], "not one sample may reach the sink"
        assert tts.synthesized == [WARMUP_TEXT], "nothing may be synthesized while held"

        released_at = time.monotonic()
        capture_active.clear()

        assert _wait_until(lambda: len(write_times) == len(queued)), "every queued sentence must play"
        assert write_times[0] - released_at <= RELEASE_BUDGET_S, (
            f"the first write arrived {write_times[0] - released_at:.3f}s after release"
        )
        assert tts.synthesized[1:] == queued, "the queue order must survive the hold"
        assert len(rig.players) == 1 and len(rig.players[0].writes) == len(queued)
        assert [len(chunk) for chunk in rig.players[0].writes] == [CLIP_SAMPLES] * len(queued)
    finally:
        rig.close()


class _StagedSocket:
    """A daemon connection whose inbound events can arrive mid-session."""

    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._pending: list[bytes] = []
        self.sent: list[dict] = []
        self.stamped: list[tuple[float, dict]] = []
        self.closed = False

    def connect(self, path) -> None:
        pass

    def push(self, *events: dict) -> None:
        with self._lock:
            self._pending.extend(json.dumps(event).encode() + b"\n" for event in events)
            self._lock.notify_all()

    def recv(self, size: int) -> bytes:
        with self._lock:
            while not self._pending and not self.closed:
                self._lock.wait(timeout=TICK_S)
            if not self._pending:
                return b""
            return self._pending.pop(0)

    def sendall(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            if not line.strip():
                continue
            message = json.loads(line)
            self.sent.append(message)
            self.stamped.append((time.monotonic(), message))

    def close(self) -> None:
        with self._lock:
            self.closed = True
            self._lock.notify_all()


class _TimedPlayer(_SessionPlayer):
    """The session player, recording when each write reached the sink."""

    def write(self, samples, *, cancel=None, pause=None) -> int:
        self.state.write_times.append(time.monotonic())
        return super().write(samples, cancel=cancel, pause=pause)


class _GateSession:
    """One `_session` against fakes, with the capture gate's state observable."""

    def __init__(
        self,
        cfg,
        monkeypatch,
        *,
        trigger: str = "continuous",
        barge_in: str = "half-duplex",
        door: float = 0.0,
        asr=None,
        tts=None,
        events=(),
        canceller=None,
    ) -> None:
        self.connection = _StagedSocket()
        if events:
            self.connection.push(*events)
        self.playing = threading.Event()
        self.writes: list[int] = []
        self.write_times: list[float] = []
        self.aborts = 0
        self.players: list[_TimedPlayer] = []
        self.ledger = _RecordingLedger()
        self.idle: threading.Event | None = None
        self.finished = threading.Event()
        self.error: BaseException | None = None
        self._frames = None

        def make_player(rate: int, device: str = "", *, player: str = "auto", margin_ms: int = 0) -> _TimedPlayer:
            player = _TimedPlayer(rate, device, state=self)
            self.players.append(player)
            return player

        monkeypatch.setattr(app, "PlaybackLedger", lambda: self.ledger)
        monkeypatch.setattr(app, "_supervise", lambda loaded: _StubSupervisor())
        monkeypatch.setattr(
            app,
            "socket",
            SimpleNamespace(AF_UNIX=None, SOCK_STREAM=None, socket=lambda *args: self.connection),
        )
        monkeypatch.setattr(app, "_asr", lambda loaded: asr if asr is not None else _SilentASR())
        monkeypatch.setattr(app, "_tts", lambda loaded: tts if tts is not None else FakeTTS(seconds=CLIP_S))
        monkeypatch.setattr(app, "wav_frames", lambda *args, **kwargs: self._frames())
        monkeypatch.setattr(app, "_open_player", make_player)
        monkeypatch.setattr(app, "_probe_audio", lambda cfg, **kwargs: None)
        if canceller is not None:
            monkeypatch.setattr(app, "_open_aec", lambda loaded: canceller)

        real_speak = app._speak_loop

        def spy(*args, **kwargs):
            # `_session` calls it positionally: cfg, speech, stop, idle, ...
            self.idle = args[3]
            return real_speak(*args, **kwargs)

        monkeypatch.setattr(app, "_speak_loop", spy)
        self.tuning = replace(
            cfg,
            barge_in=barge_in,
            barge_in_door=door,
            llm=replace(cfg.llm, request_timeout_ms=200),
            audio=replace(
                cfg.audio,
                trigger=trigger,
                playback_margin_ms=0,
                min_speech_ms=CAPTURE_MIN_SPEECH_MS,
                end_silence_ms=CAPTURE_END_SILENCE_MS,
            ),
        )

    def start(self, frames) -> None:
        self._frames = frames

        def run() -> None:
            try:
                app._session(self.tuning, wav=Path("gate.wav"))
            except BaseException as exc:  # noqa: BLE001 - a thread must report, not die silently
                self.error = exc
            finally:
                self.finished.set()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def messages(self, kind: str) -> list[dict]:
        return [message for message in self.connection.sent if message.get("type") == kind]

    def states(self) -> list[bool]:
        return [message["capturing"] for message in self.messages("input.state")]

    def close(self) -> None:
        assert self.finished.wait(timeout=3.0), "the session must finish"
        self.thread.join(timeout=3.0)
        assert self.error is None, f"the session raised {self.error!r}"


def _run_session(cfg, monkeypatch, frames, **kwargs) -> _GateSession:
    session = _GateSession(cfg, monkeypatch, **kwargs)
    session.start(frames)
    session.close()
    return session


# T-AUD-56
def test_a_report_queued_mid_utterance_is_held_and_the_utterance_still_goes_out(
    cfg, monkeypatch
):
    report_turn = "turn-report"
    report_text = "The lookup finished."
    tts = FakeTTS(seconds=CLIP_S)
    session = _GateSession(cfg, monkeypatch, barge_in="half-duplex", asr=_WordASR(), tts=tts)

    def frames():
        yield from _loud(3)
        assert _wait_until(lambda: True in session.states()), "the utterance must start first"

        # The report arrives while the user's sentence is still being recognised.
        session.connection.push(
            {"type": "turn.start", "turn_id": report_turn},
            {"type": "assistant.delta", "turn_id": report_turn, "text": report_text},
            {"type": "assistant.end", "turn_id": report_turn, "display_text": report_text},
        )
        assert _wait_until(lambda: session.idle is not None and not session.idle.is_set()), (
            "the speak thread must take the report and hold it"
        )
        # Anything spoken now would cut the half-sentence the VAD is listening to.
        assert session.players == []
        assert tts.synthesized == [WARMUP_TEXT]

        # The utterance ends normally: the frames must still reach the pipeline.
        yield from _quiet(6)

    session.start(frames)
    session.close()

    texts = session.messages("input.text")
    assert [message["text"] for message in texts] == ["為"], (
        "the drop branch must not swallow the frame that finalises the utterance"
    )
    states = session.states()
    assert states == [True, False], "the utterance's own edges are sent once each"
    sent = session.connection.sent
    text_at = next(index for index, message in enumerate(sent) if message.get("type") == "input.text")
    release_at = next(
        index
        for index, message in enumerate(sent)
        if message.get("type") == "input.state" and message["capturing"] is False
    )
    assert text_at < release_at, "input.text must reach the daemon before the release"

    assert tts.synthesized == [WARMUP_TEXT, report_text], "the report plays after the utterance"
    assert session.write_times, "the held report must reach the sink once released"
    assert session.write_times[0] >= session.connection.stamped[text_at][0], (
        "the report must not start before the utterance's text was sent"
    )


# T-AUD-57
def test_one_utterance_sends_exactly_two_edges_and_the_text_goes_out_first(cfg, monkeypatch):
    def frames():
        yield from _loud(3)
        yield from _quiet(6)

    session = _run_session(cfg, monkeypatch, frames, barge_in="half-duplex", asr=_WordASR())

    assert session.states() == [True, False], "one start and one release, repeats suppressed"
    sent = session.connection.sent
    assert [message["text"] for message in session.messages("input.text")] == ["為"]
    text_at = next(index for index, message in enumerate(sent) if message.get("type") == "input.text")
    release_at = next(
        index
        for index, message in enumerate(sent)
        if message.get("type") == "input.state" and message["capturing"] is False
    )
    assert text_at < release_at


# T-AUD-57
def test_a_rejected_barge_in_ends_the_utterance_with_one_release(cfg, monkeypatch):
    session = _GateSession(
        cfg,
        monkeypatch,
        barge_in="aec",
        asr=_WordASR(),
        tts=FakeTTS(seconds=3.0),
        events=PLAYING_EVENTS,
        canceller=_StubCanceller(residual_gain=1.0),
    )

    def frames():
        assert session.playing.wait(timeout=2.0), "the answer must be playing first"
        yield from _loud(PAUSE_FRAMES)
        # Long enough for the recogniser to finish, too short to commit.
        yield from _quiet(6)
        yield from _quiet(2)

    session.start(frames)
    session.close()

    assert session.aborts == 0, "a short burst must not cut the answer"
    assert session.messages("input.text") == [], "a rejected barge-in must not become a turn"
    states = session.states()
    assert states == [True, False], f"exactly one release, got {states}"


# T-AUD-57
def test_a_resumed_false_alarm_ends_the_utterance_with_one_release(cfg, monkeypatch):
    class _FastArbiter(app.BargeInArbiter):
        """The grace window is a product constant; this path is about `discard()`."""

        def __init__(self, *, frame_ms: int, **kwargs) -> None:
            super().__init__(frame_ms=frame_ms, grace_ms=0, **kwargs)

    monkeypatch.setattr(app, "BargeInArbiter", _FastArbiter)
    session = _GateSession(
        cfg,
        monkeypatch,
        barge_in="door",
        door=DOOR,
        asr=_SilentASR(),
        tts=FakeTTS(seconds=3.0),
        events=PLAYING_EVENTS,
        canceller=_StubCanceller(residual_gain=1.0),
    )

    def frames():
        assert session.playing.wait(timeout=2.0), "the answer must be playing first"
        yield from _loud(PAUSE_FRAMES)
        # Under the door: never fed to the recogniser, but enough to end the pause.
        yield from _below_door(4)

    session.start(frames)
    session.close()

    assert session.aborts == 0, "a false alarm must not cut the answer"
    assert session.messages("input.text") == []
    states = session.states()
    assert states == [True, False], f"the discard path must release once, got {states}"


# T-AUD-57
def test_the_stream_ending_mid_utterance_releases_once(cfg, monkeypatch):
    def frames():
        yield from _loud(3)
        return

    session = _run_session(cfg, monkeypatch, frames, asr=_SilentASR())

    assert session.messages("input.text") == [], "an unfinished utterance has no text"
    states = session.states()
    assert states == [True, False], f"the end of the stream must release once, got {states}"


# T-AUD-57
def test_ctrl_c_mid_utterance_releases_once(cfg, monkeypatch):
    def frames():
        yield from _loud(3)
        raise KeyboardInterrupt

    session = _run_session(cfg, monkeypatch, frames, asr=_SilentASR())

    assert session.messages("input.text") == []
    states = session.states()
    assert states == [True, False], f"Ctrl-C must release once, got {states}"


# T-AUD-58
def test_a_cancel_while_held_drops_the_item_and_leaves_the_next_one_alone(cfg, monkeypatch):
    capture_active = threading.Event()
    capture_active.set()
    tts = FakeTTS(seconds=CLIP_S)
    rig = SpeakRig(cfg, monkeypatch, tts, capture_active=capture_active)
    try:
        rig.speech.put(SpeechItem("turn-held", "Held report.", 12))
        assert _wait_until(lambda: not rig.idle.is_set()), "the item must be held"

        rig.interrupt.set()
        assert _wait_until(lambda: not rig.interrupt.is_set()), "the flag must be cleared"
        assert _wait_until(lambda: rig.idle.is_set()), "an empty queue reopens the microphone"

        assert tts.synthesized == [WARMUP_TEXT], "the dropped item must never be synthesized"
        assert rig.players == [], "the dropped item must never reach the sink"
        assert rig.ledger.requests == [], "nothing was playing, so no cut is reported"

        # The next item must not inherit anything from the dropped one.
        capture_active.clear()
        rig.speech.put(SpeechItem("turn-next", "The next sentence.", 18))
        assert _wait_until(lambda: len(tts.synthesized) == 2 and rig.players and rig.players[0].writes)
        assert tts.synthesized[1] == "The next sentence."
        assert rig.interrupt.is_set() is False
        # Not an exact count: the sink is free here, so the writer may already
        # have several slices in when this line runs.
        assert rig.players[0].writes, "the next sentence reaches the sink"
    finally:
        rig.close()


# T-AUD-59
def test_the_hold_cap_speaks_once_and_warns_once_per_session(cfg, monkeypatch, capsys):
    hold_cap_s = 0.1
    monkeypatch.setattr(app, "CAPTURE_HOLD_MAX_S", hold_cap_s)
    capture_active = threading.Event()
    capture_active.set()
    tts = FakeTTS(seconds=CLIP_S)
    rig = SpeakRig(cfg, monkeypatch, tts, capture_active=capture_active)
    seen = ""
    try:
        rig.speech.put(SpeechItem("turn-one", "First held sentence.", 20))
        assert _wait_until(lambda: len(tts.synthesized) == 2), "the cap must let the item through"
        seen += _collect_stderr(capsys, "still capturing after")
        assert "still capturing after" in seen, "the stuck capture state must be warned about"
        assert capture_active.is_set(), "the test keeps the state stuck"

        # The next wait starts its own clock and does not warn again.
        rig.speech.put(SpeechItem("turn-two", "Second held sentence.", 21))
        assert _wait_until(lambda: len(tts.synthesized) == 3), "the next item is released too"
        seen += capsys.readouterr().err

        assert _wait_until(lambda: rig.players and len(rig.players[0].writes) == 2), (
            "each item is spoken exactly once"
        )
        assert seen.count("still capturing after") == 1, "one warning per session"
    finally:
        rig.close()
