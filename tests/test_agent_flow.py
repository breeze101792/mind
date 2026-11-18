from __future__ import annotations

import asyncio

from mind.core.llm.mock import Script, ScriptToolCall
from support import agent_stack


async def _collect(bus, session: str, until, timeout: float = 4.0):
    sub = bus.subscribe(session)
    events = []
    async with asyncio.timeout(timeout):
        while True:
            event = await sub.next_event()
            events.append(event)
            if until(event):
                return events


async def test_plain_turn_streams_and_persists(cfg, mcp_server):
    async with agent_stack(cfg, mcp_server, [Script(["hello ", "world"])]) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "s1", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="hi", source="cli", session_id="s1")
        events = await collecting
        end = next(event for event in events if event.type == "turn.end")
        assert end.payload["reason"] == "complete"


async def test_fast_tool_call_runs_inline_without_report(cfg, mcp_server):
    async with agent_stack(
        cfg, mcp_server, [Script([ScriptToolCall("t.echo", {"x": "42"})]), Script(["the answer"])]
    ) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "s2", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="go", source="cli", session_id="s2")
        events = await collecting
        assert any(event.type == "tool.call" for event in events)
        assistant = next(event for event in events if event.type == "assistant.end")
        assert "the answer" in assistant.payload["display_text"]
        await asyncio.sleep(0.2)
        assert not any(event.type == "job.report" for event in events)


async def test_slow_tool_suspends_then_reports(cfg, mcp_server):
    async with agent_stack(
        cfg, mcp_server, [Script([ScriptToolCall("t.slow", {})]), Script(["reported result"])]
    ) as stack:
        sub = stack.bus.subscribe("s3")
        await stack.agent.handle_input(text="go", source="cli", session_id="s3")
        events = []
        async with asyncio.timeout(5.0):
            while True:
                event = await sub.next_event()
                events.append(event)
                if event.type == "job.report":
                    break

        suspended = next(event for event in events if event.type == "turn.end")
        assert suspended.payload["reason"] == "suspended"
        narration = [event for event in events if event.type == "narration"]
        assert narration, "an acknowledgement must be spoken"
        report = next(event for event in events if event.type == "job.report")
        assert report.payload["text"]
        assert len(report.payload["job_ids"]) == 1

        records = (cfg.data_dir / "sessions" / "s3.jsonl").read_text(encoding="utf-8").splitlines()
        assert any('"reason":"suspended"' in line for line in records)


async def test_suspended_record_contains_ack(cfg, mcp_server):
    async with agent_stack(
        cfg, mcp_server, [Script([ScriptToolCall("t.slow", {})]), Script(["done"])]
    ) as stack:
        await stack.agent.handle_input(text="go", source="cli", session_id="s4")
        await asyncio.sleep(1.0)
        records = (cfg.data_dir / "sessions" / "s4.jsonl").read_text(encoding="utf-8")
        assert '"spoken_text":"' in records
        assert '"reason":"suspended"' in records
