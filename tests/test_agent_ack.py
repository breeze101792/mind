"""Acknowledgement ownership: one owner per turn (ADR-0018)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

from mind.core.llm.mock import Script, ScriptToolCall
from support import agent_stack


async def _collect(bus, session: str, until, timeout: float = 5.0):
    sub = bus.subscribe(session)
    events = []
    async with asyncio.timeout(timeout):
        while True:
            event = await sub.next_event()
            events.append(event)
            if until(event):
                return events


def _assistant_record(cfg, session: str, turn_id: str) -> dict:
    path = cfg.data_dir / "sessions" / f"{session}.jsonl"
    records = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return [
        record
        for record in records
        if record.get("role") == "assistant" and record.get("turn_id") == turn_id
    ][-1]


def _acks(events) -> list:
    return [event for event in events if event.type == "narration" and event.payload["kind"] == "ack"]


# T-NAR-16
async def test_spoken_prefix_suppresses_the_ack(cfg, mcp_server):
    """T-NAR-16: the model already spoke, so a slow tool gets no acknowledgement."""
    scripts = [Script(["我幫你查一下。", ScriptToolCall("t.slow", {})]), Script(["done"])]
    async with agent_stack(cfg, mcp_server, scripts) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "n16", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="查一下", source="voice", session_id="n16")
        events = await collecting

    end = next(event for event in events if event.type == "turn.end")
    assert end.payload["reason"] == "suspended"
    assert _acks(events) == [], "the model said it was looking up: no acknowledgement may repeat it"

    record = _assistant_record(cfg, "n16", end.payload["turn_id"])
    assert record["narration_text"] == ""
    assert record["spoken_text"] == record["display_text"] == "我幫你查一下。"


# T-NAR-17
async def test_baseline_is_the_whole_turn_not_one_round(cfg, mcp_server):
    """T-NAR-17: text from an earlier round keeps the later round silent."""
    scripts = [
        Script(["先講一句。", ScriptToolCall("t.echo", {"x": "1"})]),
        Script([ScriptToolCall("t.slow", {})]),
    ]
    async with agent_stack(cfg, mcp_server, scripts) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "n17", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="go", source="voice", session_id="n17")
        events = await collecting

    end = next(event for event in events if event.type == "turn.end")
    assert end.payload["reason"] == "suspended"
    assert end.payload["tool_calls"] == 2, "both rounds must run for the baseline to matter"
    assert _acks(events) == [], "round one spoke for the turn, so round two stays silent"


# T-NAR-18
async def test_whitespace_prefix_still_gets_the_ack(cfg, mcp_server):
    """T-NAR-18: whitespace is silence, so the acknowledgement is spoken."""
    scripts = [Script(["  \n", ScriptToolCall("t.slow", {})]), Script(["done"])]
    async with agent_stack(cfg, mcp_server, scripts) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "n18", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="go", source="voice", session_id="n18")
        events = await collecting

    end = next(event for event in events if event.type == "turn.end")
    assert end.payload["reason"] == "suspended"
    assert len(_acks(events)) == 1


# T-NAR-19
async def test_inline_tool_after_speech_stays_silent(cfg, mcp_server):
    """T-NAR-19: an inline slow tool waits without adding an acknowledgement."""
    inline_cfg = replace(cfg, tools=replace(cfg.tools, inline=("t.slow",), inline_timeout_ms=5000))
    scripts = [Script(["我查一下。", ScriptToolCall("t.slow", {})]), Script(["結果"])]
    async with agent_stack(inline_cfg, mcp_server, scripts) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "n19", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="go", source="voice", session_id="n19")
        events = await collecting

    end = next(event for event in events if event.type == "turn.end")
    assert end.payload["reason"] == "complete"
    assert not any(event.type == "job.report" for event in events)
    assert _acks(events) == []


# T-NAR-20
async def test_inline_tool_without_speech_gets_one_ack(cfg, mcp_server):
    """T-NAR-20: an inline slow tool fills the silence, then answers in the same turn."""
    inline_cfg = replace(cfg, tools=replace(cfg.tools, inline=("t.slow",), inline_timeout_ms=5000))
    scripts = [Script([ScriptToolCall("t.slow", {})]), Script(["結果"])]
    async with agent_stack(inline_cfg, mcp_server, scripts) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "n20", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="go", source="voice", session_id="n20")
        events = await collecting

    end = next(event for event in events if event.type == "turn.end")
    assert end.payload["reason"] == "complete"
    assert not any(event.type == "job.report" for event in events)
    assert len(_acks(events)) == 1
