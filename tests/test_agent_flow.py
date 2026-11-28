from __future__ import annotations

import asyncio
import json

from mind.core.llm.mock import MockProvider, Script, ScriptToolCall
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


async def test_user_can_talk_while_a_slow_tool_runs(cfg, mcp_server):
    provider = MockProvider(
        [
            Script([ScriptToolCall("t.slow2", {})]),
            Script(["quick answer"]),
            Script(["the slow result"]),
        ]
    )
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        sub = stack.bus.subscribe("s9")
        events = []
        await stack.agent.handle_input(text="look it up", source="voice", session_id="s9")
        async with asyncio.timeout(4.0):
            while not any(
                event.type == "turn.end" and event.payload["reason"] == "suspended" for event in events
            ):
                events.append(await sub.next_event())
        assert any(
            event.type == "narration" and event.payload["kind"] == "ack" for event in events
        ), "the acknowledgement must be spoken before the turn is suspended"

        await stack.agent.handle_input(text="never mind", source="voice", session_id="s9")
        async with asyncio.timeout(4.0):
            while not any(
                event.type == "assistant.end" and "quick answer" in event.payload["display_text"]
                for event in events
            ):
                events.append(await sub.next_event())
        answered = next(
            index
            for index, event in enumerate(events)
            if event.type == "assistant.end" and "quick answer" in event.payload["display_text"]
        )
        assert not any(event.type == "job.report" for event in events[:answered])


async def test_running_lookup_is_announced_to_the_model(cfg, mcp_server):
    provider = MockProvider(
        [Script([ScriptToolCall("t.slow2", {})]), Script(["還在查"])]
    )
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        await stack.agent.handle_input(text="look it up", source="voice", session_id="s10")
        await asyncio.sleep(0.3)
        await stack.agent.handle_input(text="is it done", source="voice", session_id="s10")
        await asyncio.sleep(0.3)
        second = provider.calls[1]
        assert any(
            message["role"] == "system" and "background lookup" in message["content"]
            for message in second
        )


async def test_voice_report_is_recorded_as_spoken(cfg, mcp_server):
    provider = MockProvider([Script([ScriptToolCall("t.slow2", {})]), Script(["查到了，明天多雲"])])
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        await stack.agent.handle_input(text="look it up", source="voice", session_id="s11")
        await asyncio.sleep(1.8)
        records = [
            json.loads(line)
            for line in (cfg.data_dir / "sessions" / "s11.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        report = [record for record in records if record.get("role") == "assistant" and record.get("kind") == "report"]
        assert report, records
        assert report[-1]["spoken_text"] == report[-1]["display_text"] != ""
        assert any(
            message["role"] == "system" and "one or two short sentences" in message["content"]
            for message in provider.calls[-1]
        )


async def test_user_turn_is_persisted_before_the_answer(cfg, mcp_server):
    async with agent_stack(cfg, mcp_server, [Script(["ok"])]) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "s5", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="remember this", source="cli", session_id="s5")
        await collecting
        records = (cfg.data_dir / "sessions" / "s5.jsonl").read_text(encoding="utf-8").splitlines()
        assert '"role":"user"' in records[0]
        assert '"role":"assistant"' in records[-1]


async def test_retrieved_memory_reaches_the_model(cfg, mcp_server):
    from mind.core.llm.mock import MockProvider

    provider = MockProvider([Script(["noted"])])
    async with agent_stack(cfg, mcp_server, provider=provider) as stack:
        stack.memory.write_note("tools", "編輯器", "使用者固定用 neovim。")
        collecting = asyncio.create_task(
            _collect(stack.bus, "s6", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="我的編輯器是什麼", source="cli", session_id="s6")
        await collecting

    first_call = provider.calls[0]
    memory_blocks = [m["content"] for m in first_call if m["role"] == "system"]
    assert any("Excerpts from earlier sessions" in block for block in memory_blocks)
    assert any("neovim" in block for block in memory_blocks)
    assert any("note:tools" in block for block in memory_blocks)


async def test_report_turn_emits_its_own_event_pair(cfg, mcp_server):
    async with agent_stack(
        cfg, mcp_server, [Script([ScriptToolCall("t.slow", {})]), Script(["reported"])]
    ) as stack:
        sub = stack.bus.subscribe("s7")
        await stack.agent.handle_input(text="go", source="cli", session_id="s7")
        events = []
        async with asyncio.timeout(5.0):
            while True:
                event = await sub.next_event()
                events.append(event)
                if event.type == "job.report":
                    break

    report_turn = next(e for e in events if e.type == "job.report").payload["turn_id"]
    assistant = next(e for e in events if e.type == "assistant.end" and e.payload.get("kind") == "report")
    turn_end = next(e for e in events if e.type == "turn.end" and e.payload.get("turn_id") == report_turn)
    assert assistant.payload["turn_id"] == report_turn == turn_end.payload["turn_id"]
    assert turn_end.payload["reason"] == "complete"
    assert events.index(assistant) < events.index(turn_end) < events.index(
        next(e for e in events if e.type == "job.report")
    )


async def test_long_job_speaks_one_progress_line(cfg, mcp_server):
    async with agent_stack(
        cfg, mcp_server, [Script([ScriptToolCall("t.slow2", {})]), Script(["done"])]
    ) as stack:
        sub = stack.bus.subscribe("s8")
        await stack.agent.handle_input(text="go", source="cli", session_id="s8")
        events = []
        async with asyncio.timeout(8.0):
            while True:
                event = await sub.next_event()
                events.append(event)
                if event.type == "job.report":
                    break

    progress = [
        event for event in events if event.type == "narration" and event.payload.get("kind") == "progress"
    ]
    assert 1 <= len(progress) <= 2


async def test_budget_exhaustion_still_says_something(cfg, mcp_server):
    from mind.core.llm.mock import MockProvider

    looping = MockProvider([Script([ScriptToolCall("t.echo", {"x": "1"})])])
    async with agent_stack(cfg, mcp_server, provider=looping) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "s9", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="loop", source="voice", session_id="s9")
        events = await collecting

    end = next(event for event in events if event.type == "turn.end")
    assert end.payload["reason"] == "budget"
    assistant = next(event for event in events if event.type == "assistant.end")
    assert assistant.payload["spoken_text"].strip()


async def test_voice_turn_sends_no_token_cap_by_default(cfg, mcp_server):
    from dataclasses import replace

    from mind.core.llm.mock import MockProvider

    provider = MockProvider([Script(["ok"])])
    no_cap = replace(cfg, audio=replace(cfg.audio, voice_max_tokens=0))
    async with agent_stack(no_cap, mcp_server, provider=provider) as stack:
        collecting = asyncio.create_task(
            _collect(stack.bus, "s10", lambda event: event.type == "turn.end")
        )
        await asyncio.sleep(0)
        await stack.agent.handle_input(text="hi", source="voice", session_id="s10")
        await collecting

    assert provider.kwargs[0]["max_tokens"] is None, (
        "a thinking model spends the cap on reasoning and returns an empty answer"
    )


async def test_run_tools_returns_the_tool_pair_as_one_shrinkable_unit(cfg, mcp_server):
    """ADR-0022: `_run_tools` returns the unit instead of mutating the message list."""
    from mind.core.agent import TurnContext, TurnRequest
    from mind.core.llm.base import ToolCall

    async with agent_stack(cfg, mcp_server, [Script(["ok"])]) as stack:
        request = TurnRequest(
            kind="user", turn_id="turn-x", session_id="s-run", text="go", source="cli"
        )
        context = TurnContext(request)
        stack.memory.active_session = "s-run"
        outcome, unit = await stack.agent._run_tools(
            context, (ToolCall("call-1", "t.echo", {"x": "42"}),)
        )

    assert outcome == "continue"
    assert unit is not None
    assert unit.label == "tools-0"
    assert unit.policy == "shrink"
    assistant, tool = unit.messages
    assert assistant["role"] == "assistant"
    assert assistant["tool_calls"] == [
        {
            "id": "call-1",
            "type": "function",
            "function": {"name": "t.echo", "arguments": '{"x": "42"}'},
        }
    ]
    assert tool["role"] == "tool"
    assert tool["tool_call_id"] == "call-1"
    assert tool["name"] == "t.echo"
    assert tool["content"] == "echo:42"
