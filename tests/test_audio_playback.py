"""Playing a queued sentence, and the cut report an interruption produces.

Every player, synthesizer and clock here is a fake: the host has no sound card.
The speak loop, the playback ledger and the event reader are the real ones.
"""

from __future__ import annotations

import gc
import io
import json
import queue
import subprocess
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mind.audio import app
from mind.audio.aec import ReferenceBuffer
from mind.audio.app import (
    PlaybackGate,
    PlaybackLedger,
    SpeechItem,
    _emit_reports,
    _handle_interrupt,
    _read_events,
    _speak_loop,
)
from mind.audio.player import write_slice_samples
from mind.audio.player_alsa import Speaker

RATE = 16000
PLAY_RATE = app.CONVERT_RATE
SLICE_MS = 20
WAIT_S = 2.0
POLL_S = 0.005
REPORT_BARGE_IN = "barge_in"
REPORT_TRUNCATED = "truncated"
# The watcher polls every WATCHDOG_TICK_S; the host can add scheduler jitter on
# top, but a reaction that waits for a clip to finish is far outside this.
REACTION_BUDGET_S = 4 * app.WATCHDOG_TICK_S


def _samples(seconds: float, *, rate: int = RATE, amplitude: float = 0.2) -> list[float]:
    return [amplitude] * max(1, int(seconds * rate))


def _wait_until(predicate, timeout: float = WAIT_S) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(POLL_S)
    return predicate()


def _stderr_contains(capsys, needle: str, *, timeout: float = 2.0) -> bool:
    """Poll for a line on stderr; each `readouterr()` consumes what it returns."""
    seen = ""
    deadline = time.monotonic() + timeout
    while needle not in seen and time.monotonic() < deadline:
        seen += capsys.readouterr().err
        if needle in seen:
            return True
        time.sleep(POLL_S)
    return needle in seen


class Trace:
    """Ordered record shared by the fake player and the fake reference buffer."""

    def __init__(self) -> None:
        self.events: list[tuple[str, int]] = []

    def add(self, kind: str, index: int) -> None:
        self.events.append((kind, index))


class CountingEvent(threading.Event):
    """An Event that counts `clear()`, to pin the single-clearing-site rule."""

    def __init__(self) -> None:
        super().__init__()
        self.clears = 0

    def clear(self) -> None:
        self.clears += 1
        super().clear()


class FakePlayer:
    """A player that records what it was given, and whether it was killed."""

    def __init__(self, rate: int, device: str = "", *, trace: Trace | None = None) -> None:
        self.rate = rate
        self.device = device
        self.trace = trace
        self.writes: list[list[float]] = []
        self.reference_lengths: list[int] = []
        self.aborted = 0
        self.closed = 0
        self.abort_at: float | None = None
        self.entered = threading.Event()
        self.entered_count = 0
        self.hold: threading.Event | None = None
        self.observe = None
        self.dead = False
        self.error: Exception | None = None

    def write(self, samples, *, cancel=None, pause=None) -> int:
        self.entered.set()
        self.entered_count += 1
        if self.observe is not None:
            self.reference_lengths.append(self.observe())
        if self.hold is not None:
            self.hold.wait(timeout=WAIT_S)
        if self.dead:
            # ERR-AUD-003: the device is gone. A short write is not how the port
            # says that, `error` is.
            self.error = OSError("device lost")
            return 0
        if cancel is not None and cancel.is_set():
            return 0
        if self.trace is not None:
            self.trace.add("write", len(self.writes))
        self.writes.append(list(samples))
        return len(samples)

    def abort(self) -> None:
        self.aborted += 1
        self.abort_at = time.monotonic()

    def close(self, drain: bool = True) -> None:
        self.closed += 1

    def take_underrun(self) -> bool:
        return False


class FakeTTS:
    """Non-streaming synthesis: one clip per sentence."""

    def __init__(self, seconds: float = 0.2, *, rate: int = RATE) -> None:
        self.seconds = seconds
        self.rate = rate
        self.synthesized: list[str] = []

    def synthesize(self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0):
        self.synthesized.append(text)
        samples = _samples(self.seconds, rate=self.rate)
        return SimpleNamespace(samples=samples, sample_rate=self.rate, duration_s=len(samples) / self.rate)


class StreamingTTS:
    """Yields fixed chunks, optionally held so an interrupt can land mid-clip."""

    def __init__(
        self,
        chunks: list[list[float]],
        *,
        hold: threading.Event | None = None,
        close_error: BaseException | None = None,
    ) -> None:
        self.chunks = chunks
        self.hold = hold
        self.close_error = close_error
        self.raised = False
        self.streamed: list[str] = []

    def synthesize(self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0):
        return SimpleNamespace(samples=[0.0], sample_rate=RATE, duration_s=0.0)

    def stream(self, text: str, *, language: str | None = None, speed: float = 1.0):
        self.streamed.append(text)
        try:
            for index, chunk in enumerate(self.chunks):
                if index and self.hold is not None:
                    # Paced, so the interrupt lands while the generator is idle.
                    self.hold.wait(timeout=WAIT_S)
                yield chunk
        except GeneratorExit:
            # `tts_edge.stream` waits on its decoder here; the wait can time out.
            if self.close_error is not None and not self.raised:
                self.raised = True
                raise self.close_error
            return


class BlockingTTS:
    """A streaming synthesizer whose teardown blocks, then fails.

    `tts_edge.stream` spends up to twelve seconds in teardown (`wait(10)` plus
    `join(2)`), so the interrupt path must not run it inline.
    """

    def __init__(self, chunks: list[list[float]], *, hold: threading.Event | None = None) -> None:
        self.chunks = chunks
        self.hold = hold
        self.blocking = threading.Event()
        self.finished = threading.Event()
        self.release = threading.Event()

    def synthesize(self, text: str, *, language: str | None = None, speaker: int = 0, speed: float = 1.0):
        return SimpleNamespace(samples=[0.0], sample_rate=RATE, duration_s=0.0)

    def stream(self, text: str, *, language: str | None = None, speed: float = 1.0):
        try:
            for index, chunk in enumerate(self.chunks):
                if index and self.hold is not None:
                    self.hold.wait(timeout=WAIT_S)
                yield chunk
        except GeneratorExit:
            self.blocking.set()
            self.release.wait(timeout=5.0)
            self.finished.set()
            raise subprocess.TimeoutExpired("ffmpeg", 10)


class RecordingReference(ReferenceBuffer):
    """The real buffer, recording each push and its place in the trace."""

    def __init__(self, rate: int, *, trace: Trace | None = None, **kwargs) -> None:
        super().__init__(rate, **kwargs)
        self.trace = trace
        self.pushed: list[list[float]] = []

    def push(self, samples, src_rate: int) -> bool:
        if self.trace is not None:
            self.trace.add("push", len(self.pushed))
        self.pushed.append(list(samples))
        return super().push(samples, src_rate)


class RecordingLedger(PlaybackLedger):
    """The real ledger, recording what the interrupt path asked it to report."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[tuple[str, str]] = []

    def request(self, turn_id: str, reason: str) -> None:
        self.requests.append((turn_id, reason))
        super().request(turn_id, reason)


class FakeConnection:
    """One fake daemon connection: replays events, records what we send."""

    def __init__(self, events: list[dict] | bytes = ()) -> None:
        self.incoming = (
            events if isinstance(events, bytes) else b"".join(json.dumps(e).encode() + b"\n" for e in events)
        )
        self.sent: list[dict] = []
        self.closed = False

    def recv(self, size: int) -> bytes:
        data, self.incoming = self.incoming[:size], self.incoming[size:]
        return data

    def sendall(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            if line.strip():
                self.sent.append(json.loads(line))

    def close(self) -> None:
        self.closed = True


class SpeakRig:
    """A live speak loop with fake engines."""

    def __init__(
        self,
        cfg,
        monkeypatch,
        tts,
        *,
        reference=None,
        margin_ms: int = 200,
        interrupt: threading.Event | None = None,
        capture_active: threading.Event | None = None,
        player_hook=None,
        out=None,
    ) -> None:
        self.players: list[FakePlayer] = []
        self.speech: queue.Queue[SpeechItem] = queue.Queue()
        self.stop = threading.Event()
        self.interrupt = interrupt if interrupt is not None else threading.Event()
        self.idle = threading.Event()
        self.far = threading.Event()
        self.active_turn: list[str | None] = [None]
        self.ledger = RecordingLedger()
        self.reference = reference
        self._trace = getattr(reference, "trace", None)
        self._gate_next = False
        self._player_hook = player_hook

        def make_player(rate: int, device: str = "", *, player: str = "auto", margin_ms: int = 0) -> FakePlayer:
            player = FakePlayer(rate, device, trace=self._trace)
            if self.reference is not None:
                player.observe = lambda: len(self.reference)
            if self._gate_next:
                player.hold = threading.Event()
                self._gate_next = False
            if self._player_hook is not None:
                self._player_hook(player, len(self.players))
            self.players.append(player)
            return player

        monkeypatch.setattr(app, "_open_player", make_player)
        monkeypatch.setattr(app, "_tts", lambda loaded: tts)
        self.idle.set()
        tuning = replace(cfg, audio=replace(cfg.audio, playback_margin_ms=margin_ms))
        self.thread = threading.Thread(
            target=_speak_loop,
            args=(tuning, self.speech, self.stop, self.idle, out),
            kwargs={
                "reference": reference,
                "far_active": self.far,
                "interrupt": self.interrupt,
                "active_turn": self.active_turn,
                "ledger": self.ledger,
                "capture_active": capture_active,
            },
            daemon=True,
        )
        self.thread.start()

    def hold_next_player(self) -> None:
        """The player created for the next sentence blocks until its hold opens."""
        self._gate_next = True

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=WAIT_S)
        for player in self.players:
            if player.hold is not None:
                player.hold.set()


def _speak(cfg, monkeypatch, tts, **kwargs) -> SpeakRig:
    return SpeakRig(cfg, monkeypatch, tts, **kwargs)


# T-AUD-11
def test_a_cancelled_write_stops_after_one_twenty_millisecond_slice():
    slice_samples = write_slice_samples(PLAY_RATE)
    assert slice_samples == PLAY_RATE * SLICE_MS // 1000

    class FakeStdin:
        def __init__(self) -> None:
            self.writes: list[bytes] = []
            self.on_write = None

        def write(self, data: bytes) -> None:
            self.writes.append(data)
            if self.on_write is not None:
                self.on_write()

        def flush(self) -> None:
            pass

        def close(self) -> None:
            pass

    speaker = object.__new__(Speaker)
    speaker._rate = PLAY_RATE
    speaker._process = SimpleNamespace(stdin=FakeStdin())
    sink = speaker._process.stdin

    cancel = threading.Event()
    sink.on_write = cancel.set  # the flag arrives while the first slice is going out
    clip = _samples(0.1, rate=PLAY_RATE)
    requested = len(clip)
    assert requested == slice_samples * 5

    written = speaker.write(clip, cancel=cancel)

    assert written == slice_samples, "exactly one slice may reach the sink"
    assert written < requested
    assert len(sink.writes) == 1

    # Without the flag the whole clip goes out; with the flag already set, nothing does.
    sink.on_write = None
    assert speaker.write(clip) == requested
    already = threading.Event()
    already.set()
    sink.writes.clear()
    assert speaker.write(clip, cancel=already) == 0
    assert sink.writes == []


# T-AUD-12
def test_an_idle_interrupt_is_cleared_and_never_cuts_the_next_sentence(cfg, monkeypatch):
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=0.2))
    try:
        rig.hold_next_player()
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 15))
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())
        first = rig.players[0]

        # The user starts talking while the first sentence is being written.
        rig.interrupt.set()
        assert first.hold is not None
        first.hold.set()

        assert _wait_until(lambda: not rig.interrupt.is_set()), "the speak loop must clear the flag"
        assert first.aborted == 1, "the player must be killed, not drained"

        # An interrupt with nothing queued and nothing playing is cleared as well.
        assert _wait_until(lambda: rig.idle.is_set())
        rig.interrupt.set()
        assert _wait_until(lambda: not rig.interrupt.is_set()), "an idle period must clear the flag too"

        # The next sentence must be spoken in full: the stale flag must not cut it.
        rig.speech.put(SpeechItem("turn-b", "Second sentence.", 16))
        assert _wait_until(lambda: len(rig.players) >= 2 and rig.players[1].writes)
        second = rig.players[1]
        assert len(second.writes[0]) == len(_samples(0.2))
        assert second.aborted == 0
        assert rig.interrupt.is_set() is False
    finally:
        rig.close()


# T-AUD-12
def test_one_interrupt_is_handled_exactly_once(cfg, monkeypatch):
    """The flag has one clearing site, and the cycles after it must not re-handle it."""
    interrupt = CountingEvent()
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=1.0), interrupt=interrupt)
    try:
        rig.hold_next_player()
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 15))
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())
        player = rig.players[0]

        rig.interrupt.set()
        player.hold.set()
        assert _wait_until(lambda: not rig.interrupt.is_set())

        # Several watchdog and queue-timeout cycles pass with the flag clear.
        time.sleep(4 * app.WATCHDOG_TICK_S)
        assert interrupt.clears == 1, "the flag is cleared once per interrupt, not once per cycle"
        assert player.aborted == 1, "the interrupted player is killed once"
        assert rig.ledger.requests == [("turn-a", REPORT_BARGE_IN)]

        # A second interrupt is handled on its own, once.
        rig.interrupt.set()
        assert _wait_until(lambda: not rig.interrupt.is_set())
        assert interrupt.clears == 2
        assert player.aborted == 1, "nothing was playing, so nothing may be killed"
        assert rig.ledger.requests == [("turn-a", REPORT_BARGE_IN)]
    finally:
        rig.close()


# T-AUD-13
@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
def test_a_generator_that_raises_on_close_does_not_kill_the_speaker(cfg, monkeypatch):
    """A failed teardown must cost one sentence, not the whole speak thread."""
    hold = threading.Event()
    tts = StreamingTTS(
        [_samples(0.1, rate=PLAY_RATE), _samples(0.1, rate=PLAY_RATE)],
        hold=hold,
        close_error=subprocess.TimeoutExpired("ffmpeg", 10),
    )
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 15))
        assert _wait_until(lambda: rig.players and rig.players[0].writes)

        rig.interrupt.set()
        hold.set()  # hand over the next chunk so the loop sees the flag

        assert _wait_until(lambda: not rig.interrupt.is_set())
        assert rig.players[0].aborted == 1
        # The teardown runs on its own thread; let it finish and report.
        gc.collect()
        assert rig.thread.is_alive(), "a failed generator teardown must not end the speak thread"

        rig.speech.put(SpeechItem("turn-b", "Second sentence.", 16))
        assert _wait_until(lambda: len(rig.players) >= 2 and rig.players[1].writes), "the next sentence must still play"
        assert rig.thread.is_alive()
    finally:
        rig.close()


@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
def test_closing_a_stream_swallows_a_teardown_failure():
    tts = StreamingTTS(
        [_samples(0.1, rate=PLAY_RATE)], close_error=subprocess.TimeoutExpired("ffmpeg", 10)
    )
    generator = tts.stream("anything")
    next(generator)
    stream: list = [generator]

    app._close_stream(stream)

    assert stream == [None], "the stream must be dropped even when closing it fails"


# T-AUD-16
def test_a_full_queue_drops_the_new_sentences_and_reports_truncation_once(capsys):
    turn = "turn-cap"
    text = "One. Two. Three. Four."
    events = [
        {"type": "turn.start", "turn_id": turn},
        {"type": "assistant.delta", "turn_id": turn, "text": "One. "},
        {"type": "assistant.delta", "turn_id": turn, "text": "Two. "},
        {"type": "assistant.delta", "turn_id": turn, "text": "Three. "},
        {"type": "assistant.delta", "turn_id": turn, "text": "Four."},
        {"type": "assistant.end", "turn_id": turn, "display_text": text},
    ]
    connection = FakeConnection(events)
    speech: queue.Queue[SpeechItem] = queue.Queue(maxsize=2)
    ledger = PlaybackLedger()

    _read_events(connection, speech, threading.Event(), threading.Event(), ledger, [None])

    queued = []
    while not speech.empty():
        queued.append(speech.get_nowait())
    assert [item.text for item in queued] == ["One.", " Two."], "the newest sentences are the ones dropped"
    assert [item.cum_chars for item in queued] == [4, 9]

    err = capsys.readouterr().err
    assert err.count("speech queue is full") == 1, "the warning is printed once, not per dropped sentence"

    now = time.monotonic()
    assert ledger.take_ready(now=now, drained=False) == [], "the report waits for this turn's playback to drain"
    ready = ledger.take_ready(now=now, drained=True)
    assert [(report.turn_id, report.reason) for report in ready] == [(turn, REPORT_TRUNCATED)]
    assert ready[0].heard_chars == 0, "nothing had played, so nothing may be reported as heard"
    assert ledger.take_ready(now=now, drained=True) == [], "one report per turn"


# T-AUD-21
def test_the_watcher_kills_the_player_while_the_speak_thread_synthesizes(cfg, monkeypatch):
    """The only cover for `_SpeakerSlot.mute`: silence must not wait for the synthesizer."""
    hold = threading.Event()
    in_block = threading.Event()

    class PacedTTS(StreamingTTS):
        def stream(self, text: str, *, language: str | None = None, speed: float = 1.0):
            self.streamed.append(text)
            try:
                yield _samples(0.1, rate=PLAY_RATE)
                in_block.set()
                hold.wait(timeout=0.7)  # the decoder takes about a second per clip
                in_block.clear()
                yield _samples(0.1, rate=PLAY_RATE)
            except GeneratorExit:
                return

    tts = PacedTTS([])
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("turn-synth", "A sentence.", 11))
        assert _wait_until(lambda: in_block.is_set()), "the generator must be holding its next chunk"
        player = rig.players[0]

        flagged_at = time.monotonic()
        rig.interrupt.set()

        assert _wait_until(lambda: player.aborted >= 1, timeout=0.5)
        assert player.abort_at is not None
        assert player.abort_at - flagged_at < REACTION_BUDGET_S
        assert in_block.is_set(), "the kill must happen while the synthesizer is still blocked"

        # Let the speak thread reach the handler: it must find nothing left to kill.
        hold.set()
        assert _wait_until(lambda: not rig.interrupt.is_set())
        assert player.aborted == 1, "the watcher and the interrupt handler must not both kill it"
    finally:
        hold.set()
        rig.close()


# T-AUD-21
def test_a_cut_while_the_last_sentence_is_still_buffered_is_reported(cfg, monkeypatch):
    turn = "turn-tail"
    text = "This sentence is still coming out of the speaker."
    events = [
        {"type": "turn.start", "turn_id": turn},
        {"type": "assistant.delta", "turn_id": turn, "text": text},
        {"type": "assistant.end", "turn_id": turn, "display_text": text},
        {"type": "turn.end", "turn_id": turn, "reason": "complete"},
    ]
    connection = FakeConnection(events)
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=1.0))
    try:
        _read_events(connection, rig.speech, rig.stop, threading.Event(), rig.ledger, rig.active_turn)
        assert _wait_until(lambda: rig.players and rig.players[0].writes)
        player = rig.players[0]

        # The queue is empty and the clip is still playing from the player's buffer.
        assert rig.speech.empty()
        assert rig.far.is_set()
        assert _emit_frames(connection, rig.ledger, rig.idle, frames=3) == [], "nothing to report yet"
        rig.interrupt.set()

        assert _wait_until(lambda: player.aborted >= 1), "the watcher must kill the player"
        assert _wait_until(lambda: not rig.far.is_set()), "the gate opens with the cut"
        assert _wait_until(lambda: rig.ledger.requests == [(turn, REPORT_BARGE_IN)])
        assert player.aborted == 1, "the watcher and the interrupt handler must not both kill it"

        _emit_reports(connection, rig.ledger, rig.idle)
        reports = [message for message in connection.sent if message["type"] == "speech.report"]
        assert reports, "an empty queue must not lose the cut report"
        assert reports[-1]["turn_id"] == turn
        assert reports[-1]["reason"] == REPORT_BARGE_IN
        assert reports[-1]["heard_chars"] == 0, "the sentence was cut, so none of it was heard"
    finally:
        rig.close()


# T-AUD-22
def test_a_report_turn_cut_while_still_audible_has_a_non_zero_cut_point(cfg, monkeypatch):
    turn = "turn-report"
    text = "The lookup finished and the answer is forty two."
    events = [
        {"type": "turn.start", "turn_id": turn, "kind": "report"},
        {"type": "job.report", "turn_id": turn, "text": text},
        {"type": "assistant.end", "turn_id": turn, "display_text": text},
        {"type": "turn.end", "turn_id": turn, "reason": "complete"},
    ]
    connection = FakeConnection(events)
    # A real device buffers about two seconds; the long margin keeps the clip
    # audible for the whole test instead of racing its own deadline.
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=0.05), margin_ms=1500)
    try:
        _read_events(connection, rig.speech, rig.stop, threading.Event(), rig.ledger, rig.active_turn)
        assert _wait_until(lambda: rig.players and rig.players[0].writes)

        # A report turn is one item, so its only cut point is its own end; the cut
        # lands in the buffered tail, while it is still audible.
        assert _wait_until(lambda: rig.ledger.drained(turn, now=time.monotonic()))
        assert rig.far.is_set()
        # One-shot on purpose: with the real 32 ms cadence the finished turn is
        # forgotten before the cut arrives, which is the defect in
        # `test_a_cut_after_the_last_sentence_played_keeps_the_whole_cut_point`.
        rig.interrupt.set()
        assert _wait_until(lambda: not rig.interrupt.is_set())

        _emit_reports(connection, rig.ledger, rig.idle)
        reports = [message for message in connection.sent if message["type"] == "speech.report"]
        assert reports and reports[-1]["turn_id"] == turn
        assert reports[-1]["reason"] == REPORT_BARGE_IN
        assert reports[-1]["heard_chars"] == len(text)
        assert reports[-1]["heard_chars"] > 0, "a cut report turn must not look unspoken"
    finally:
        rig.close()


# T-AUD-23
def test_a_missing_delta_suppresses_the_report_and_warns(capsys):
    turn = "turn-gap"
    events = [
        {"type": "turn.start", "turn_id": turn},
        {"type": "assistant.delta", "turn_id": turn, "text": "The answer starts here. "},
        {"type": "assistant.end", "turn_id": turn, "display_text": "A completely different answer."},
    ]
    connection = FakeConnection(events)
    ledger = PlaybackLedger()
    idle = threading.Event()
    idle.set()

    _read_events(connection, queue.Queue(), threading.Event(), threading.Event(), ledger, [None])

    assert "is not a prefix of display_text" in capsys.readouterr().err
    ledger.request(turn, REPORT_BARGE_IN)
    assert ledger.take_ready(now=time.monotonic(), drained=True) == []
    _emit_reports(connection, ledger, idle)
    assert [message for message in connection.sent if message["type"] == "speech.report"] == []


# T-AUD-24
def test_the_streaming_path_pushes_the_reference_before_each_chunk_is_written(cfg, monkeypatch):
    trace = Trace()
    reference = RecordingReference(RATE, trace=trace)
    chunk_samples = PLAY_RATE // 10
    chunks = [[0.2] * chunk_samples for _ in range(3)]
    rig = _speak(cfg, monkeypatch, StreamingTTS(chunks), reference=reference)
    try:
        rig.speech.put(SpeechItem("turn-stream", "A streamed sentence.", 19))
        assert _wait_until(lambda: rig.players and len(rig.players[0].writes) == len(chunks))

        assert trace.events == [("push", 0), ("write", 0), ("push", 1), ("write", 1), ("push", 2), ("write", 2)]
        assert [len(pushed) for pushed in reference.pushed] == [chunk_samples] * len(chunks)
        # At each write the reference already held that chunk: never silent while synthesizing.
        per_chunk = chunk_samples * RATE // PLAY_RATE
        assert rig.players[0].reference_lengths == [per_chunk * (index + 1) for index in range(len(chunks))]

        # The buffer holds the whole clip's reference by the end.
        assert len(reference) == per_chunk * len(chunks)
        assert set(reference.read(1)) == {0.2}
    finally:
        rig.close()


# T-AUD-18
def test_the_reference_is_cleared_when_playback_drains(cfg, monkeypatch):
    turn = "turn-drain"
    reference = ReferenceBuffer(RATE)
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=0.05), reference=reference, margin_ms=0)
    try:
        rig.speech.put(SpeechItem(turn, "Short sentence.", 15))
        assert _wait_until(lambda: len(reference) > 0), "the clip's reference is pushed before the write"
        assert _wait_until(lambda: len(reference) == 0), "the next answer must not hear this one's tail"
        assert rig.ledger.drained(turn, now=time.monotonic()), "the clear comes from the drain, not a cut"
    finally:
        rig.close()


# T-AUD-09
def test_a_clip_queued_while_the_far_flag_is_read_is_not_cleared_by_the_tick():
    """The gate's deadline and flag are one state: no read may open it mid-clip.

    The capture thread reads the far-active flag, and the next answer's clip is
    queued from inside that read. Tearing the deadline from the flag used to let
    `tick()` clear the microphone open on the clip that had just been queued.
    """

    class MarkingEvent(threading.Event):
        def __init__(self) -> None:
            super().__init__()
            self.on_read = None

        def is_set(self) -> bool:
            callback, self.on_read = self.on_read, None
            if callback is not None:
                callback()
            return super().is_set()

    event = MarkingEvent()
    gate = PlaybackGate(event, margin_s=0.0)
    event.on_read = lambda: gate.mark(0.5)
    gate.mark(0.0)  # a zero-length clip: over as soon as it is queued

    closed = gate.tick()

    assert closed, "the zero-length clip had played"
    assert gate.pending_s == 0.0, "the gate opened while a clip was queued during the tick"

    # The capture thread's read queues a clip; the gate must stay closed for it.
    event.on_read = lambda: gate.mark(0.5)
    event.is_set()
    assert gate.tick() is False
    assert gate.active
    assert gate.pending_s > 0


# ERR-AUD-003
def test_a_dead_player_is_dropped_and_the_next_sentence_reopens_it(cfg, monkeypatch, capsys):
    rig = _speak(
        cfg,
        monkeypatch,
        FakeTTS(seconds=0.1),
        player_hook=lambda player, index: setattr(player, "dead", index == 0),
    )
    try:
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 13))
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())
        assert _wait_until(lambda: rig.idle.is_set()), "a sentence that never played must still open the mic"

        err = capsys.readouterr().err
        assert err.count("ERR-AUD-003") == 1, "one warning per failed sentence"

        rig.speech.put(SpeechItem("turn-b", "Second sentence.", 14))
        assert _wait_until(lambda: len(rig.players) == 2 and rig.players[1].writes)
        assert rig.players[1].writes, "the next sentence must be audible"
        assert rig.players[0].aborted == 1, "the dead player is stopped, not reused"
        assert capsys.readouterr().err.count("ERR-AUD-003") == 0
    finally:
        rig.close()


# ERR-AUD-003
def test_a_dead_streaming_player_is_dropped_and_reported_once(cfg, monkeypatch, capsys):
    chunks = [[0.1] * (PLAY_RATE // 20) for _ in range(3)]
    rig = _speak(
        cfg,
        monkeypatch,
        StreamingTTS(chunks),
        player_hook=lambda player, index: setattr(player, "dead", index == 0),
    )
    try:
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 13))
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())
        assert _wait_until(lambda: rig.idle.is_set())
        assert capsys.readouterr().err.count("ERR-AUD-003") == 1

        rig.speech.put(SpeechItem("turn-b", "Second sentence.", 14))
        assert _wait_until(lambda: len(rig.players) == 2 and rig.players[1].writes)
        assert capsys.readouterr().err.count("ERR-AUD-003") == 0
    finally:
        rig.close()


# T-AUD-13 / T-AUD-21
def test_the_interrupt_path_does_not_wait_for_the_teardown(cfg, monkeypatch, capsys):
    hold = threading.Event()
    tts = BlockingTTS(
        [_samples(0.1, rate=PLAY_RATE), _samples(0.1, rate=PLAY_RATE)], hold=hold
    )
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 15))
        assert _wait_until(lambda: rig.players and rig.players[0].writes)
        # A second and third sentence wait behind the cut, so draining is observable.
        rig.speech.put(SpeechItem("turn-b", "Second sentence.", 16))
        rig.speech.put(SpeechItem("turn-c", "Third sentence.", 17))

        rig.interrupt.set()
        hold.set()

        assert _wait_until(lambda: not rig.interrupt.is_set()), "the interrupt path must return"
        assert tts.blocking.is_set(), "the generator's teardown must be running"
        assert not tts.finished.is_set(), "and it must still be in progress"

        # Everything the interrupt path owns is already settled.
        assert not rig.far.is_set(), "gate released"
        assert rig.idle.is_set(), "idle set"
        assert ("turn-a", REPORT_BARGE_IN) in rig.ledger.requests, "cut point recorded"
        assert rig.speech.empty(), "queue drained"
        assert rig.players[0].aborted == 1

        # And the speak thread is free: the next sentence starts while the old
        # generator is still tearing down.
        rig.speech.put(SpeechItem("turn-d", "The next sentence.", 18))
        assert _wait_until(lambda: len(rig.players) >= 2 and rig.players[1].writes), (
            "the teardown must not hold up the next sentence"
        )
        assert not tts.finished.is_set(), "the teardown was still running"

        tts.release.set()
        assert _wait_until(lambda: tts.finished.is_set())
        assert _stderr_contains(capsys, "closing the tts stream raised TimeoutExpired"), (
            "a teardown failure is logged, not raised"
        )
    finally:
        tts.release.set()
        rig.close()


# T-AUD-12
def test_a_barge_in_during_an_ack_belongs_to_the_narrating_turn(cfg, monkeypatch):
    """The streaming path: `playing_turn` follows every item, not just display ones."""
    hold = threading.Event()
    chunk = _samples(0.1, rate=PLAY_RATE)

    class AckPacedTTS(StreamingTTS):
        def stream(self, text: str, *, language: str | None = None, speed: float = 1.0):
            self.streamed.append(text)
            try:
                for index, piece in enumerate(self.chunks):
                    if index and "look" in text:
                        hold.wait(timeout=WAIT_S)
                    yield piece
            except GeneratorExit:
                return

    tts = AckPacedTTS([chunk, chunk])
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("turn-answer", "The answer.", 11))
        assert _wait_until(lambda: rig.players and len(rig.players[0].writes) == 2)
        player = rig.players[0]

        # The ack for another turn is cut while its second chunk is synthesized.
        rig.speech.put(SpeechItem("turn-ack", "I will look that up.", None))
        assert _wait_until(lambda: len(player.writes) == 3), "the ack's first chunk must reach the player"
        rig.interrupt.set()
        hold.set()

        assert _wait_until(lambda: not rig.interrupt.is_set())
        assert rig.ledger.requests == [("turn-ack", REPORT_BARGE_IN)], "the cut belongs to the turn being narrated"
    finally:
        hold.set()
        rig.close()


# T-AUD-12
def test_a_barge_in_during_the_first_ack_is_still_reported(cfg, monkeypatch):
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=0.2))
    try:
        rig.hold_next_player()
        rig.speech.put(SpeechItem("turn-ack", "I will look that up.", None))
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())
        ack = rig.players[0]
        rig.interrupt.set()
        ack.hold.set()

        assert _wait_until(lambda: not rig.interrupt.is_set())
        assert rig.ledger.requests == [("turn-ack", REPORT_BARGE_IN)], "an ack cut must not be lost"
    finally:
        rig.close()


# T-AUD-12
def test_a_repeated_interrupt_with_nothing_playing_is_inert():
    """Once an interrupt has been handled, a repeat changes no observable state."""
    ledger = RecordingLedger()
    speech: queue.Queue[SpeechItem] = queue.Queue()
    idle = threading.Event()
    gate = PlaybackGate(threading.Event(), margin_s=0.0)
    interrupt = CountingEvent()
    stages = app._StageQueues(speech, idle)

    def pass_once() -> None:
        interrupt.set()
        _handle_interrupt(
            speaker=None,
            gate=gate,
            stages=stages,
            interrupt=interrupt,
            ledger=ledger,
            turn_id=None,
        )

    pass_once()
    assert interrupt.clears == 1, "one interrupt run clears the flag once"
    assert not interrupt.is_set()
    assert idle.is_set()
    assert ledger.requests == []

    pass_once()

    assert interrupt.clears == 2, "each run clears it, and only its own run's"
    assert not interrupt.is_set()
    assert ledger.requests == [], "nothing was playing, so no cut point may be invented"
    assert ledger.take_ready(now=time.monotonic(), drained=True) == []
    assert speech.empty()
    assert idle.is_set()


def _emit_frames(connection: FakeConnection, ledger, idle, *, frames: int = 5) -> list[dict]:
    """The capture loop calls `_emit_reports` once per 32 ms frame.

    Repeated calls are what the regression needed: a frame that arrives between
    `assistant.end` and the first recording must not drop the turn.
    """
    start = len(connection.sent)
    for _ in range(frames):
        _emit_reports(connection, ledger, idle)
    return [message for message in connection.sent[start:] if message.get("type") == "speech.report"]


# T-AUD-27
def test_a_report_turn_cut_before_it_reaches_the_player_still_reports_once(cfg, monkeypatch):
    """A report turn is one item: `assistant.end` lands seconds before its audio."""
    turn = "turn-report-latency"
    text = "The lookup finished and the answer is forty two."
    events = [
        {"type": "turn.start", "turn_id": turn, "kind": "report"},
        {"type": "job.report", "turn_id": turn, "text": text},
        {"type": "assistant.end", "turn_id": turn, "display_text": text},
        {"type": "turn.end", "turn_id": turn, "reason": "complete"},
    ]
    connection = FakeConnection(events)
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=1.0))
    try:
        rig.hold_next_player()  # synthesis latency: the clip has not reached the player yet
        _read_events(connection, rig.speech, rig.stop, threading.Event(), rig.ledger, rig.active_turn)
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())

        # Frames keep arriving while the report is still being synthesized.
        assert _emit_frames(connection, rig.ledger, rig.idle, frames=5) == []

        rig.interrupt.set()
        player = rig.players[0]
        player.hold.set()
        assert _wait_until(lambda: rig.ledger.requests == [(turn, REPORT_BARGE_IN)])

        reports = _emit_frames(connection, rig.ledger, rig.idle, frames=5)
        assert len(reports) == 1, "the cut report turn must still be reported"
        assert reports[0]["turn_id"] == turn
        assert reports[0]["reason"] == REPORT_BARGE_IN
        assert reports[0]["heard_chars"] == 0, "nothing of the report had played"

        assert _emit_frames(connection, rig.ledger, rig.idle, frames=5) == [], "one report per turn"
    finally:
        rig.close()


# T-AUD-27
def test_a_single_sentence_answer_cut_before_its_first_recording_still_reports_once(cfg, monkeypatch):
    turn = "turn-answer-latency"
    text = "The answer is forty two."
    events = [
        {"type": "turn.start", "turn_id": turn},
        {"type": "assistant.delta", "turn_id": turn, "text": text},
        {"type": "assistant.end", "turn_id": turn, "display_text": text},
        {"type": "turn.end", "turn_id": turn, "reason": "complete"},
    ]
    connection = FakeConnection(events)
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=1.0))
    try:
        rig.hold_next_player()
        _read_events(connection, rig.speech, rig.stop, threading.Event(), rig.ledger, rig.active_turn)
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())
        assert _emit_frames(connection, rig.ledger, rig.idle, frames=5) == []

        rig.interrupt.set()
        player = rig.players[0]
        player.hold.set()
        assert _wait_until(lambda: rig.ledger.requests == [(turn, REPORT_BARGE_IN)])

        reports = _emit_frames(connection, rig.ledger, rig.idle, frames=5)
        assert len(reports) == 1, "a cut answer with no recording must still be reported"
        assert reports[0]["turn_id"] == turn
        assert reports[0]["heard_chars"] == 0
    finally:
        rig.close()


# T-AUD-29
def test_a_report_for_a_turn_that_never_went_in_flight_is_dropped(capsys, monkeypatch):
    monkeypatch.setattr(app, "DEBUG", True)
    ledger = RecordingLedger()
    idle = threading.Event()
    idle.set()
    connection = FakeConnection()

    ledger.request("never-in-flight", REPORT_BARGE_IN)

    assert "never-in-flight" not in ledger._turns, "an unknown turn must not be tracked"
    assert "speech.report dropped" in capsys.readouterr().err
    assert ledger.take_ready(now=time.monotonic(), drained=True) == []
    assert _emit_frames(connection, ledger, idle, frames=3) == []


# T-AUD-29
def test_a_narration_only_turn_in_flight_is_accepted(cfg, monkeypatch):
    """An ack plays before `assistant.end`; its cut must wait for trust, then go."""
    turn = "turn-ack-live"
    text = "I will look that up."
    connection = FakeConnection(
        [
            {"type": "turn.start", "turn_id": turn},
            {"type": "narration", "turn_id": turn, "text": text, "speakable": True},
        ]
    )
    rig = _speak(cfg, monkeypatch, FakeTTS(seconds=1.0))
    try:
        rig.hold_next_player()
        _read_events(connection, rig.speech, rig.stop, threading.Event(), rig.ledger, rig.active_turn)
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())

        rig.interrupt.set()
        player = rig.players[0]
        player.hold.set()
        assert _wait_until(lambda: rig.ledger.requests == [(turn, REPORT_BARGE_IN)])

        # No `assistant.end` yet: the report must wait rather than be dropped.
        assert _emit_frames(connection, rig.ledger, rig.idle, frames=3) == []

        connection.incoming = (
            json.dumps({"type": "assistant.end", "turn_id": turn, "display_text": ""}).encode() + b"\n"
        )
        _read_events(connection, rig.speech, rig.stop, threading.Event(), rig.ledger, rig.active_turn)

        reports = _emit_frames(connection, rig.ledger, rig.idle, frames=3)
        assert len(reports) == 1
        assert reports[0]["turn_id"] == turn
        assert reports[0]["reason"] == REPORT_BARGE_IN
        assert reports[0]["heard_chars"] == 0, "narration never advances the cut point"
    finally:
        rig.close()


class _RecordingSink:
    """Stands in for the player's stdin: counts writes, never blocks."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, data: bytes) -> int:
        self.chunks.append(data)
        return len(data)

    def flush(self) -> None:
        pass


def test_pausing_the_writer_stops_between_slices_and_resumes_without_repeating():
    from mind.audio.player import write_slice_samples, write_slices

    rate = 16000
    step = write_slice_samples(rate)
    samples = [0.1] * (step * 3)
    sink = _RecordingSink()
    pause = threading.Event()
    pause.set()
    result: list[int] = []

    writer = threading.Thread(
        target=lambda: result.append(write_slices(sink, samples, rate, pause=pause)), daemon=True
    )
    writer.start()
    time.sleep(0.05)
    assert sink.chunks == [], "nothing is written while paused"

    pause.clear()
    writer.join(timeout=2)
    assert result == [len(samples)]
    # Three slices, each written once: a resume continues at the next slice.
    assert len(sink.chunks) == 3


def test_a_committed_interrupt_wins_over_a_pause():
    from mind.audio.player import write_slices

    sink = _RecordingSink()
    pause = threading.Event()
    cancel = threading.Event()
    pause.set()
    cancel.set()
    assert write_slices(sink, [0.1] * 2000, 16000, cancel=cancel, pause=pause) == 0
    assert sink.chunks == []


def test_a_kernel_that_will_not_shrink_the_pipe_still_plays(monkeypatch, caplog):
    from mind.audio import player_alsa

    def refuse(*args):
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(player_alsa.fcntl, "fcntl", refuse)
    with caplog.at_level("WARNING"):
        player_alsa._cap_pipe(SimpleNamespace(fileno=lambda: 0))
    assert "could not cap the playback pipe" in caplog.text
    player_alsa._cap_pipe(None)  # no player, no warning, no crash


def test_a_held_gate_keeps_the_microphone_closed_until_it_resumes():
    far_active = threading.Event()
    gate = PlaybackGate(far_active, margin_s=0.0)
    gate.mark(0.0)  # due immediately
    gate.hold()
    assert gate.tick() is False, "a paused player is not playing the queue"
    assert far_active.is_set()

    gate.resume()
    assert gate.tick() is True
    assert not far_active.is_set()


# --- ADR-0017: the rest of a cut turn is silent ---------------------------------


class ScriptedConnection:
    """A fake daemon connection whose steps the test chooses: bytes, then EOF.

    A callable step runs when the reader asks for the next chunk, so a test can
    put a cut, or an event that only exists after the cut, in the middle of the
    stream: everything returned before it has already been handled.
    `FakeConnection` cannot do that — it replays one blob and then EOF, which is
    exactly the ordering a late `assistant.delta` does not have.
    """

    def __init__(self) -> None:
        self.steps: list = []
        self.sent: list[dict] = []

    def events(self, *events: dict) -> "ScriptedConnection":
        self.steps.append(b"".join(json.dumps(event).encode() + b"\n" for event in events))
        return self

    def then(self, action) -> "ScriptedConnection":
        """Run `action` once the reader has drained everything queued so far."""
        self.steps.append(action)
        return self

    def recv(self, size: int) -> bytes:
        while self.steps:
            step = self.steps.pop(0)
            if callable(step):
                step()
                continue
            if len(step) > size:
                self.steps.insert(0, step[size:])
                return step[:size]
            return step
        return b""

    def sendall(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            if line.strip():
                self.sent.append(json.loads(line))


def _read_scripted(connection: ScriptedConnection, ledger=None, *, cut=None):
    """Run the real reader over `connection`; returns the queue and cut cell."""
    speech: queue.Queue[SpeechItem] = queue.Queue()
    ledger = ledger if ledger is not None else PlaybackLedger()
    cut_turn = cut if cut is not None else [None]
    _read_events(connection, speech, threading.Event(), threading.Event(), ledger, [None], cut_turn)
    return speech, ledger, cut_turn


def _queued(speech: "queue.Queue[SpeechItem]") -> list[SpeechItem]:
    items: list[SpeechItem] = []
    while not speech.empty():
        items.append(speech.get_nowait())
    return items


# T-AUD-63
def test_a_delta_of_the_cut_turn_is_neither_shown_nor_queued(capsys):
    turn = "turn-cut"
    late = "The answer is still being written."
    connection = ScriptedConnection().events(
        {"type": "turn.start", "turn_id": turn},
        {"type": "assistant.delta", "turn_id": turn, "text": late},
    )

    speech, _, cut_turn = _read_scripted(connection, cut=[turn])

    assert _queued(speech) == [], "a sentence after the cut must not be spoken"
    assert capsys.readouterr().out == "", "the terminal must stop at the cut"
    assert cut_turn == [turn], "only turn.end clears the cell"


# T-AUD-64
def test_the_tail_of_the_cut_turn_is_silent_but_its_report_still_goes(capsys):
    turn = "turn-cut"
    heard_before_cut = len("First sentence. ")
    ledger = PlaybackLedger()
    # One sentence had already played when the user cut in: that is the cut point.
    ledger.record(turn, cum_chars=heard_before_cut, end_monotonic=time.monotonic() - 1.0)
    # `_handle_interrupt()` requests it at the commit, before any late event.
    ledger.request(turn, REPORT_BARGE_IN)
    connection = ScriptedConnection().events(
        {"type": "assistant.delta", "turn_id": turn, "text": "The tail is"},
        {"type": "assistant.end", "turn_id": turn, "display_text": "The tail is still arriving."},
    )

    speech, ledger, _ = _read_scripted(connection, ledger, cut=[turn])

    assert _queued(speech) == [], "the rest of the sentence must not be spoken"
    assert capsys.readouterr().out == "", "the rest of the sentence must not be shown"
    # `assistant.end` still resolved the prefix check, so the cut point may be sent.
    ready = ledger.take_ready(now=time.monotonic(), drained=True)
    assert [(report.turn_id, report.reason, report.heard_chars) for report in ready] == [
        (turn, REPORT_BARGE_IN, heard_before_cut)
    ]


# T-AUD-65
def test_the_cut_turns_turn_end_clears_the_cell_before_the_next_answer(capsys):
    old, new = "turn-cut", "turn-next"
    connection = (
        ScriptedConnection()
        .events(
            {"type": "turn.start", "turn_id": old},
            {"type": "assistant.delta", "turn_id": old, "text": "The old answer's tail."},
            {"type": "assistant.end", "turn_id": old, "display_text": "The old answer's tail."},
            {"type": "turn.end", "turn_id": old, "reason": "cancelled"},
        )
        .events(
            {"type": "turn.start", "turn_id": new},
            {"type": "assistant.delta", "turn_id": new, "text": "The new answer."},
            {"type": "assistant.end", "turn_id": new, "display_text": "The new answer."},
        )
    )

    speech, _, cut_turn = _read_scripted(connection, cut=[old])

    assert [(item.turn_id, item.text) for item in _queued(speech)] == [(new, "The new answer.")]
    assert cut_turn == [None], "the cell must not outlive the turn it names"
    assert "The old answer" not in capsys.readouterr().out


# T-AUD-66
def test_two_cuts_in_sequence_never_bring_the_first_turn_back(capsys):
    first, second = "turn-one", "turn-two"
    cut_turn = [None]

    def cut(turn: str):
        return lambda: cut_turn.__setitem__(0, turn)

    connection = (
        ScriptedConnection()
        # The first sentence played before the user cut in.
        .events(
            {"type": "turn.start", "turn_id": first},
            {"type": "assistant.delta", "turn_id": first, "text": "One before."},
        )
        .then(cut(first))
        # The rest of the first turn arrives after the commit, and is silent.
        .events(
            {"type": "assistant.delta", "turn_id": first, "text": " one late tail"},
            {"type": "assistant.end", "turn_id": first, "display_text": "One before. one late tail."},
            {"type": "turn.end", "turn_id": first, "reason": "cancelled"},
        )
        .events(
            {"type": "turn.start", "turn_id": second},
            {"type": "assistant.delta", "turn_id": second, "text": "Two before."},
        )
        .then(cut(second))
        .events(
            {"type": "assistant.delta", "turn_id": second, "text": " two late tail"},
            {"type": "assistant.end", "turn_id": second, "display_text": "Two before. two late tail."},
            {"type": "turn.end", "turn_id": second, "reason": "cancelled"},
        )
    )

    speech, _, cut_turn = _read_scripted(connection, cut=cut_turn)

    queued = _queued(speech)
    assert [(item.turn_id, item.text) for item in queued] == [
        (first, "One before."),
        (second, "Two before."),
    ], "each turn keeps only the sentences that played before its cut"
    out = capsys.readouterr().out
    assert "late tail" not in out, "the first turn must not come back after the second"
    assert cut_turn == [None]


# T-AUD-71
def test_a_narration_for_the_cut_turn_is_dropped_and_progress_still_speaks(capsys):
    turn = "turn-cut"
    ack, progress = "Reading that file.", "Still looking."
    connection = ScriptedConnection().events(
        {"type": "narration", "turn_id": turn, "text": ack, "speakable": True},
        {"type": "narration", "turn_id": None, "text": progress, "speakable": True},
    )

    speech, _, _ = _read_scripted(connection, cut=[turn])

    assert [(item.turn_id, item.text) for item in _queued(speech)] == [(None, progress)]
    out = capsys.readouterr().out
    assert ack not in out, "an ack for the cut turn must not be shown"
    assert progress in out, "progress belongs to no turn and is unaffected"


def test_a_sentence_that_breaks_the_sanitizer_does_not_kill_the_thread(cfg, monkeypatch):
    tts = FakeTTS(seconds=0.05)
    rig = _speak(cfg, monkeypatch, tts)
    original = app.sanitize_with_truncation
    calls = {"n": 0}

    def flaky(text, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise IndexError("list index out of range")
        return original(text, **kwargs)

    monkeypatch.setattr(app, "sanitize_with_truncation", flaky)
    try:
        rig.speech.put(SpeechItem("t1", "first sentence", 14))
        rig.speech.put(SpeechItem("t1", "second sentence", 29))
        assert _wait_until(lambda: "second sentence" in tts.synthesized), tts.synthesized
        assert "first sentence" not in tts.synthesized
        assert rig.thread.is_alive(), "a bad sentence must not end the speak thread"
    finally:
        rig.close()


# --- the cut cell and the reader's other events ---------------------------------


# T-AUD-81
def test_a_job_report_for_the_cut_turn_is_silent(capsys):
    """The guard is defensive: a correct core emits `job.report` only for report turns."""
    cut, other = "turn-cut", "turn-other"
    connection = ScriptedConnection().events(
        {"type": "job.report", "turn_id": cut, "text": "A report nobody may hear."},
        {"type": "job.report", "turn_id": other, "text": "Another turn's report."},
    )

    speech, _, _ = _read_scripted(connection, cut=[cut])

    assert [(item.turn_id, item.text) for item in _queued(speech)] == [
        (other, "Another turn's report.")
    ]
    out = capsys.readouterr().out
    assert "A report nobody may hear." not in out
    assert "Another turn's report." in out


# T-AUD-82
def test_only_the_cut_turns_own_turn_end_clears_the_cut_cell(capsys):
    cut, other = "turn-cut", "turn-other"
    cell = [cut]
    snapshots: list[str | None] = []

    connection = (
        ScriptedConnection()
        .events(
            {"type": "turn.start", "turn_id": other},
            {"type": "assistant.delta", "turn_id": other, "text": "Other."},
            {"type": "assistant.end", "turn_id": other, "display_text": "Other."},
            {"type": "turn.end", "turn_id": other, "reason": "complete"},
        )
        # Snapshot after the other turn's end: the cut cell must still name the cut turn.
        .then(lambda: snapshots.append(cell[0]))
        .events(
            {"type": "assistant.delta", "turn_id": cut, "text": "Late cut tail."},
            {"type": "turn.end", "turn_id": cut, "reason": "cancelled"},
        )
    )

    speech, _, cut_turn = _read_scripted(connection, cut=cell)

    assert snapshots == [cut], "another turn's turn.end must not reopen the cut turn"
    assert [(item.turn_id, item.text) for item in _queued(speech)] == [(other, "Other.")]
    assert "Late cut tail" not in capsys.readouterr().out
    assert cut_turn == [None], "the cut turn's own turn.end still clears the cell"


# T-AUD-83
def test_a_muted_tail_closes_the_answer_line_the_cut_left_open(cfg, monkeypatch):
    from mind.audio.display import Display

    buffer = io.StringIO()
    display = Display(stream=buffer)
    monkeypatch.setattr(app, "terminal", display)

    turn = "turn-cut"
    cell = [None]
    connection = (
        ScriptedConnection()
        .events(
            {"type": "turn.start", "turn_id": turn},
            {"type": "assistant.delta", "turn_id": turn, "text": "First."},
        )
        .then(lambda: cell.__setitem__(0, turn))
        .events(
            {"type": "assistant.delta", "turn_id": turn, "text": " tail"},
            {"type": "assistant.end", "turn_id": turn, "display_text": "First. tail"},
        )
    )

    speech, _, _ = _read_scripted(connection, cut=cell)

    # The next answer must start on a new line, not at the end of the muted tail.
    display.chunk("next")
    display.end()

    assert buffer.getvalue() == "mind › First.\nnext\n"
    assert [item.text for item in _queued(speech)] == ["First."], "the muted tail never reaches playback"


# T-AUD-84
def test_a_cut_turn_with_no_deltas_is_trusted_from_the_empty_prefix():
    """An empty local text is a prefix of every display_text; the cut point is zero."""
    turn = "turn-cut-empty"
    ledger = PlaybackLedger()
    ledger.begin(turn)  # playback reached the player, so the turn is in flight
    ledger.request(turn, REPORT_BARGE_IN)

    connection = ScriptedConnection().events(
        {"type": "turn.start", "turn_id": turn},
        {"type": "assistant.end", "turn_id": turn, "display_text": "The whole answer was never heard."},
    )

    speech, ledger, _ = _read_scripted(connection, ledger, cut=[turn])

    assert _queued(speech) == []
    ready = ledger.take_ready(now=time.monotonic(), drained=True)
    assert [(report.turn_id, report.reason, report.heard_chars) for report in ready] == [
        (turn, REPORT_BARGE_IN, 0)
    ]


# T-AUD-85
def test_a_sanitizer_failure_after_playback_began_reports_the_hole_once(cfg, monkeypatch):
    tts = FakeTTS(seconds=0.05)
    rig = _speak(cfg, monkeypatch, tts)
    original = app.sanitize_with_truncation

    def flaky(text, **kwargs):
        if text.startswith("bad"):
            raise ValueError("bad sentence")
        return original(text, **kwargs)

    monkeypatch.setattr(app, "sanitize_with_truncation", flaky)
    try:
        good = "One sentence."  # 13 characters
        rig.speech.put(SpeechItem("turn-bad", good, 13))
        rig.speech.put(SpeechItem("turn-bad", "bad one", 20))
        rig.speech.put(SpeechItem("turn-bad", "bad two", 27))
        rig.speech.put(SpeechItem("turn-bad", "bad narration", None))

        assert _wait_until(lambda: rig.speech.empty() and rig.idle.is_set())
        assert rig.thread.is_alive(), "one bad sentence must not end the thread, let alone four"
        assert good in tts.synthesized
        assert not any(text.startswith("bad") for text in tts.synthesized)
        assert len([r for r in rig.ledger.requests if r == ("turn-bad", "truncated")]) == 3, (
            "every dropped item marks its hole, including the narration with no cum_chars"
        )

        assert _wait_until(lambda: rig.ledger.drained("turn-bad", now=time.monotonic()))
        rig.ledger.resolve("turn-bad", trusted=True)
        reports = rig.ledger.take_ready(now=time.monotonic(), drained=True)
        assert [(r.turn_id, r.reason, r.heard_chars) for r in reports] == [
            ("turn-bad", REPORT_TRUNCATED, len(good))
        ], "the hole starts where the first dropped sentence would have"
    finally:
        rig.close()


# T-AUD-86
def test_a_sanitizer_failure_for_every_item_still_drains_and_keeps_the_thread(cfg, monkeypatch):
    tts = FakeTTS(seconds=0.05)
    rig = _speak(cfg, monkeypatch, tts)

    def always_fails(text, **kwargs):
        raise ValueError("bad sentence")

    monkeypatch.setattr(app, "sanitize_with_truncation", always_fails)
    try:
        rig.speech.put(SpeechItem("turn-all-bad", "bad one", 7))
        rig.speech.put(SpeechItem("turn-all-bad", "bad two", 14))

        assert _wait_until(lambda: rig.speech.empty() and rig.idle.is_set()), "the queue must drain"
        assert rig.thread.is_alive(), "the whole voice must survive every sentence failing"
        assert tts.synthesized == ["ok"], "nothing past the warm-up may be synthesized"
    finally:
        rig.close()


# T-AUD-87
def test_the_gate_timeline_can_be_frozen_and_resumed_with_an_injected_clock():
    clock = [100.0]
    far_active = threading.Event()
    gate = PlaybackGate(far_active, margin_s=0.2, now=lambda: clock[0])

    assert gate.mark(1.0) == 101.0
    clock[0] = 101.1
    assert gate.tick() is False, "the margin has not elapsed"
    clock[0] = 101.2
    assert gate.tick() is True, "the deadline plus the margin opens the microphone"

    # A paused player does not advance its own timeline.
    assert gate.mark(2.0) == 103.2
    clock[0] = 102.0
    gate.hold()
    clock[0] = 110.0
    assert gate.pending_s == pytest.approx(1.2), "the queue stops draining at the hold"
    assert gate.tick() is False

    gate.resume()
    assert gate.pending_s == pytest.approx(1.2), "resume shifts the deadline by the held time"
    clock[0] = 111.2
    assert gate.tick() is False
    clock[0] = 111.4
    assert gate.tick() is True
