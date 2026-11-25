"""Report merging behind the input gate (ADR-0015).

One test per rollback path in `agent-loop.md`「報告合併」: the queue refusing
the adopted batch, a merged turn cancelled before any text, a merged turn that
ends in `reason=error`, one that suspends on its own slow tool, one that is
tombstoned while still queued, and one whose finalise throws (a failed context
build, a failed record write). The positive path (adoption into one `user`
turn), the two ways a batch is released without a following `input.text`, and
a stale coalesce flush that must not take a newer batch are covered too.

Everything is driven with tiny config values (coalesce 10 ms, hold 0–50 ms) and
the bus; the pending batch itself is asserted through what the next turn or
report says, never by reading `_pending_reports`.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace

from mind.core.jobs import JobResult
from mind.core.llm.base import Done, TextDelta
from mind.core.llm.mock import MockProvider, Script, ScriptToolCall

from support import agent_stack

SESSION = "reports"
REPORT_ID = "01REPORT00000000000000000000"
BRIEF = "台北市 2026-11-21 天氣"
SOURCE = "中央氣象署"
ANSWER = "明天多雲，氣溫約 14 度。"
TERMINAL = ("done", "failed", "cancelled", "orphaned")
ACCEPTED = "reports-accepted"
REJECTED = "reports-rejected"


class _PayloadRunner:
    """Returns a fixed result, so a job can finish without a model or a tool."""

    kind = "tool"

    def __init__(self, result: JobResult) -> None:
        self._result = result

    async def run(self, job, ctx) -> JobResult:
        return self._result


def _spawn_result(**overrides: object) -> JobResult:
    structured: dict[str, object] = {
        "brief": BRIEF,
        "summary": "乾冷多雲，降雨機率低，氣溫約 14–20°C。",
        "sources": [{"name": SOURCE, "url": "https://www.cwa.gov.tw/"}],
        "unresolved": ["降雨機率百分比"],
        "partial": True,
        "report_id": REPORT_ID,
        "fetched": [{"tool": "web.fetch", "target": "https://www.cwa.gov.tw/", "ok": True}],
    }
    structured.update(overrides)
    item = {
        "call_id": "call-1",
        "name": "subagent.spawn",
        "ok": True,
        "bytes": 1024,
        "content": "raw spawn json",
        "structured": structured,
        "error": None,
    }
    return JobResult(True, "job summary", [item], partial=True)


def _fast(cfg, *, coalesce: int = 10, hold: int = 60000):
    return replace(
        cfg,
        narration=replace(
            cfg.narration, report_coalesce_ms=coalesce, report_hold_max_ms=hold
        ),
    )


async def _settle(times: int = 4) -> None:
    """Let the callbacks a transition schedules run."""
    for _ in range(times):
        await asyncio.sleep(0)


async def _create_finished(stack, session: str, result: JobResult, *, frontend: str = "cli"):
    """A finished job that `wait()` never claimed, so `job_finished` sees it."""
    job = await stack.jobs.create(
        session_id=session,
        turn_id="turn-x",
        title="job",
        runner=_PayloadRunner(result),
        frontend=frontend,
    )
    async with asyncio.timeout(3.0):
        while job.state not in TERMINAL:
            await asyncio.sleep(0.005)
    await _settle()
    return job


def _records(stack, session: str = SESSION) -> list[dict]:
    path = stack.memory.session_path(session)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _assistant_for(stack, turn_id: str, session: str = SESSION) -> dict:
    records = [
        record
        for record in _records(stack, session)
        if record.get("role") == "assistant" and record.get("turn_id") == turn_id
    ]
    assert len(records) == 1, records
    return records[0]


async def _collect(subscription, until, *, timeout: float = 5.0) -> list:
    events: list = []
    async with asyncio.timeout(timeout):
        while True:
            event = await subscription.next_event()
            events.append(event)
            if until(event):
                return events


async def _next_type(subscription, kind: str, *, timeout: float = 5.0):
    async with asyncio.timeout(timeout):
        while True:
            event = await subscription.next_event()
            if event.type == kind:
                return event


async def _quiet(bus, session: str = SESSION, *, window: float = 0.2) -> list:
    subscription = bus.subscribe(session)
    try:
        return await _drain(subscription, window=window)
    finally:
        bus.unsubscribe(subscription)


async def _drain(subscription, *, window: float = 0.2) -> list:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + window
    seen: list = []
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return seen
        try:
            seen.append(await asyncio.wait_for(subscription.next_event(), remaining))
        except TimeoutError:
            return seen


class _SilentProvider:
    """Holds the first stream open with no text until it is cancelled; answers later."""

    def __init__(self, answer: str) -> None:
        self._answer = answer
        self.entered = asyncio.Event()
        self.calls = 0

    async def stream(self, messages, tools=None, *, cancel=None, **kwargs):
        self.calls += 1
        if self.calls > 1:
            yield TextDelta(self._answer)
            yield Done("complete")
            return
        self.entered.set()
        assert cancel is not None
        await cancel.wait()
        yield Done("cancelled")


class _FailingProvider:
    """The first stream fails before any text; later streams answer."""

    def __init__(self, answer: str) -> None:
        self._answer = answer
        self.calls = 0

    async def stream(self, messages, tools=None, *, cancel=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            yield Done("error")
            return
        yield TextDelta(self._answer)
        yield Done("complete")


class _HoldingProvider:
    """Every turn blocks on `release`, so the worker can be kept busy."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.entered = asyncio.Event()
        self.calls = 0

    async def stream(self, messages, tools=None, *, cancel=None, **kwargs):
        self.calls += 1
        self.entered.set()
        yield TextDelta("holding")
        await self.release.wait()
        yield Done("complete")


class _TextThenHoldProvider:
    """Streams one phrase, then waits for the cancel that interrupts the turn."""

    def __init__(self, text: str) -> None:
        self._text = text
        self.calls = 0

    async def stream(self, messages, tools=None, *, cancel=None, **kwargs):
        self.calls += 1
        yield TextDelta(self._text)
        assert cancel is not None
        await cancel.wait()
        yield Done("cancelled")


def _reported(events: list) -> list:
    return [event for event in events if event.type == "job.report"]


def _await_report(subscription) -> asyncio.Task:
    return asyncio.create_task(_collect(subscription, lambda event: event.type == "job.report"))


def _end_reason(events: list) -> str:
    return next(event for event in events if event.type == "turn.end").payload["reason"]


# T-AGT-32
async def test_a_job_finishing_while_the_user_speaks_stays_in_the_batch(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        first = await _create_finished(stack, SESSION, _spawn_result())

        held = await _quiet(stack.bus, window=0.2)
        assert [event.type for event in held if event.type in ("turn.start", "job.report")] == [], (
            "a finished job must not start a report turn while the user is capturing"
        )

        second = await _create_finished(stack, SESSION, _spawn_result())
        held = await _quiet(stack.bus, window=0.2)
        assert [event.type for event in held if event.type in ("turn.start", "job.report")] == [], (
            "a second finished job joins the held batch instead of starting a turn"
        )

        # Both jobs were held: opening the gate reports them as one batch, in
        # the order they finished.
        subscription = stack.bus.subscribe(SESSION)
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting

    report = _reported(events)[0]
    assert report.payload["job_ids"] == [first.job_id, second.job_id]


# T-AGT-33
async def test_the_next_input_adopts_the_batch_into_one_user_turn(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script(["hello there"]), Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        # A prior exchange, so the report block has history to sit behind.
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        await stack.agent.handle_input(text="hi", source="cli", session_id=SESSION)
        async with asyncio.timeout(5.0):
            while not _records(stack):
                await asyncio.sleep(0.005)
            while _records(stack)[-1].get("role") != "assistant":
                await asyncio.sleep(0.005)

        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        collecting = asyncio.create_task(_collect(subscription, lambda event: event.type == "turn.end"))
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting
        after = await _quiet(stack.bus, window=0.2)

    assert [event for event in events if event.type == "turn.start" and event.payload["kind"] == "user"]
    assert len([event for event in events if event.type == "turn.start"]) == 1
    assert not _reported(events) and not _reported(after), "a merged turn must not emit job.report"

    end = next(event for event in events if event.type == "turn.end")
    assert end.payload["reason"] == "complete"

    messages = provider.calls[-1]
    # `_run_turn` writes the user record before building the context, so the
    # current message appears twice: once in the loaded history, once last.
    assert messages[-1] == {"role": "user", "content": "weather?"}
    block = messages[-2]
    assert block["role"] == "system", "the report block is the message right before the user's"
    assert "結論: 乾冷多雲" in str(block["content"])
    assert "Answer the user first" in str(block["content"])
    assert f"來源: {SOURCE}" in str(block["content"])
    assert sum(1 for message in messages if "結論: 乾冷多雲" in str(message.get("content", ""))) == 1
    seeded = next(
        index
        for index, message in enumerate(messages)
        if message["role"] == "assistant" and message["content"] == "hello there"
    )
    assert seeded < len(messages) - 2, "the seeded exchange is the history before the block"

    record = _assistant_for(stack, turn_id)
    assert record["kind"] == "user"
    assert record["report_ids"] == [REPORT_ID]
    assert record["display_text"].endswith("依子代理所述，來源：中央氣象署。")
    assert job.delivered is True


# T-AGT-34
async def test_a_full_queue_puts_the_adopted_batch_back_in_order(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = _HoldingProvider()
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        subscription = stack.bus.subscribe(SESSION)

        # One active turn keeps the worker busy; the five that follow fill the
        # queue to MAX_QUEUE without ever starting.
        await stack.agent.handle_input(text="hold", source="cli", session_id=SESSION)
        await _next_type(subscription, "turn.start")
        for index in range(5):
            await stack.agent.handle_input(text=f"queued {index}", source="cli", session_id=SESSION)

        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        first = await _create_finished(stack, SESSION, _spawn_result())
        second = await _create_finished(stack, SESSION, _spawn_result())

        rejected = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        events = await _drain(subscription, window=0.15)
        assert isinstance(rejected, str) and rejected, "the ack contract still returns a turn id"
        assert any(
            event.type == "error" and event.payload.get("code") == "ERR-AGT-006" for event in events
        ), "the queue rejects the merged turn with ERR-AGT-006"
        seen = {event.payload.get("turn_id") for event in events if "turn_id" in event.payload}
        assert rejected not in seen

        # Both jobs stayed in the batch: the retry reports them in order.
        subscription = stack.bus.subscribe(SESSION)
        collecting = _await_report(subscription)
        provider.release.set()
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting

    report = _reported(events)[0]
    assert report.payload["job_ids"] == [first.job_id, second.job_id]


# T-AGT-35
async def test_a_merged_turn_cancelled_before_any_text_puts_the_batch_back(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = _SilentProvider(answer=ANSWER)
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        await _next_type(subscription, "turn.start")
        await provider.entered.wait()

        await stack.agent.cancel(SESSION, turn_id)
        events = await _collect(subscription, lambda event: event.type == "turn.end")
        assert _end_reason(events) == "interrupted"
        await _settle()

        held = await _quiet(stack.bus, window=0.2)
        assert not _reported(events) and not _reported(held)

        record = _assistant_for(stack, turn_id)
        assert record["display_text"] == "", "the cancel arrived before any text"
        assert "report_ids" not in record, "the cancelled turn did not report the batch"
        assert job.delivered is False

        # The batch came back: releasing the gate reports it.
        subscription = stack.bus.subscribe(SESSION)
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting

    report = _reported(events)[0]
    assert report.payload["job_ids"] == [job.job_id]
    assert report.payload["text"]
    assert job.delivered is True


# T-AGT-36
async def test_a_merged_turn_that_ends_in_error_puts_the_batch_back(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = _FailingProvider(answer=ANSWER)
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        collecting = asyncio.create_task(_collect(subscription, lambda event: event.type == "turn.end"))
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting
        assert next(event for event in events if event.type == "turn.end").payload["reason"] == "error"

        record = _assistant_for(stack, turn_id)
        assert record["display_text"].strip(), "the fallback sentence is generated"
        assert "依子代理所述" not in record["display_text"], "a fallback sentence is not a report"
        assert "report_ids" not in record
        assert job.delivered is False

        # The batch came back for a standalone report turn.
        report = await _next_type(subscription, "job.report")

    assert report.payload["job_ids"] == [job.job_id]
    assert report.payload["text"]
    assert provider.calls >= 2, "the report turn called the model again"


# T-AGT-37
async def test_a_merged_turn_that_suspends_puts_the_batch_back_without_delivering(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ScriptToolCall("t.slow", {})]), Script(["查到了"])])
    async with agent_stack(fast, mcp_server, provider=provider, frontends=lambda: 0) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        events = await _collect(subscription, lambda event: event.type == "turn.end")
        assert _end_reason(events) == "suspended"
        await _settle()

        held = await _quiet(stack.bus, window=0.6)
        assert not _reported(events) and not _reported(held)
        outbox = fast.data_dir / "outbox"
        assert list(outbox.glob("*.json")) == [], "a suspended merged turn never writes the outbox"

        record = _assistant_for(stack, turn_id)
        assert "report_ids" not in record
        assert job.delivered is False

        # The batch came back; the slow job that suspended the merged turn
        # joined it. The original job is reported when the gate opens.
        subscription = stack.bus.subscribe(SESSION)
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting

    report = _reported(events)[0]
    assert job.job_id in report.payload["job_ids"]
    assert report.payload["text"]


# T-AGT-38
async def test_a_hold_cap_of_zero_queues_a_report_turn_while_capturing(cfg, mcp_server):
    """The cap expiring is the degraded path ADR-0015 allows while capturing.

    The gate is closed and never opened here, so the only way a `report` turn
    can run is the cap having expired. The worker's pre-model gate check must
    let it through (`hold_expired`), otherwise the batch is put back and this
    time out.
    """
    fast = _fast(cfg, coalesce=10, hold=0)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        try:
            events = await asyncio.wait_for(_await_report(subscription), 1.0)
        except TimeoutError:
            raise AssertionError(
                "the hold cap expired while capturing but no report turn was produced"
            ) from None

    report = _reported(events)[0]
    assert report.payload["job_ids"] == [job.job_id]
    assert report.payload["text"]
    assert not [record for record in _records(stack) if record.get("role") == "user"], (
        "no user turn happened; the cap alone produced the report turn"
    )


# T-AGT-39
async def test_releasing_the_gate_without_input_still_reports(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())
        held = await _quiet(stack.bus, window=0.2)
        assert not _reported(held)

        subscription = stack.bus.subscribe(SESSION)
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting
        assert not any(
            event.type == "turn.start" and event.payload.get("kind") == "user" for event in events
        )

    report = _reported(events)[0]
    assert report.payload["job_ids"] == [job.job_id]
    assert report.payload["text"]
    assert not any(
        record.get("role") == "user" for record in _records(stack)
    ), "no user turn happened, only the report turn"


# T-AGT-40
async def test_a_queued_report_turn_is_put_back_if_the_gate_closes_first(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = _HoldingProvider()
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        subscription = stack.bus.subscribe(SESSION)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        await stack.agent.handle_input(text="hold", source="cli", session_id=SESSION)
        await _next_type(subscription, "turn.start")

        job = await _create_finished(stack, SESSION, _spawn_result())
        # The worker is busy, so the coalesced report turn is queued while the
        # gate is still open. Give the coalesce window time to elapse.
        await asyncio.sleep(0.1)
        stack.agent.note_input_state(session_id=SESSION, capturing=True)

        provider.release.set()
        events = await _quiet(stack.bus, window=0.4)
        assert provider.calls == 1, "the worker must not call the model for the held report turn"
        assert not _reported(events)
        assert not any(
            event.type == "turn.start" and event.payload.get("kind") == "report" for event in events
        ), "a report turn restored at the gate must not start"

        # The batch came back; reopening the gate reports it.
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting

    report = _reported(events)[0]
    assert report.payload["job_ids"] == [job.job_id]


# T-AGT-41
async def test_the_batch_is_only_recorded_when_the_turn_accepts_it(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider(
        [Script([ANSWER]), Script([ScriptToolCall("t.slow", {})])]
    )
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        accepted_job = await _accepted_voice_merge(
            stack, "accepted", text="weather?", session=ACCEPTED
        )
        merged = _assistant_for(stack, accepted_job.turn, ACCEPTED)
        assert merged["kind"] == "user"
        assert merged["report_ids"] == [REPORT_ID]
        assert merged["display_text"].endswith("依子代理所述，來源：中央氣象署。")
        assert "依子代理所述" in merged["spoken_text"]
        assert accepted_job.job.delivered is True
        system = "\n".join(
            str(message.get("content", ""))
            for message in provider.calls[0]
            if message["role"] == "system"
        )
        assert "Say what matters, not how you found it" not in system
        assert "one or two short sentences" in system

        # The same shape, but the merged turn suspends: none of the three is
        # written and `kind` is still `user`.
        stack.agent.note_input_state(session_id=REJECTED, capturing=True)
        rejected = await _create_finished(stack, REJECTED, _spawn_result())
        subscription = stack.bus.subscribe(REJECTED)
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=REJECTED)
        events = await _collect(subscription, lambda event: event.type == "turn.end")
        assert _end_reason(events) == "suspended"
        await _settle()

        rolled_back = _assistant_for(stack, turn_id, REJECTED)
        assert rolled_back["kind"] == "user"
        assert "report_ids" not in rolled_back
        assert "依子代理所述" not in rolled_back["display_text"]
        assert rejected.delivered is False


class _VoiceMerge:
    def __init__(self, *, turn: str, job: object) -> None:
        self.turn = turn
        self.job = job


async def _accepted_voice_merge(stack, label: str, *, text: str, session: str) -> _VoiceMerge:
    """A voice merged turn that keeps the batch; the context is provider.calls[0]."""
    stack.agent.note_input_state(session_id=session, capturing=True)
    job = await _create_finished(stack, session, _spawn_result(), frontend="voice")
    subscription = stack.bus.subscribe(session)
    collecting = asyncio.create_task(_collect(subscription, lambda event: event.type == "turn.end"))
    turn_id = await stack.agent.handle_input(text=text, source="voice", session_id=session)
    stack.agent.note_input_state(session_id=session, capturing=False)
    events = await collecting
    assert _end_reason(events) == "complete", label
    return _VoiceMerge(turn=turn_id, job=job)


# T-AGT-42
async def test_a_text_merged_turn_speaks_only_the_narration(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        collecting = asyncio.create_task(_collect(subscription, lambda event: event.type == "turn.end"))
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        await collecting

        record = _assistant_for(stack, turn_id)
        assert record["spoken_text"] == record["narration_text"]
        assert ANSWER not in record["spoken_text"], "a text turn does not speak its answer"
        assert ANSWER in record["display_text"]
        assert "結論: 乾冷多雲" in "\n".join(
            str(message.get("content", "")) for message in provider.calls[0]
        )
        assert job.delivered is True


# T-AGT-43
async def test_a_queued_merged_turn_tombstoned_before_it_starts_puts_the_batch_back(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = _HoldingProvider()
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        subscription = stack.bus.subscribe(SESSION)
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        await stack.agent.handle_input(text="hold", source="cli", session_id=SESSION)
        await _next_type(subscription, "turn.start")

        job = await _create_finished(stack, SESSION, _spawn_result())
        merged = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        await stack.agent.cancel(SESSION, merged)

        provider.release.set()
        events = await _quiet(stack.bus, window=0.4)
        seen = {event.payload.get("turn_id") for event in events if "turn_id" in event.payload}
        assert merged not in seen
        assert [record for record in _records(stack) if record.get("turn_id") == merged] == []
        assert job.delivered is False

        # The batch came back; reopening the gate reports it.
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting

    report = _reported(events)[0]
    assert report.payload["job_ids"] == [job.job_id]


# T-AGT-44
async def test_a_standalone_report_with_no_frontend_still_reaches_the_outbox(cfg, mcp_server):
    """The report must survive a session nobody is listening to.

    `frontends` is 0, which is the only case where `_close_reports` writes the
    outbox; a merged turn deliberately never does (T-AGT-37).
    """
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider, frontends=lambda: 0) as stack:
        subscription = stack.bus.subscribe(SESSION)
        job = await _create_finished(stack, SESSION, _spawn_result())
        events = await _collect(subscription, lambda event: event.type == "job.report")

        outbox = sorted((fast.data_dir / "outbox").glob("*.json"))
        assert len(outbox) == 1, outbox
        item = json.loads(outbox[0].read_text(encoding="utf-8"))

        report = _reported(events)[0]
        record = _assistant_for(stack, report.payload["turn_id"])

    assert report.payload["job_ids"] == [job.job_id]
    assert report.payload["text"]
    assert item["text"] == report.payload["text"], "the outbox repeats what the report turn said"
    assert "中央氣象署" in item["text"], "the source clause is part of the delivered text"
    assert item["job_ids"] == [job.job_id]
    assert item["session_id"] == SESSION
    assert job.delivered is True
    assert record["kind"] == "report"
    assert record["report_ids"] == [REPORT_ID]


# T-AGT-45
async def test_budget_and_interrupted_with_text_keep_the_batch(cfg, mcp_server):
    """The two reasons the design deliberately does not roll back.

    `budget` and an `interrupted` turn that already streamed text both leave
    the model having seen the report block and the user having heard part of
    the answer, so putting the batch back would say it twice.
    """
    fast = _fast(cfg, coalesce=10)
    window = 10 * fast.narration.report_coalesce_ms / 1000

    # A model that only ever asks for another tool burns the round budget.
    looping = MockProvider([Script([ScriptToolCall("t.echo", {"x": "1"})])])
    async with agent_stack(fast, mcp_server, provider=looping, frontends=lambda: 0) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())
        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        events = await _collect(subscription, lambda event: event.type == "turn.end", timeout=10.0)
        assert _end_reason(events) == "budget"

        record = _assistant_for(stack, turn_id)
        assert record["kind"] == "user"
        assert record["display_text"].strip(), "the budget fallback is the answer"
        assert record["report_ids"] == [REPORT_ID]
        assert "依子代理所述" not in record["display_text"]
        assert job.delivered is True

        late = await _quiet(stack.bus, window=window)
        assert not _reported(late), "a budget turn keeps the batch; it is not retried"
        assert not any(
            event.type == "turn.start" and event.payload.get("kind") == "report" for event in late
        )
        assert list((fast.data_dir / "outbox").glob("*.json")) == []

    # The same, for a cancel that lands after some text has streamed.
    provider = _TextThenHoldProvider("我查到了一半")
    async with agent_stack(fast, mcp_server, provider=provider, frontends=lambda: 0) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())
        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        await _next_type(subscription, "assistant.delta")

        await stack.agent.cancel(SESSION, turn_id)
        events = await _collect(subscription, lambda event: event.type == "turn.end")
        assert _end_reason(events) == "interrupted"

        record = _assistant_for(stack, turn_id)
        assert record["display_text"] == "我查到了一半"
        assert record["report_ids"] == [REPORT_ID]
        assert job.delivered is True

        late = await _quiet(stack.bus, window=window)
        assert not _reported(late), "a partial answer already contains the outcome"
        assert not any(
            event.type == "turn.start" and event.payload.get("kind") == "report" for event in late
        )
        assert list((fast.data_dir / "outbox").glob("*.json")) == []


# T-AGT-46
async def test_a_failed_context_build_puts_the_batch_back(cfg, mcp_server, monkeypatch):
    """`_build_messages()` throwing must not look like a delivered report.

    The turn still ends `reason=error` with the fallback sentence written, so
    the record alone would suggest a report; only the batch says otherwise.
    """
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        original = stack.memory.load_recent_turns
        failures = 1

        def flaky(session_id: str, max_turns: int = 40):
            nonlocal failures
            if failures:
                failures -= 1
                raise OSError("session file unreadable")
            return original(session_id, max_turns)

        monkeypatch.setattr(stack.memory, "load_recent_turns", flaky)

        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        events = await _collect(subscription, lambda event: event.type == "turn.end")
        assert _end_reason(events) == "error"
        await _settle()

        assert not _reported(events), "a turn that never built its context cannot have reported"
        assert job.delivered is False
        record = _assistant_for(stack, turn_id)
        assert record["reason"] == "error"
        assert "report_ids" not in record
        assert provider.calls == [], "the model is never reached"

        # The batch went back: the gate release reports the same job, once.
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting

    report = _reported(events)[0]
    assert report.payload["job_ids"] == [job.job_id]
    assert report.payload["text"]
    assert job.delivered is True


# T-AGT-47
async def test_a_failed_record_write_restores_the_batch_exactly_once(cfg, mcp_server, monkeypatch):
    """A record write that fails after the batch was taken restores it once.

    `_finalize` restores and marks the request `settled`; the worker's handler
    must not restore again, or the report would carry the job id twice.
    """
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        original = stack.memory.append_turn
        failures = 1

        async def flaky(session_id: str, record: dict):
            nonlocal failures
            if failures and record.get("role") == "assistant":
                failures -= 1
                raise OSError("disk full")
            return await original(session_id, record)

        monkeypatch.setattr(stack.memory, "append_turn", flaky)

        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        turn_id = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        # No `turn.end`: `_finalize` raised before publishing it.
        events = await _collect(
            subscription,
            lambda event: event.type == "error"
            and event.payload.get("code") == "ERR-AGT-001",
        )
        await _settle()

        assert not _reported(events), "a turn whose record was not written has not reported"
        assert job.delivered is False
        assert [item for item in _records(stack) if item.get("role") == "assistant"] == []
        assert [item for item in _records(stack) if item.get("turn_id") == turn_id] == []

        # `append_turn` works again: the retried report is the only one.
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        report_events = await collecting
        late = await _drain(subscription, window=0.2)

    reports = _reported(events + report_events + late)
    assert len(reports) == 1, "the retried report turn is the only job.report"
    report = reports[0]
    assert report.payload["job_ids"] == [job.job_id], "the batch was restored once, not twice"
    assert report.payload["text"]
    assert job.delivered is True
    record = _assistant_for(stack, report.payload["turn_id"])
    assert record["kind"] == "report"


# T-AGT-48
async def test_a_stale_flush_never_takes_a_newer_batch(cfg, mcp_server):
    """A flush whose deadline already expired must not report a batch it never watched.

    A's flush is waiting for the gate to open. While it waits, `input.text`
    adopts A and a second job finishes into the now-empty batch. The stale
    flush's deadline (measured from A) expires first: it must notice that the
    batch it watched is gone, not hand B an expired cap.
    """
    hold = 600
    gap = hold - 200
    window = hold // 6
    fast = _fast(cfg, coalesce=10, hold=hold)
    provider = MockProvider([Script(["ok"]), Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        subscription = stack.bus.subscribe(SESSION)
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        first = await _create_finished(stack, SESSION, _spawn_result())
        armed = time.monotonic()
        # Let the armed flush leave its registry entry and enter the gate wait.
        await asyncio.sleep(3 * fast.narration.report_coalesce_ms / 1000)

        merged = await stack.agent.handle_input(text="hi", source="cli", session_id=SESSION)
        await _collect(
            subscription,
            lambda event: event.type == "turn.end" and event.payload.get("turn_id") == merged,
        )
        assert first.delivered is True

        # B finishes well inside A's cap, so the stale flush's deadline fires
        # while B is still in the batch; B's own cap lies past the window.
        left = armed + gap / 1000 - time.monotonic()
        if left > 0:
            await asyncio.sleep(left)
        second = await _create_finished(stack, SESSION, _spawn_result())

        left = armed + hold / 1000 - time.monotonic()
        if left > 0:
            await asyncio.sleep(left)
        closed = await _drain(subscription, window=window / 1000)
        assert not _reported(closed), "the stale flush took B with A's expired deadline"
        assert not [
            event
            for event in closed
            if event.type == "turn.start" and event.payload.get("kind") == "report"
        ], "a report turn for B may not start while the gate is closed"
        assert second.delivered is False

        # Opening the gate lets B's own flush report it, exactly once.
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting
        late = await _drain(subscription, window=0.2)

    reports = _reported(events + late)
    assert len(reports) == 1, "B is reported exactly once"
    assert reports[0].payload["job_ids"] == [second.job_id]
    assert reports[0].payload["text"]
    assert second.delivered is True


# T-AGT-49
async def test_a_restored_batch_is_adopted_by_the_next_input(cfg, mcp_server):
    """A merged turn that fails puts the batch back; the next user turn takes it."""
    fast = _fast(cfg, coalesce=10)
    provider = _FailingProvider(answer=ANSWER)
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        subscription = stack.bus.subscribe(SESSION)
        first = await stack.agent.handle_input(text="weather?", source="cli", session_id=SESSION)
        events = await _collect(subscription, lambda event: event.type == "turn.end")
        assert _end_reason(events) == "error"
        assert job.delivered is False, "the failed merged turn did not deliver the batch"

        # The batch is back in the pending slot; the next input adopts it.
        subscription = stack.bus.subscribe(SESSION)
        collecting = asyncio.create_task(_collect(subscription, lambda event: event.type == "turn.end"))
        second = await stack.agent.handle_input(text="try again", source="cli", session_id=SESSION)
        events = await collecting
        late = await _quiet(stack.bus, window=0.2)

    assert _end_reason(events) == "complete"
    assert not _reported(events) and not _reported(late), "an adopted batch is not reported separately"
    record = _assistant_for(stack, second)
    assert record["kind"] == "user"
    assert record["report_ids"] == [REPORT_ID]
    assert record["display_text"].endswith("依子代理所述，來源：中央氣象署。")
    assert job.delivered is True
    failed = _assistant_for(stack, first)
    assert "report_ids" not in failed, "the failed turn did not claim the batch"


# T-AGT-50
async def test_two_report_cycles_each_report_their_own_batch(cfg, mcp_server):
    """A report turn settles the empty batch; the next job starts a new one."""
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ANSWER]), Script(["Second report."])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        subscription = stack.bus.subscribe(SESSION)

        first = await _create_finished(stack, SESSION, _spawn_result())
        first_events = await _collect(subscription, lambda event: event.type == "job.report")
        second = await _create_finished(stack, SESSION, _spawn_result())
        second_events = await _collect(subscription, lambda event: event.type == "job.report")
        late = await _quiet(stack.bus, window=0.2)

    first_report = _reported(first_events)[0]
    second_report = _reported(second_events)[0]
    assert len(_reported(first_events) + _reported(second_events) + _reported(late)) == 2
    assert first_report.payload["job_ids"] == [first.job_id]
    assert second_report.payload["job_ids"] == [second.job_id]
    assert first_report.payload["turn_id"] != second_report.payload["turn_id"]
    assert first.delivered is True and second.delivered is True


# T-AGT-51
async def test_repeated_input_state_values_are_idempotent(cfg, mcp_server):
    fast = _fast(cfg, coalesce=10)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        for _ in range(3):
            stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        held = await _quiet(stack.bus, window=0.2)
        assert not _reported(held), "a repeated capturing=true must keep the gate closed"

        subscription = stack.bus.subscribe(SESSION)
        collecting = _await_report(subscription)
        for _ in range(3):
            stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting
        late = await _quiet(stack.bus, window=0.2)

    reports = _reported(events + late)
    assert len(reports) == 1, "a repeated capturing=false must not arm a second report"
    assert reports[0].payload["job_ids"] == [job.job_id]
    assert job.delivered is True


# T-AGT-52
async def test_a_huge_hold_value_still_releases_the_batch_on_input_state(cfg, mcp_server):
    """The cap is a deadline, not a busy wait: opening the gate reports at once."""
    fast = _fast(cfg, coalesce=10, hold=10**9)
    provider = MockProvider([Script([ANSWER])])
    async with agent_stack(fast, mcp_server, provider=provider) as stack:
        stack.agent.note_input_state(session_id=SESSION, capturing=True)
        job = await _create_finished(stack, SESSION, _spawn_result())

        held = await _quiet(stack.bus, window=0.2)
        assert not _reported(held), "the hold has not expired, so the batch must wait"

        subscription = stack.bus.subscribe(SESSION)
        collecting = _await_report(subscription)
        stack.agent.note_input_state(session_id=SESSION, capturing=False)
        events = await collecting

    assert _reported(events)[0].payload["job_ids"] == [job.job_id]
    assert job.delivered is True
