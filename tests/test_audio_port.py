"""The playback port's contract (ADR-0023, REQ-VOICE-027).

Both backends run the same cases: miniaudio through its queue and generator with
a fake device, the ALSA adapter through a fake `aplay` process. No sound card is
opened. The app-level cases reuse the speak-loop rig: a short write is not a dead
device, `error` is.
"""

from __future__ import annotations

import queue
import threading
import time

from mind.audio import app, player_alsa, player_miniaudio
from mind.audio.app import PlaybackGate, PlaybackLedger, SpeechItem
from mind.audio.capture import FrameBridge
from mind.audio.player import BYTES_PER_S16_SAMPLE, _encode, write_slice_samples

from test_audio_playback import RATE, FakeTTS, SpeakRig, StreamingTTS, _samples, _wait_until

PLAY_RATE = 24000
ABORT_BUDGET_S = 0.02
INTERRUPT_BUDGET_S = 0.2
FULL_SCALE = 0.1
CLOSE_SLACK_S = 0.05


class _FakePlaybackDevice:
    """Stands in for `miniaudio.PlaybackDevice`: it only pulls when asked."""

    def __init__(self) -> None:
        self.running = False
        self.stopped = False
        self.closed = 0
        self.generator = None

    def start(self, generator) -> None:
        self.generator = generator
        self.running = True

    def stop(self) -> None:
        self.running = False
        self.stopped = True

    def close(self) -> None:
        self.running = False
        self.closed += 1


def _headless_speaker(monkeypatch, rate: int = PLAY_RATE) -> tuple[player_miniaudio.Speaker, _FakePlaybackDevice]:
    device = _FakePlaybackDevice()

    def fake_open(rate_: int, device_: str):
        return device

    monkeypatch.setattr(player_miniaudio, "_open_playback", fake_open)
    speaker = player_miniaudio.Speaker(rate, margin_ms=0)
    return speaker, device


def _queued_bytes(speaker: player_miniaudio.Speaker) -> bytes:
    """Everything the generator hands the device, in order."""
    collected = []
    slice_samples = write_slice_samples(speaker.rate)
    while not speaker._queue.empty() or speaker._carry:
        collected.append(speaker._device.generator.send(slice_samples))
    return b"".join(collected)


# T-AUD-103
def test_pause_does_not_consume_the_queue(monkeypatch):
    speaker, device = _headless_speaker(monkeypatch)
    try:
        step = write_slice_samples(speaker.rate)
        samples = [FULL_SCALE] * (step * 3)
        pause = threading.Event()
        pause.set()
        accepted: list[int] = []
        writer = threading.Thread(
            target=lambda: accepted.append(speaker.write(samples, pause=pause)), daemon=True
        )
        writer.start()

        assert _wait_until(lambda: speaker._paused), "the writer stands still"
        assert speaker._queue.qsize() == 0, "nothing is queued while paused"
        silence = device.generator.send(step)
        assert silence == speaker._silence, "the device is fed silence, not data"
        assert speaker._queue.qsize() == 0, "the generator did not consume anything"

        pause.clear()
        writer.join(timeout=2)
        assert accepted == [len(samples)]
        assert _queued_bytes(speaker) == _encode(samples), "resume continues at the same sample"
    finally:
        speaker.close(drain=False)


# T-AUD-104 ①
def test_abort_returns_a_blocked_write_and_silences_the_device(monkeypatch):
    speaker, device = _headless_speaker(monkeypatch)
    try:
        step = write_slice_samples(speaker.rate)
        slice_bytes = step * BYTES_PER_S16_SAMPLE
        for _ in range(player_miniaudio.QUEUE_PERIODS):
            speaker._queue.put_nowait(bytes(slice_bytes))
        accepted: list[int] = []
        writer = threading.Thread(
            target=lambda: accepted.append(
                speaker.write([FULL_SCALE] * (step * player_miniaudio.QUEUE_PERIODS + step))
            ),
            daemon=True,
        )
        writer.start()
        assert _wait_until(lambda: writer.is_alive() and speaker._queue.full()), "the writer is blocked"

        started = time.monotonic()
        speaker.abort()
        writer.join(timeout=ABORT_BUDGET_S)
        assert not writer.is_alive(), "abort must unblock the writer"
        assert time.monotonic() - started < ABORT_BUDGET_S
        assert accepted and accepted[0] < step * (player_miniaudio.QUEUE_PERIODS + 1), "a short count, not death"
        assert device.generator.send(step) == speaker._silence
        assert speaker.error is None, "abort is a cut, not a failure"
    finally:
        speaker.close(drain=False)


# T-AUD-104 ②
class _RecordingLedger(PlaybackLedger):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[tuple[str, str]] = []

    def request(self, turn_id: str, reason: str) -> None:
        self.requests.append((turn_id, reason))
        super().request(turn_id, reason)


def test_the_interrupt_path_finishes_within_its_budget(monkeypatch):
    """T-AUD-104: abort unblocks the writer and `_handle_interrupt` is complete in 200 ms."""
    speaker, device = _headless_speaker(monkeypatch)
    idle = threading.Event()
    idle.set()
    stages = app._StageQueues(queue.Queue(), idle)
    interrupt = threading.Event()
    interrupt.set()
    ledger = _RecordingLedger()
    ledger.begin("turn-x")
    ledger.record("turn-x", cum_chars=5, end_monotonic=time.monotonic() - 1.0)
    far_active = threading.Event()
    gate = PlaybackGate(far_active, margin_s=0.0)
    gate.mark(0.1)
    try:
        step = write_slice_samples(speaker.rate)
        for _ in range(player_miniaudio.QUEUE_PERIODS):
            speaker._queue.put_nowait(bytes(step * BYTES_PER_S16_SAMPLE))
        writer = threading.Thread(target=lambda: speaker.write([FULL_SCALE] * (step * 5)), daemon=True)
        writer.start()
        assert _wait_until(lambda: speaker._queue.full())

        started = time.monotonic()
        app._handle_interrupt(
            speaker=speaker,
            gate=gate,
            stages=stages,
            interrupt=interrupt,
            ledger=ledger,
            turn_id="turn-x",
        )
        elapsed = time.monotonic() - started
        writer.join(timeout=ABORT_BUDGET_S)

        assert elapsed < INTERRUPT_BUDGET_S, "the interrupt path has a 200 ms budget"
        assert not writer.is_alive(), "the blocked write returned"
        assert stages.epoch == 1, "the epoch moved exactly once"
        assert gate.active is False, "the gate was released"
        assert ledger.requests == [("turn-x", app.REPORT_BARGE_IN)], "the cut point was frozen once"
        assert interrupt.is_set() is False, "the flag has one clearing site"
        assert device.closed == 1, "the speaker was closed once"
    finally:
        speaker.close(drain=False)


# T-AUD-102
def test_a_short_write_reports_what_was_accepted_and_keeps_the_player(cfg, monkeypatch, capsys):
    asked: list[int] = []
    accepted: list[int] = []

    def half_write(samples, *, cancel=None, pause=None) -> int:
        asked.append(len(samples))
        accepted.append(len(samples) // 2)
        return len(samples) // 2

    rig = _speak_with(
        cfg, monkeypatch, FakeTTS(seconds=0.1), lambda player, index: setattr(player, "write", half_write)
    )
    try:
        rig.speech.put(SpeechItem("turn-a", "Half a sentence.", 16))
        assert _wait_until(lambda: accepted), "the sentence must reach the player"
        assert _wait_until(lambda: rig.idle.is_set())
        assert accepted[0] < asked[0], "the port reports the smaller number"
        assert capsys.readouterr().err.count("ERR-AUD-003") == 0, "a short write is not device loss"
        assert rig.players[0].aborted == 0, "the player must not be discarded"
        assert len(asked) == 1, "the cut sentence is not replayed"

        rig.speech.put(SpeechItem("turn-b", "The next sentence.", 18))
        assert _wait_until(lambda: len(asked) == 2)
        assert len(rig.players) == 1, "the same player serves the next sentence"
    finally:
        rig.close()


# T-AUD-105 ①
def test_a_device_that_reports_an_error_is_dropped_and_reopened(cfg, monkeypatch, capsys):
    called = threading.Event()

    def die_after_accept(player, index):
        if index != 0:
            return

        def write(samples, *, cancel=None, pause=None) -> int:
            player.error = OSError("device lost")
            called.set()
            return len(samples)

        player.write = write

    rig = _speak_with(cfg, monkeypatch, FakeTTS(seconds=0.1), die_after_accept)
    try:
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 13))
        assert _wait_until(lambda: called.is_set()), "the sentence must reach the player"
        assert _wait_until(lambda: rig.idle.is_set())
        err = capsys.readouterr().err
        assert err.count("ERR-AUD-003") == 1, "one warning per lost device"
        assert "device lost" in err, "the warning names the failure"
        assert rig.players[0].aborted == 1, "the dead player is stopped, not reused"

        rig.speech.put(SpeechItem("turn-b", "Second sentence.", 14))
        assert _wait_until(lambda: len(rig.players) == 2 and rig.players[1].writes)
        assert capsys.readouterr().err.count("ERR-AUD-003") == 0
    finally:
        rig.close()


# T-AUD-105 ②
def test_a_single_underrun_is_reported_once_and_keeps_the_player(cfg, monkeypatch, capsys):
    rig = _speak_with(
        cfg,
        monkeypatch,
        FakeTTS(seconds=0.05),
        lambda player, index: setattr(player, "take_underrun", lambda: True),
    )
    try:
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 13))
        assert _wait_until(lambda: rig.players and rig.players[0].writes), "the sentence must play"
        assert _wait_until(lambda: rig.idle.is_set())
        assert capsys.readouterr().err.count("ERR-AUD-009") == 1

        rig.speech.put(SpeechItem("turn-b", "Second sentence.", 14))
        assert _wait_until(lambda: len(rig.players[0].writes) >= 2)
        err = capsys.readouterr().err
        assert err.count("ERR-AUD-009") == 0, "one warning per session is the rule"
        assert err.count("ERR-AUD-003") == 0
        assert len(rig.players) == 1, "an underrun must not discard the player"
    finally:
        rig.close()


# ADR-0023: the slot takes the player out of service, so it owns the close.
def test_mute_aborts_and_closes_the_player_it_takes(cfg, monkeypatch):
    class _Player:
        rate = RATE
        error = None

        def __init__(self) -> None:
            self.aborted = 0
            self.closed = 0

        def abort(self) -> None:
            self.aborted += 1

        def close(self, drain: bool = True) -> None:
            self.closed += 1

        def take_underrun(self) -> bool:
            return False

    player = _Player()
    monkeypatch.setattr(app, "_open_player", lambda *args, **kwargs: player)
    slot = app._SpeakerSlot("miniaudio", 0)
    slot.open(RATE)

    assert slot.mute(playing=True) is True
    assert player.aborted == 1, "the sound stops now"
    assert player.closed == 1, "and the device is released, not left to the GC"
    assert slot.take() is None, "nothing is left in the slot to close twice"
    assert slot.mute(playing=True) is False, "a second mute has nothing to do"


# ADR-0023: abort is terminal, so a barge-in never leaves a device running.
def test_a_barge_in_closes_the_device_exactly_once(cfg, monkeypatch):
    hold = threading.Event()
    in_block = threading.Event()

    class PacedTTS(StreamingTTS):
        def stream(self, text: str, *, language: str | None = None, speed: float = 1.0):
            self.streamed.append(text)
            try:
                yield _samples(0.1, rate=PLAY_RATE)
                in_block.set()
                hold.wait(timeout=0.7)
                in_block.clear()
                yield _samples(0.1, rate=PLAY_RATE)
            except GeneratorExit:
                return

    rig = _speak_with(cfg, monkeypatch, PacedTTS([]), None)
    try:
        rig.speech.put(SpeechItem("turn-synth", "A sentence.", 11))
        assert _wait_until(lambda: in_block.is_set()), "the synthesizer must be holding its chunk"
        player = rig.players[0]

        rig.interrupt.set()
        assert _wait_until(lambda: player.closed == 1, timeout=0.5), "the device is closed, not left for the GC"
        assert in_block.is_set(), "the close happens while the synthesizer is still blocked"
        assert player.aborted == 1

        hold.set()
        assert _wait_until(lambda: not rig.interrupt.is_set())
        assert player.closed == 1, "closing twice would be a bug of its own"
        assert player.aborted == 1, "the watcher and the interrupt handler must not both abort it"
    finally:
        hold.set()
        rig.close()


# ADR-0023: close(drain=True) keeps pulling until the queue is empty.
def test_close_drain_plays_the_queued_slice_before_it_stops(monkeypatch):
    speaker, device = _headless_speaker(monkeypatch)
    step = write_slice_samples(speaker.rate)
    samples = [FULL_SCALE] * step
    speaker.write(samples)
    assert speaker._queue.qsize() == 1

    closer = threading.Thread(target=speaker.close, kwargs={"drain": True}, daemon=True)
    started = time.monotonic()
    closer.start()
    try:
        # Let close() enter its drain window, then act as the audio thread.
        time.sleep(2 * player_miniaudio.DRAIN_POLL_S)
        pulled = device.generator.send(step)
        assert pulled == _encode(samples), "the drain plays the queued audio, not silence"
        assert speaker._queue.empty(), "the queued slice was consumed, not discarded"
    finally:
        closer.join(timeout=(speaker.lag_ms + speaker._margin_ms) / 1000 + CLOSE_SLACK_S)
    elapsed = time.monotonic() - started
    assert not closer.is_alive(), "the drain ends by itself"
    assert elapsed <= (speaker.lag_ms + speaker._margin_ms) / 1000 + CLOSE_SLACK_S
    assert device.stopped, "the device is stopped after the drain"


# ADR-0023: a device that stops pulling must fail the write, not block forever.
def test_a_device_that_stops_pulling_fails_the_write(monkeypatch):
    speaker, _device = _headless_speaker(monkeypatch)
    try:
        step = write_slice_samples(speaker.rate)
        samples = [FULL_SCALE] * (step * (player_miniaudio.QUEUE_PERIODS + 2))
        accepted: list[int] = []
        writer = threading.Thread(target=lambda: accepted.append(speaker.write(samples)), daemon=True)
        started = time.monotonic()
        writer.start()
        writer.join(timeout=2.0)

        assert not writer.is_alive(), "a device that never pulls must not block the writer"
        assert speaker.error is not None, "the caller reads the failure from `error`"
        assert accepted and accepted[0] < len(samples), "the write returns a short count"
        assert time.monotonic() - started < 1.0
    finally:
        speaker.close(drain=False)


# T-AUD-106
def test_the_capture_bridge_reblocks_periods_into_fixed_frames():
    frame_samples = 512
    periods = 3200
    bridge = FrameBridge(frame_samples)
    try:
        block = bytes(_encode([FULL_SCALE] * periods))
        for _ in range(3):
            bridge.push(block)
        frames = bridge.frames()
        sizes = [len(next(frames)) for _ in range(18)]
        assert set(sizes) == {frame_samples}, "every item is exactly one VAD frame"
        assert bridge.dropped == 0

        bridge.discard()
        assert bridge._periods.qsize() == 0
        assert len(bridge._carry) == 0, "discard clears the partial frame too"
    finally:
        bridge.close()


# T-AUD-106 / ADR-0023: one bounded queue, and a slow consumer is counted.
def test_a_slow_consumer_counts_dropped_periods():
    bridge = FrameBridge(512, periods=4)
    try:
        block = bytes(_encode([FULL_SCALE] * 3200))
        for _ in range(60):
            bridge.push(block)
        assert bridge._periods.qsize() <= 4, "the queue stays bounded with no consumer"
        assert bridge.dropped == 60 - bridge._periods.qsize(), "every dropped period is counted"
    finally:
        bridge.close()


# REQ-VOICE-027: the ALSA adapter runs the same contract, through a fake `aplay`.
class _FakeStdin:
    def __init__(self, process: _FakeProcess) -> None:
        self.process = process
        self.data = bytearray()
        self.closed = False
        self.on_write = None

    def write(self, block: bytes) -> int:
        if self.on_write is not None:
            self.on_write()
        self.data += block
        return len(block)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def fileno(self) -> int:
        return 0


class _FakeProcess:
    def __init__(self) -> None:
        self.stdin = _FakeStdin(self)
        self.killed = 0
        self.waits: list[float | None] = []
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.killed += 1
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int | None:
        self.waits.append(timeout)
        return self.returncode


def _alsa_speaker(monkeypatch) -> tuple[player_alsa.Speaker, _FakeProcess, list[list[str]]]:
    process = _FakeProcess()
    commands: list[list[str]] = []

    def fake_popen(command, **kwargs):
        commands.append(list(command))
        return process

    monkeypatch.setattr(player_alsa.subprocess, "Popen", fake_popen)
    # Shrinking the pipe has its own test; a fake process has no real fd.
    monkeypatch.setattr(player_alsa, "_cap_pipe", lambda stream: None)
    return player_alsa.Speaker(PLAY_RATE), process, commands


def test_the_alsa_adapter_reports_a_write_error_and_aborts(monkeypatch):
    speaker, process, _commands = _alsa_speaker(monkeypatch)
    step = write_slice_samples(PLAY_RATE)
    samples = [FULL_SCALE] * (step * 2)

    assert speaker.write(samples) == len(samples)
    assert speaker.error is None
    assert len(process.stdin.data) == len(samples) * BYTES_PER_S16_SAMPLE
    assert speaker.take_underrun() is False, "aplay blocks instead of starving"

    failure = OSError("broken pipe")

    def explode() -> None:
        raise failure

    process.stdin.on_write = explode
    try:
        speaker.write([FULL_SCALE] * step)
    except OSError as exc:
        assert exc is failure
    else:  # pragma: no cover - the write must not swallow the failure
        raise AssertionError("a broken pipe must reach the caller")
    assert speaker.error is failure, "the failure is readable after the fact"

    speaker.abort()
    assert process.killed == 1
    assert process.stdin.closed
    assert speaker.take_underrun() is False


def test_the_alsa_adapter_drains_on_close_and_kills_on_abort(monkeypatch):
    speaker, process, commands = _alsa_speaker(monkeypatch)
    command = commands[0]
    assert command[:2] == ["aplay", "-q"]
    assert "--buffer-time" in command and "--period-time" in command

    speaker.close(drain=True)
    assert process.killed == 0, "drain lets aplay finish on its own"
    assert process.stdin.closed
    assert process.waits[-1] == player_alsa.DRAIN_TIMEOUT_S

    other, second, _other_commands = _alsa_speaker(monkeypatch)
    other.close(drain=False)
    assert second.killed == 1, "drain=False stops now"


# ERR-AUD-001: a device that will not reopen drops one sentence, not the thread.
def test_a_failed_reopen_drops_the_clip_and_keeps_the_thread(cfg, monkeypatch, capsys):
    rig = _speak_with(cfg, monkeypatch, FakeTTS(seconds=0.05), None)
    real_open = app._open_player
    attempts = [0]

    def fail_once(*args, **kwargs):
        attempts[0] += 1
        if attempts[0] == 1:
            raise OSError("no such device")
        return real_open(*args, **kwargs)

    monkeypatch.setattr(app, "_open_player", fail_once)
    try:
        rig.speech.put(SpeechItem("turn-a", "First sentence.", 13))
        assert _wait_until(lambda: attempts[0] == 1)
        assert _wait_until(lambda: rig.idle.is_set())
        err = capsys.readouterr().err
        assert err.count("ERR-AUD-001") == 1, "the failure is reported, not raised"
        assert "no such device" in err
        assert rig.thread.is_alive(), "the speak thread must survive a failed open"
        assert rig.players == [], "no player was handed out"

        rig.speech.put(SpeechItem("turn-b", "Second sentence.", 14))
        assert _wait_until(lambda: rig.players and rig.players[0].writes), "the next sentence retries"
    finally:
        rig.close()


def _speak_with(cfg, monkeypatch, tts, hook) -> SpeakRig:
    return SpeakRig(cfg, monkeypatch, tts, player_hook=hook)
