"""What the core does with the playback cut point the frontend reports.

The voice frontend is the only observer of playback, so the cut point arrives as
`speech.report` after `turn.end` (ADR-0012). It becomes a `playback` record and
is folded back into the next turn's context; the assistant record is never
rewritten and the report is never a second turn.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from mind.core.agent import CUT_MARKER_EN, CUT_MARKER_ZH, TurnContext, TurnRequest, _history_messages
from mind.core.llm.mock import Script, ScriptToolCall
from mind.core.memory.store import Memory

from support import agent_stack

SESSION = "playback"
OTHER_SESSION = "playback-other"
# Both texts are longer than HEARD and every fragment is unique, so the test can
# tell the heard prefix from the unheard tail instead of matching a repeat.
LONG_EN = " ".join(f"word{index:03d}" for index in range(80))
LONG_ZH = "".join(f"第{index:03d}句沒有聽完。" for index in range(40))
HEARD = 312
LATER = 80
EN_TAIL = "word079"
ZH_TAIL = "第039句"
TS = "2026-11-21T10:00:00+08:00"


def _records(memory, session: str = SESSION) -> list[dict]:
    path = memory.session_path(session)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _playback(memory, session: str = SESSION) -> list[dict]:
    return [record for record in _records(memory, session) if record.get("role") == "playback"]


def _assistant(memory, session: str = SESSION) -> dict:
    return [record for record in _records(memory, session) if record.get("role") == "assistant"][-1]


async def _collect_until(subscription, until, *, timeout: float = 5.0) -> list:
    events = []
    async with asyncio.timeout(timeout):
        while True:
            event = await subscription.next_event()
            events.append(event)
            if until(event):
                return events


async def _run_turn(stack, *, session: str = SESSION, text: str = "hi", source: str = "cli") -> tuple[str, list]:
    subscription = stack.bus.subscribe(session)
    collecting = asyncio.create_task(_collect_until(subscription, lambda event: event.type == "turn.end"))
    await asyncio.sleep(0)
    turn_id = await stack.agent.handle_input(text=text, source=source, session_id=session)
    return turn_id, await collecting


async def _events_for(bus, session: str = SESSION, *, window: float = 0.1) -> list:
    subscription = bus.subscribe(session)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + window
    seen = []
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return seen
        try:
            seen.append(await asyncio.wait_for(subscription.next_event(), remaining))
        except TimeoutError:
            return seen


def _stored_memory(cfg, turn_id: str, display_text: str, *, heard: int, memory: Memory | None = None) -> Memory:
    """One finished assistant turn plus its cut point, without running an agent."""
    target = memory or Memory(cfg)
    target.ensure_layout()
    asyncio.run(
        target.append_turn(
            SESSION,
            {
                "role": "assistant",
                "ts": TS,
                "turn_id": turn_id,
                "kind": "user",
                "reason": "complete",
                "display_text": display_text,
                "spoken_text": display_text,
                "interrupted": False,
                "spoken_chars": len(display_text),
                "tool_calls": 0,
            },
        )
    )
    asyncio.run(target.append_playback(SESSION, turn_id=turn_id, heard_chars=heard, reason="barge_in"))
    return target


def _last_assistant_content(memory, session: str = SESSION) -> str:
    messages = _history_messages(memory.load_recent_turns(session))
    contents = [message["content"] for message in messages if message["role"] == "assistant"]
    assert contents, "the cut assistant turn must stay in the history"
    return contents[-1]


# T-CONV-10
async def test_a_report_after_turn_end_adds_only_a_playback_record(cfg, mcp_server):
    async with agent_stack(cfg, mcp_server, [Script([LONG_EN])]) as stack:
        turn_id, _ = await _run_turn(stack)
        before = _records(stack.memory)

        await stack.agent.note_playback(session_id=SESSION, turn_id=turn_id, heard_chars=12, reason="barge_in")

        after = _records(stack.memory)
        assert len(after) == len(before) + 1
        assert after[:-1] == before, "the assistant record must not be rewritten"
        playback = after[-1]
        assert playback["role"] == "playback"
        assert playback["turn_id"] == turn_id
        assert playback["heard_chars"] == 12
        assert playback["reason"] == "barge_in"
        assert playback["seq"] == before[-1]["seq"] + 1

        later = await _events_for(stack.bus)
        assert [event.type for event in later if event.type in ("turn.start", "turn.end")] == []


# T-CONV-11
async def test_only_the_first_report_for_a_turn_is_recorded(cfg, mcp_server):
    async with agent_stack(cfg, mcp_server, [Script([LONG_EN])]) as stack:
        turn_id, _ = await _run_turn(stack)

        first = await stack.memory.append_playback(SESSION, turn_id=turn_id, heard_chars=HEARD, reason="barge_in")
        second = await stack.memory.append_playback(SESSION, turn_id=turn_id, heard_chars=LATER, reason="barge_in")

        assert first is True
        assert second is False, "a second report must be refused, not appended"
        assert [record["heard_chars"] for record in _playback(stack.memory)] == [HEARD]

        await stack.agent.note_playback(session_id=SESSION, turn_id=turn_id, heard_chars=LATER, reason="barge_in")
        assert [record["heard_chars"] for record in _playback(stack.memory)] == [HEARD]


# T-CONV-12
async def test_a_report_past_the_end_of_the_answer_is_clamped(cfg, mcp_server, caplog):
    async with agent_stack(cfg, mcp_server, [Script([LONG_EN])]) as stack:
        turn_id, _ = await _run_turn(stack)
        display_text = _assistant(stack.memory)["display_text"]
        assert len(display_text) > 10

        await stack.agent.note_playback(
            session_id=SESSION, turn_id=turn_id, heard_chars=len(display_text) + 500, reason="complete"
        )

        assert _playback(stack.memory)[-1]["heard_chars"] == len(display_text)
        assert "clamped" in caplog.text

        # A negative position must land on zero, not become a slice from the end.
        await stack.memory.append_playback(SESSION, turn_id="other-turn", heard_chars=-5, reason="complete")
        assert _playback(stack.memory)[-1]["heard_chars"] == 0
        assert [view for view in stack.memory.load_recent_turns(SESSION) if view.turn_id == "other-turn"] == []


# T-AGT-29
def test_history_keeps_only_what_was_heard_and_says_it_was_cut(cfg):
    memory = _stored_memory(cfg, "turn-en", LONG_EN, heard=HEARD)
    content = _last_assistant_content(memory)
    assert content.startswith(LONG_EN[:HEARD])
    assert EN_TAIL not in content, "the unheard tail must not reach the model"
    assert CUT_MARKER_EN.format(chars=HEARD) in content
    assert CUT_MARKER_ZH.format(chars=HEARD) not in content

    _stored_memory(cfg, "turn-zh", LONG_ZH, heard=HEARD, memory=memory)
    zh_content = _last_assistant_content(memory)
    assert zh_content.startswith(LONG_ZH[:HEARD])
    assert ZH_TAIL not in zh_content
    assert CUT_MARKER_ZH.format(chars=HEARD) in zh_content, "the marker must match the answer's language"
    assert CUT_MARKER_EN.format(chars=HEARD) not in zh_content


# T-AGT-30
def test_a_later_report_cannot_move_the_cut_point_backwards(cfg):
    memory = _stored_memory(cfg, "turn-two-reports", LONG_EN, heard=HEARD)

    second = asyncio.run(
        memory.append_playback(SESSION, turn_id="turn-two-reports", heard_chars=LATER, reason="barge_in")
    )

    assert second is False
    content = _last_assistant_content(memory)
    assert content.startswith(LONG_EN[:HEARD])
    assert CUT_MARKER_EN.format(chars=HEARD) in content
    assert CUT_MARKER_EN.format(chars=LATER) not in content


# T-AUD-26
async def test_a_report_for_an_unknown_turn_writes_nothing(cfg, mcp_server, caplog):
    async with agent_stack(cfg, mcp_server, [Script([LONG_EN]), Script(["elsewhere"])]) as stack:
        turn_id, _ = await _run_turn(stack)
        other_turn, _ = await _run_turn(stack, session=OTHER_SESSION, text="elsewhere")
        before = _records(stack.memory)

        await stack.agent.note_playback(session_id=SESSION, turn_id="no-such-turn", heard_chars=10, reason="barge_in")
        assert _records(stack.memory) == before
        assert "no-such-turn" in caplog.text

        # A turn that exists in another session is not this session's turn.
        await stack.agent.note_playback(session_id=SESSION, turn_id=other_turn, heard_chars=10, reason="barge_in")
        assert _records(stack.memory) == before
        assert _playback(stack.memory) == []
        assert turn_id not in {record.get("turn_id") for record in _playback(stack.memory)}


# T-AGT-28
async def test_cancelling_a_finished_turn_writes_no_tombstone(cfg, mcp_server):
    async with agent_stack(cfg, mcp_server, [Script([LONG_EN]), Script(["the next answer"])]) as stack:
        turn_id, _ = await _run_turn(stack)
        await stack.agent.note_playback(session_id=SESSION, turn_id=turn_id, heard_chars=HEARD, reason="barge_in")
        assert len(_playback(stack.memory)) == 1
        before = _records(stack.memory)

        await stack.agent.cancel(SESSION, turn_id)

        assert _records(stack.memory) == before, "turn.cancel must not write a record"
        assert stack.agent._cancelled_queued == set(), "a finished turn has nothing to cancel: no tombstone"
        later = await _events_for(stack.bus)
        assert [event.type for event in later if event.type in ("turn.start", "turn.end", "error")] == []

        # The cancel must not have queued a tombstone that eats the next turn.
        second_id, events = await _run_turn(stack, text="again")
        assert second_id != turn_id
        assert next(event for event in events if event.type == "turn.end").payload["reason"] == "complete"


# T-AGT-03
async def test_a_suspended_voice_turn_keeps_its_narration_as_a_prefix(cfg, mcp_server):
    """The session record must let the cut rebuild what was heard exactly."""
    async with agent_stack(cfg, mcp_server, [Script([ScriptToolCall("t.slow", {})])]) as stack:
        turn_id, events = await _run_turn(stack, text="look this up", source="voice")
        end = next(event for event in events if event.type == "turn.end")
        assert end.payload["reason"] == "suspended"

        record = _assistant(stack.memory)
        assert record["reason"] == "suspended"
        assert record["narration_text"], (
            "this turn's model said nothing, so the acknowledgement is its narration"
        )
        assert record["narration_text"] + record["display_text"] == record["spoken_text"]

        views = [view for view in stack.memory.load_recent_turns(SESSION) if view.turn_id == turn_id]
        assert views, "the suspended turn is in the history"
        assert views[0].narration_text == record["narration_text"]


# T-AGT-03
async def test_a_completed_voice_turn_keeps_the_narration_out_of_the_answer(cfg, mcp_server):
    async with agent_stack(cfg, mcp_server, [Script(["The answer."])]) as stack:
        turn_id, _ = await _run_turn(stack, text="hi", source="voice")

        record = _assistant(stack.memory)
        assert record["display_text"] == "The answer."
        assert record["narration_text"] + record["display_text"] == record["spoken_text"]
        assert record["spoken_text"].endswith(record["display_text"])
        views = [view for view in stack.memory.load_recent_turns(SESSION) if view.turn_id == turn_id]
        assert views[0].narration_text == record["narration_text"]


# T-AGT-31
ACK = "I will look that up. "
DISPLAY_SHAPES = ["The answer. ", "The answer.\n", "", "   \n\t "]


@pytest.mark.parametrize("display", DISPLAY_SHAPES)
async def test_a_voice_turn_rebuilds_its_spoken_text_from_the_ack_and_the_answer(
    cfg, mcp_server, monkeypatch, display
):
    """`narration_text` is the whole ack, whatever whitespace the answer ends with."""
    async with agent_stack(cfg, mcp_server, [Script(["unused"])]) as stack:

        async def fake_close_turn(turn_id: str) -> str:
            return ACK

        monkeypatch.setattr(stack.narration, "close_turn", fake_close_turn)
        context = TurnContext(TurnRequest("user", "turn-finalize", SESSION, text="hi", source="voice"))
        context.display = [display] if display else []

        await stack.agent._finalize(context, "complete")

        record = _assistant(stack.memory)
        assert record["display_text"] == display
        assert record["narration_text"] == ACK, "the complete ack, never a slice of a stripped string"
        assert record["narration_text"] + record["display_text"] == record["spoken_text"]


# T-AGT-31
async def test_a_text_turn_does_not_speak_its_answer(cfg, mcp_server, monkeypatch):
    async with agent_stack(cfg, mcp_server, [Script(["unused"])]) as stack:

        async def fake_close_turn(turn_id: str) -> str:
            return ACK

        monkeypatch.setattr(stack.narration, "close_turn", fake_close_turn)
        context = TurnContext(TurnRequest("user", "turn-text", SESSION, text="hi", source="cli"))
        context.display = ["The answer. "]

        await stack.agent._finalize(context, "complete")

        record = _assistant(stack.memory)
        assert record["display_text"] == "The answer. "
        assert record["narration_text"] == ACK
        assert record["spoken_text"] == ACK, "only a voice turn speaks the answer"
