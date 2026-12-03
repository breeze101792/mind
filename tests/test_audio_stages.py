"""Synthesis and playback as two stages (ADR-0019), and one voice per turn (ADR-0020).

Every engine and sink here is a fake. The stage boundary, the trimmer, the epoch
and the language resolution are the real ones.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

from mind.audio import app
from mind.audio.app import PlaybackLedger, SpeechItem, _read_events

from test_audio_playback import (
    RATE,
    ScriptedConnection,
    SpeakRig,
    _queued,
    _wait_until,
)

TONE = 0.5
SILENCE = 0.0
CLIP = 40
WARMUP_TEXT = "ok"


class LanguageTTS:
    """A streaming engine that records the language and the text it was given."""

    padding_ms = (0, 0)

    def __init__(self, *, fail_on: set[str] | None = None, gate: threading.Event | None = None) -> None:
        self.language_seen: list[str | None] = []
        self.text_seen: list[str] = []
        self.fail_on = fail_on or set()
        self.gate = gate
        self.started = threading.Event()
        self.samples = [TONE] * CLIP

    def synthesize(self, text: str, *, language=None, speaker: int = 0, speed: float = 1.0):
        self.language_seen.append(language)
        return SimpleNamespace(samples=list(self.samples), sample_rate=RATE, duration_s=len(self.samples) / RATE)

    def stream(self, text: str, *, language=None, speed: float = 1.0):
        self.language_seen.append(language)
        self.text_seen.append(text)
        self.started.set()
        if text in self.fail_on:
            raise RuntimeError("synthesis failed")
        if self.gate is not None:
            self.gate.wait(timeout=5.0)
        # The sample values name the sentence, so a sink write tells us which
        # clip reached the speaker.
        yield [float(len(text))] * CLIP


class ManyChunksTTS(LanguageTTS):
    """Enough chunks to fill the clip queue while the player is behind."""

    def __init__(self, count: int = 8) -> None:
        super().__init__()
        self.count = count

    def stream(self, text: str, *, language=None, speed: float = 1.0):
        self.language_seen.append(language)
        self.text_seen.append(text)
        for index in range(self.count):
            yield [float(index + 1)] * 16


class TwoChunkTTS(LanguageTTS):
    """One chunk of audio, then a stall: a barge-in can land mid-clip."""

    def __init__(self, gate: threading.Event) -> None:
        super().__init__()
        self.stall = gate

    def stream(self, text: str, *, language=None, speed: float = 1.0):
        self.language_seen.append(language)
        self.text_seen.append(text)
        yield [float(len(text))] * CLIP
        self.stall.wait(timeout=5.0)
        yield [float(len(text))] * CLIP


class PaddedTTS(LanguageTTS):
    """The shape Edge actually returns: silence, speech, long silence."""

    padding_ms = (200, 400)
    LEAD = 4800  # 200 ms at 24 kHz
    TRAIL = 9600  # 400 ms

    def __init__(self) -> None:
        super().__init__()
        self.samples = [SILENCE] * self.LEAD + [TONE] * 2400 + [SILENCE] * self.TRAIL

    def stream(self, text: str, *, language=None, speed: float = 1.0):
        self.language_seen.append(language)
        self.text_seen.append(text)
        yield list(self.samples)


def _longest_silence(samples: list[float]) -> int:
    best = run = 0
    for sample in samples:
        run = run + 1 if sample == SILENCE else 0
        best = max(best, run)
    return best


def _speak(cfg, monkeypatch, tts, **kwargs) -> SpeakRig:
    return SpeakRig(cfg, monkeypatch, tts, **kwargs)


# T-AUD-91
def test_one_voice_per_turn_including_the_ack():
    """The turn's first text decides; a later English sentence must not switch."""
    connection = (
        ScriptedConnection()
        .events(
            {"type": "turn.start", "turn_id": "t1"},
            {"type": "narration", "turn_id": "t1", "text": "好的，我查一下。", "speakable": True},
            {"type": "assistant.delta", "turn_id": "t1", "text": "Found it."},
            {"type": "assistant.end", "turn_id": "t1", "display_text": "Found it."},
        )
    )
    speech: "queue.Queue[SpeechItem]" = queue.Queue()

    _read_events(
        connection, speech, threading.Event(), threading.Event(), PlaybackLedger(), policy="auto_turn"
    )

    items = _queued(speech)
    assert [(item.text, item.language) for item in items] == [
        ("好的，我查一下。", "zh"),
        ("Found it.", "zh"),
    ]


# T-AUD-91
def test_the_engine_receives_the_turns_language_verbatim(cfg, monkeypatch):
    tts = LanguageTTS()
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("t1", "First.", 6, "zh"))
        rig.speech.put(SpeechItem("t1", "Second.", 13, "en"))
        assert _wait_until(lambda: len(tts.text_seen) == 2)
        assert tts.language_seen[-2:] == ["zh", "en"], "each item carries its turn's language"
    finally:
        rig.close()


# T-AUD-92
def test_a_turn_with_no_name_uses_the_default_and_turns_resolve_independently():
    connection = (
        ScriptedConnection()
        .events(
            {"type": "narration", "turn_id": None, "text": "Progress.", "speakable": True},
            {"type": "turn.start", "turn_id": "t2"},
            {"type": "assistant.delta", "turn_id": "t2", "text": "Done."},
            {"type": "turn.end", "turn_id": "t2", "reason": "complete"},
        )
    )
    speech: "queue.Queue[SpeechItem]" = queue.Queue()

    _read_events(
        connection, speech, threading.Event(), threading.Event(), PlaybackLedger(), policy="auto_turn"
    )

    assert [(item.text, item.language) for item in _queued(speech)] == [
        ("Progress.", app.DEFAULT_LANGUAGE),
        ("Done.", "en"),
    ]


# T-AUD-95
def test_the_next_sentence_is_synthesized_while_the_previous_one_plays(cfg, monkeypatch):
    tts = LanguageTTS()
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.hold_next_player()
        rig.speech.put(SpeechItem("t1", "First.", 6, "zh"))
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())

        rig.speech.put(SpeechItem("t1", "Second.", 13, "zh"))
        assert _wait_until(lambda: tts.text_seen == ["First.", "Second."]), (
            "the second clip must be synthesized while the first is still in the player"
        )
        assert rig.players[0].writes == [], "the first player is still blocked: nothing was written"
        rig.players[0].hold.set()
        assert _wait_until(lambda: len(rig.players[0].writes) == 2)
    finally:
        rig.close()


# T-AUD-96
def test_a_barge_in_drops_the_clip_that_was_already_synthesized(cfg, monkeypatch):
    tts = LanguageTTS()
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.hold_next_player()
        rig.speech.put(SpeechItem("t1", "First.", 6, "zh"))
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())
        rig.speech.put(SpeechItem("t1", "Second.", 13, "zh"))
        assert _wait_until(lambda: tts.text_seen == ["First.", "Second."])

        rig.interrupt.set()
        rig.players[0].hold.set()
        assert _wait_until(lambda: not rig.interrupt.is_set())

        rig.speech.put(SpeechItem("t2", "Third.", 6, "zh"))
        assert _wait_until(lambda: len(tts.text_seen) == 3 and rig.players[-1].writes)
        played = [samples for player in rig.players for samples in player.writes]
        assert played == [[6.0] * CLIP], "the synthesized second clip must never reach the sink"
    finally:
        rig.close()


# T-AUD-97
def test_a_failed_sentence_is_dropped_and_the_next_one_still_plays(cfg, monkeypatch, capsys):
    tts = LanguageTTS(fail_on={"Bad."})
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("t1", "Bad.", 4, "zh"))
        rig.speech.put(SpeechItem("t1", "Good.", 10, "zh"))
        assert _wait_until(lambda: rig.players and rig.players[0].writes)
        assert tts.text_seen == ["Bad.", "Good."], "the stage must survive the failure"
        assert ("t1", app.REPORT_TRUNCATED) in rig.ledger.requests
        assert "ERR-AUD-008" in capsys.readouterr().err
    finally:
        rig.close()


# T-AUD-97
def test_a_synthesis_that_exceeds_the_deadline_does_not_stop_the_stage(cfg, monkeypatch, capsys):
    gate = threading.Event()
    tts = LanguageTTS(gate=gate)
    tuning = replace(cfg, audio=replace(cfg.audio, tts_timeout_ms=100))
    rig = _speak(tuning, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("t1", "Slow.", 5, "zh"))
        rig.speech.put(SpeechItem("t1", "Next.", 10, "zh"))
        assert _wait_until(lambda: "ERR-AUD-008" in capsys.readouterr().err, timeout=3.0)
        gate.set()
        assert _wait_until(lambda: rig.players and rig.players[0].writes), "the next sentence must play"
    finally:
        gate.set()
        rig.close()


# T-AUD-98
def test_an_item_in_the_synthesizers_hand_is_not_a_drained_turn(cfg, monkeypatch):
    gate = threading.Event()
    tts = LanguageTTS(gate=gate)
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("t1", "Held.", 5, "zh"))
        assert _wait_until(lambda: tts.started.is_set())
        assert rig.speech.empty() and rig.idle.is_set() is False, (
            "both queues are empty, but the answer is still owed"
        )
        gate.set()
        assert _wait_until(lambda: rig.idle.is_set())
    finally:
        gate.set()
        rig.close()


# T-AUD-99
def test_the_padding_between_two_clips_never_reaches_the_speaker(cfg, monkeypatch):
    """REQ-VOICE-025: no dead air between the last sample and the next first one."""
    tts = PaddedTTS()
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.speech.put(SpeechItem("t1", "First.", 6, "zh"))
        rig.speech.put(SpeechItem("t1", "Second.", 13, "zh"))
        assert _wait_until(lambda: len(tts.text_seen) == 2 and rig.idle.is_set())

        joined = [sample for player in rig.players for write in player.writes for sample in write]
        assert joined.count(TONE) >= 2 * 2400, "both sentences must be spoken in full"
        assert _longest_silence(joined) / 24000 <= 0.3, (
            "the seam between two clips must stay under 300 ms (REQ-VOICE-025)"
        )
    finally:
        rig.close()


# T-AUD-100
def test_a_sanitized_tail_that_was_cut_is_reported_as_a_hole(cfg, monkeypatch):
    tts = LanguageTTS()
    rig = _speak(cfg, monkeypatch, tts)
    original = app.sanitize_with_truncation

    def truncating(text, **kwargs):
        spoken, _ = original(text, **kwargs)
        return spoken, text.startswith("Long")

    monkeypatch.setattr(app, "sanitize_with_truncation", truncating)
    try:
        rig.speech.put(SpeechItem("t1", "Short.", 6, "zh"))
        rig.speech.put(SpeechItem("t1", "Long enough.", 18, "zh"))
        assert _wait_until(lambda: rig.players and len(rig.players[0].writes) == 2)
        assert ("t1", app.REPORT_TRUNCATED) in rig.ledger.requests
        assert "Long enough." in tts.text_seen, "the part that fits is still spoken"
        assert _wait_until(lambda: rig.ledger.drained("t1", now=time.monotonic()))
        rig.ledger.resolve("t1", trusted=True)
        reports = rig.ledger.take_ready(now=time.monotonic(), drained=True)
        assert [(r.reason, r.heard_chars) for r in reports] == [(app.REPORT_TRUNCATED, 6)], (
            "the cut sentence is not credited at all: only 'Short.' was heard"
        )
    finally:
        rig.close()


# T-AUD-95 (regression: the end marker must survive a full chunk queue)
def test_a_full_chunk_queue_still_reaches_the_end_of_the_clip(cfg, monkeypatch):
    """The player is behind, the stream ends: the clip must still finish.

    The marker used to be dropped on a full queue, and the player then waited
    for a chunk that would never come: no more audio for the rest of the
    session.
    """
    tts = ManyChunksTTS(count=8)
    rig = _speak(cfg, monkeypatch, tts)
    try:
        rig.hold_next_player()
        rig.speech.put(SpeechItem("t1", "Long.", 5, "zh"))
        assert _wait_until(lambda: rig.players and rig.players[0].entered.is_set())
        # The player is throttled inside its first write until the hold opens:
        # nothing has been accepted yet (or, if the hold already timed out, one
        # chunk has). That is the state the marker used to be lost in. Assert it
        # loosely — waiting for an exact transient count is what made this test
        # flaky on a loaded host.
        assert len(rig.players[0].writes) <= 1
        rig.players[0].hold.set()
        assert _wait_until(lambda: rig.idle.is_set(), timeout=3.0), "the clip must not wait forever"
        assert len(rig.players[0].writes) == 8, "every chunk reaches the sink, in order"
    finally:
        rig.close()


# T-AUD-96 (regression: an abandoned clip must not hold its worker)
def test_an_abandoned_clip_does_not_wait_for_a_reader_that_is_gone():
    stages = app._StageQueues(queue.Queue(), threading.Event())
    stages.idle.set()
    clip = app.Clip(
        item=SpeechItem("t1", "Gone.", 5, "zh"),
        text="Gone.",
        rate=RATE,
        epoch=stages.epoch,
        chunks=queue.Queue(maxsize=1),
    )
    clip.chunks.put_nowait([TONE])
    stages.commit()  # the barge-in moves the epoch

    marker = threading.Thread(
        target=app._put_end_marker,
        args=(clip, threading.Event(), threading.Event(), stages),
        daemon=True,
    )
    marker.start()
    marker.join(timeout=1.0)

    assert not marker.is_alive(), "a stale clip must not block on a full queue"
    assert clip.aborted.is_set()


# T-AUD-96 (regression: what a barge-in leaves behind, and what it does not)
def test_a_barge_in_empties_the_queue_and_the_new_epoch_owns_what_comes_next():
    speech: "queue.Queue[SpeechItem]" = queue.Queue()
    idle = threading.Event()
    idle.set()
    stages = app._StageQueues(speech, idle)
    speech.put(SpeechItem("cut", "Queued before the cut.", 23, "zh"))

    stages.commit()
    stages.drain()

    assert speech.empty(), "a queued sentence of the cut turn must not survive"
    assert idle.is_set()

    speech.put(SpeechItem("next", "After the cut.", 15, "zh"))
    item, epoch = stages.take(0.05)
    assert item.turn_id == "next"
    assert epoch == stages.epoch, "a sentence queued after the cut belongs to the new epoch"
    stages.finish(epoch)
    assert idle.is_set()
    assert not stages._owed, "the debt is cleared with the item"


# T-AUD-96 (regression: --out must not keep a clip the user cut)
def test_a_cut_clip_is_not_written_to_the_out_directory(cfg, monkeypatch, tmp_path):
    """The clip has already produced audio when the barge-in lands."""
    gate = threading.Event()
    tts = TwoChunkTTS(gate)
    out = tmp_path / "spoken.wav"
    rig = _speak(cfg, monkeypatch, tts, out=out)
    try:
        rig.speech.put(SpeechItem("t1", "Cut me.", 7, "zh"))
        assert _wait_until(lambda: tts.text_seen), "synthesis started"
        time.sleep(3 * app.WATCHDOG_TICK_S)
        rig.interrupt.set()
        assert _wait_until(lambda: rig.interrupt.is_set() is False)
        rig.close()
        assert not list(tmp_path.glob("spoken-*.wav")), "a cut clip must not leave an artifact"
    finally:
        gate.set()
        rig.close()
