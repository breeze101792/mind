"""`turn.cancel` has four states to hit, and each one is a different action.

The frontend cancels whatever turn id it was playing, so the same message lands
on a thinking turn, a suspended one, a queued one, or one that is already over.
Only the first two still have work to stop; the last must be a no-op, and a turn
that was never queued must not leave a marker behind.
"""

from __future__ import annotations

import asyncio
import json

from mind.core import jobs as jobs_module
from mind.core.llm.mock import Script, ScriptToolCall

from support import agent_stack

SESSION = "cancel"


def _records(memory, session: str = SESSION) -> list[dict]:
    path = memory.session_path(session)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def _next(subscription, kind: str, *, timeout: float = 5.0):
    async with asyncio.timeout(timeout):
        while True:
            event = await subscription.next_event()
            if event.type == kind:
                return event


async def _collect(subscription, until, *, timeout: float = 5.0) -> list:
    events = []
    async with asyncio.timeout(timeout):
        while True:
            event = await subscription.next_event()
            events.append(event)
            if until(event):
                return events


async def _quiet(bus, session: str = SESSION, *, window: float) -> list:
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


# T-AGT-05
async def test_cancelling_a_thinking_turn_stops_the_stream(cfg, mcp_server):
    script = Script(["first part ", ("delay", 600), "second part"])
    async with agent_stack(cfg, mcp_server, [script]) as stack:
        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="hi", source="cli", session_id=SESSION)
        first = await _next(subscription, "assistant.delta")
        assert first.payload["turn_id"] == turn_id

        await stack.agent.cancel(SESSION, turn_id)

        events = await _collect(subscription, lambda event: event.type == "turn.end")
        end = next(event for event in events if event.type == "turn.end")
        assert end.payload["reason"] == "interrupted"
        assert end.payload["turn_id"] == turn_id

        record = [item for item in _records(stack.memory) if item.get("role") == "assistant"][-1]
        assert record["interrupted"] is True
        assert record["display_text"] == "first part ", "the rest of the stream must not arrive"


# T-AGT-05
async def test_cancelling_a_suspended_turn_cancels_its_job_and_never_reports(cfg, mcp_server, monkeypatch):
    # A runner that ignores the cancel signal is what `jobs.cancel` force-cancels
    # after the grace period; shorten the wait instead of sleeping two seconds.
    monkeypatch.setattr(jobs_module, "CANCEL_GRACE_S", 0.05)
    async with agent_stack(cfg, mcp_server, [Script([ScriptToolCall("t.slow", {})])]) as stack:
        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="look it up", source="voice", session_id=SESSION)
        end = await _next(subscription, "turn.end")
        assert end.payload["reason"] == "suspended"

        job_id = stack.agent._suspended[turn_id]
        await stack.agent.cancel(SESSION, turn_id)

        assert turn_id not in stack.agent._suspended, "the suspended turn is no longer cancellable"
        job = stack.jobs.get(job_id)
        assert job is not None
        assert job.state == "cancelled", "a runner that will not stop is force-cancelled"
        assert job.claimed_by_turn is not None, "the job result must not become a report turn"

        later = await _quiet(stack.bus, window=4 * cfg.narration.report_coalesce_ms / 1000)
        assert [event.type for event in later if event.type == "job.report"] == []
        assert [event.type for event in later if event.type == "turn.start"] == []
        assert [record for record in _records(stack.memory) if record.get("kind") == "report"] == []


# T-AGT-01
async def test_cancelling_a_queued_turn_drops_it_and_a_stranger_leaves_no_marker(cfg, mcp_server):
    async with agent_stack(cfg, mcp_server, [Script(["one ", ("delay", 500), "two"]), Script(["never"])]) as stack:
        subscription = stack.bus.subscribe(SESSION)
        first = await stack.agent.handle_input(text="first", source="cli", session_id=SESSION)
        await _next(subscription, "turn.start")

        second = await stack.agent.handle_input(text="second", source="cli", session_id=SESSION)
        assert second in stack.agent._queued[SESSION], "the second turn is waiting"

        await stack.agent.cancel(SESSION, second)
        assert stack.agent._cancelled_queued == {second}

        events = await _collect(subscription, lambda event: event.type == "turn.end")
        await asyncio.sleep(0.1)  # the worker must have skipped the dropped turn

        assert [event.payload["turn_id"] for event in events if event.type == "turn.start"] == [], (
            "the dropped turn must never start"
        )
        records = _records(stack.memory)
        assert [record for record in records if record.get("turn_id") == second] == []
        assert [record for record in records if record.get("turn_id") == first]
        assert stack.agent._cancelled_queued == set(), "the marker is consumed when the turn is dequeued"
        assert second not in stack.agent._queued.get(SESSION, set())

        # A turn id that was never queued must not grow the tombstone set.
        await stack.agent.cancel(SESSION, "never-queued")
        assert stack.agent._cancelled_queued == set()
        assert "never-queued" not in stack.agent._queued.get(SESSION, set())

        # And the session still works: the next turn runs normally.
        third = await stack.agent.handle_input(text="third", source="cli", session_id=SESSION)
        events = await _collect(subscription, lambda event: event.type == "turn.end")
        assert next(event for event in events if event.type == "turn.end").payload["reason"] == "complete"
        assert [record for record in _records(stack.memory) if record.get("turn_id") == third]


# T-AGT-28
async def test_a_turn_that_was_never_started_is_not_cancelled_silently(cfg, mcp_server):
    """The fourth branch: nothing is active, queued, suspended, or finished."""
    async with agent_stack(cfg, mcp_server, [Script(["answer"])]) as stack:
        await stack.agent.cancel(SESSION, "no-such-turn")
        assert stack.agent._cancelled_queued == set()
        assert stack.agent._queued.get(SESSION, set()) == set()
        assert stack.agent._suspended == {}

        turn_id = await stack.agent.handle_input(text="hi", source="cli", session_id=SESSION)
        subscription = stack.bus.subscribe(SESSION)
        events = await _collect(subscription, lambda event: event.type == "turn.end")
        assert next(event for event in events if event.type == "turn.end").payload["reason"] == "complete"
        assert [record for record in _records(stack.memory) if record.get("turn_id") == turn_id]
