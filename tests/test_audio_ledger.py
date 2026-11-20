"""Where a turn's cut point comes from, and how far it may be reported.

The cut point is the last sentence whose end time has passed, capped twice: by
the first hole the queue left, and by the value frozen when the barge-in was
requested. The ledger is also shared by two threads for a whole session, so it
must forget turns that are over instead of growing with the conversation.
"""

from __future__ import annotations

import time

from mind.audio.app import REPORTED_TURNS_MEMORY, TRACKED_TURNS_MAX, PlaybackLedger, SpeechItem

TURN = "turn-cut"
SENTENCES = ["One. ", "Two. ", "Three. ", "Four. "]
BARGE_IN = "barge_in"
TRUNCATED = "truncated"


def _cumulative(texts: list[str]) -> list[int]:
    total, counts = 0, []
    for text in texts:
        total += len(text)
        counts.append(total)
    return counts


# T-AUD-16
def test_a_dropped_sentence_caps_the_cut_point_where_it_began():
    ledger = PlaybackLedger()
    now = time.monotonic()
    first, second, third, fourth = _cumulative(SENTENCES)

    ledger.record(TURN, cum_chars=first, end_monotonic=now - 3)
    ledger.record(TURN, cum_chars=second, end_monotonic=now - 2)
    # The queue dropped sentence 3; sentence 4 still plays after the hole.
    ledger.mark_truncated(SpeechItem(TURN, SENTENCES[2], third))
    ledger.record(TURN, cum_chars=fourth, end_monotonic=now - 1)
    ledger.resolve(TURN, trusted=True)

    hole_start = third - len(SENTENCES[2])
    assert hole_start == second
    assert ledger.heard_chars(TURN, now=now) == hole_start, (
        "the cut point is where the hole begins, not the end of the dropped sentence"
    )
    reports = ledger.take_ready(now=now, drained=True)
    assert [(report.turn_id, report.reason, report.heard_chars) for report in reports] == [
        (TURN, TRUNCATED, hole_start)
    ]


# T-AUD-16
def test_a_barge_in_after_a_truncation_keeps_the_hole_clamp():
    ledger = PlaybackLedger()
    now = time.monotonic()
    first, second, third, fourth = _cumulative(SENTENCES)
    ledger.record(TURN, cum_chars=first, end_monotonic=now - 3)
    ledger.record(TURN, cum_chars=second, end_monotonic=now - 2)
    ledger.mark_truncated(SpeechItem(TURN, SENTENCES[2], third))
    ledger.record(TURN, cum_chars=fourth, end_monotonic=now - 1)
    ledger.resolve(TURN, trusted=True)
    hole_start = third - len(SENTENCES[2])

    ledger.request(TURN, BARGE_IN)

    reports = ledger.take_ready(now=now, drained=True)
    assert [(report.turn_id, report.reason, report.heard_chars) for report in reports] == [
        (TURN, BARGE_IN, hole_start)
    ], "the barge-in is the precise fact, but it must not report past the hole"


# T-AUD-15
def test_the_cut_point_is_frozen_when_the_barge_in_is_requested():
    ledger = PlaybackLedger()
    ledger.record(TURN, cum_chars=10, end_monotonic=time.monotonic() - 1)
    ledger.resolve(TURN, trusted=True)

    ledger.request(TURN, BARGE_IN)

    # This sentence is still in the speak thread when the flag is set, and its
    # end time passes afterwards. It must not move the reported cut point.
    ledger.record(TURN, cum_chars=30, end_monotonic=time.monotonic() - 0.001)
    assert ledger.heard_chars(TURN, now=time.monotonic()) == 10
    reports = ledger.take_ready(now=time.monotonic(), drained=True)
    assert [(report.reason, report.heard_chars) for report in reports] == [(BARGE_IN, 10)]


# T-AUD-15
def test_the_ledger_forgets_finished_turns_and_stays_bounded():
    ledger = PlaybackLedger()
    now = time.monotonic()
    for index in range(200):
        turn = f"turn-{index}"
        ledger.record(turn, cum_chars=5, end_monotonic=now - 1)
        ledger.resolve(turn, trusted=True)
        ledger.take_ready(now=now, drained=True)
        assert len(ledger._turns) <= 1

    assert len(ledger._turns) == 0, "a resolved, drained turn with no report is forgotten"

    # A turn that never resolves (no assistant.end) is capped, not accumulated.
    for index in range(200):
        ledger.record(f"open-{index}", cum_chars=5, end_monotonic=now - 1)
    assert len(ledger._turns) <= TRACKED_TURNS_MAX

    # The set of turns already reported is a bounded memory, not a log.
    bounded = PlaybackLedger()
    for index in range(200):
        turn = f"reported-{index}"
        bounded.record(turn, cum_chars=5, end_monotonic=now - 1)
        bounded.resolve(turn, trusted=True)
        bounded.request(turn, BARGE_IN)
        bounded.take_ready(now=now, drained=True)
    assert len(bounded._reported) <= REPORTED_TURNS_MEMORY


# T-AUD-27
def test_a_turn_that_resolves_without_recording_is_not_forgotten():
    """`assistant.end` arrives while the first sentence is still being synthesized."""
    ledger = PlaybackLedger()
    turn = "turn-synthesizing"
    ledger.begin(turn)
    ledger.resolve(turn, trusted=True)

    # Every 32 ms frame calls this; none of them may drop the turn.
    for _ in range(5):
        assert ledger.take_ready(now=time.monotonic(), drained=True) == []
        assert turn in ledger._turns, "a resolved turn with no recordings is still in flight"

    # The barge-in that lands now must still find a trusted turn to report.
    ledger.request(turn, BARGE_IN)
    reports = ledger.take_ready(now=time.monotonic(), drained=True)
    assert [(report.turn_id, report.reason, report.heard_chars) for report in reports] == [(turn, BARGE_IN, 0)]


# T-AUD-27
def test_a_rebuilt_turn_keeps_its_trusted_verdict():
    ledger = PlaybackLedger()
    turn = "turn-rebuilt"
    ledger.begin(turn)
    ledger.resolve(turn, trusted=True)
    ledger.record(turn, cum_chars=10, end_monotonic=time.monotonic() - 1)
    ledger.request(turn, BARGE_IN)
    assert [report.turn_id for report in ledger.take_ready(now=time.monotonic(), drained=True)] == [turn]
    assert turn not in ledger._turns, "the state is dropped once its report is out"

    # A late sentence for the same turn rebuilds the state; the trust decision
    # must come back with it, or the next report waits forever.
    ledger.record(turn, cum_chars=20, end_monotonic=time.monotonic() + 60)
    assert ledger._turns[turn].trusted is True
    assert ledger._trust.get(turn) is True


# T-AUD-22
def test_a_cut_after_the_last_sentence_played_keeps_the_whole_cut_point_for_one_turn():
    ledger = PlaybackLedger()
    turn = "turn-drained"
    ledger.begin(turn)
    ledger.record(turn, cum_chars=48, end_monotonic=time.monotonic() - 1)
    ledger.resolve(turn, trusted=True)

    # The capture loop emits once per 32 ms frame; the first frame after the last
    # sentence's end time arrives before the user can talk over its tail.
    assert ledger.take_ready(now=time.monotonic(), drained=True) == []
    assert turn in ledger._linger, "the finished turn is kept for its audible tail"
    assert turn not in ledger._turns, "it is no longer in flight"

    ledger.request(turn, BARGE_IN)

    reports = ledger.take_ready(now=time.monotonic(), drained=True)
    assert [(report.turn_id, report.reason) for report in reports] == [(turn, BARGE_IN)]
    assert reports[0].heard_chars == 48, "the whole sentence had played; reporting 0 makes the model repeat it"
    assert ledger._linger == {}, "the report retires the lingering turn"

    # The linger is not a leak: the next turn's first item reaching the player
    # retires the old turn, because no cut can arrive for audio nobody plays.
    now = time.monotonic()
    first = "turn-first"
    ledger.begin(first)
    ledger.record(first, cum_chars=10, end_monotonic=now - 1)
    ledger.resolve(first, trusted=True)
    ledger.take_ready(now=now, drained=True)
    assert first in ledger._linger

    # The next answer's first item reaching the player retires the old turn: no
    # cut can arrive for audio nobody is playing any more.
    second = "turn-second"
    ledger.begin(second)
    assert first not in ledger._linger
    assert first not in ledger._turns
    assert second in ledger._turns

    # However many turns finish, only one lingers, and the in-flight table stays
    # under its cap.
    for index in range(50):
        turn = f"turn-{index}"
        ledger.begin(turn)
        ledger.record(turn, cum_chars=5, end_monotonic=now - 1)
        ledger.resolve(turn, trusted=True)
        ledger.take_ready(now=now, drained=True)
        assert len(ledger._linger) <= 1, "at most one turn lingers"
        assert len(ledger._turns) <= TRACKED_TURNS_MAX
    assert len(ledger._linger) == 1

    # Two turns can finish between two frames: only the newest may linger.
    pair = PlaybackLedger()
    for turn in ("turn-older", "turn-newer"):
        pair.begin(turn)
        pair.record(turn, cum_chars=5, end_monotonic=now - 1)
        pair.resolve(turn, trusted=True)
    pair.take_ready(now=now, drained=True)
    assert list(pair._linger) == ["turn-newer"], "exactly one turn lingers, the newest"
    assert "turn-older" not in pair._turns

    # A later finish, however it was recorded, replaces the lingering turn
    # instead of accumulating a second one.
    stray = PlaybackLedger()
    stray.begin("turn-lingering")
    stray.record("turn-lingering", cum_chars=5, end_monotonic=now - 1)
    stray.resolve("turn-lingering", trusted=True)
    stray.take_ready(now=now, drained=True)
    assert list(stray._linger) == ["turn-lingering"]

    stray.record("turn-late", cum_chars=7, end_monotonic=now - 1)
    stray.resolve("turn-late", trusted=True)
    stray.take_ready(now=now, drained=True)
    assert list(stray._linger) == ["turn-late"], "the older lingering turn is dropped, not accumulated"
