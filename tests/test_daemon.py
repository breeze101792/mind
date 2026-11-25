from __future__ import annotations

import asyncio
import json
from dataclasses import replace

from mind.core.bus import EventBus, make_event
from mind.core.jobs import JobResult
from mind.core.llm.mock import Script
from mind.daemon.server import Connection, Services, _dispatch, _pump, handle_connection

from support import agent_stack


class FakeWriter:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.chunks.append(data)

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass

    def lines(self) -> list[str]:
        return [chunk.decode() for chunk in self.chunks]


class FakeReader:
    """A reader the test feeds one NDJSON line at a time; `None` is EOF."""

    def __init__(self) -> None:
        self._lines: asyncio.Queue[bytes | None] = asyncio.Queue()

    def feed(self, line: bytes | None) -> None:
        self._lines.put_nowait(line)

    async def readline(self) -> bytes:
        line = await self._lines.get()
        return b"" if line is None else line


class _FinishedRunner:
    kind = "tool"

    async def run(self, job, ctx) -> JobResult:
        return JobResult(True, "查到了", [{"name": "t.echo", "ok": True, "content": "查到了"}])


def _fast(cfg, *, coalesce: int = 10):
    return replace(cfg, narration=replace(cfg.narration, report_coalesce_ms=coalesce))


def _services(cfg, stack) -> Services:
    return Services(
        cfg=cfg,
        bus=stack.bus,
        agent=stack.agent,
        jobs=stack.jobs,
        gateway=stack.gateway,
        narration=stack.narration,
        memory=stack.memory,
        mcp=stack.mcp,
    )


def _connection(session: str = "s1") -> Connection:
    return Connection("c1", session, FakeWriter())  # type: ignore[arg-type]


async def _finish(services: Services, session: str = "s1"):
    job = await services.jobs.create(
        session_id=session,
        turn_id="turn-x",
        title="job",
        runner=_FinishedRunner(),
    )
    async with asyncio.timeout(3.0):
        while job.state not in ("done", "failed", "cancelled", "orphaned"):
            await asyncio.sleep(0.005)
    for _ in range(4):
        await asyncio.sleep(0)
    return job


async def _collect(subscription, until, *, timeout: float = 5.0) -> list:
    events: list = []
    async with asyncio.timeout(timeout):
        while True:
            event = await subscription.next_event()
            events.append(event)
            if until(event):
                return events


async def _quiet(bus, session: str = "s1", *, window: float = 0.2) -> list:
    subscription = bus.subscribe(session)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + window
    seen: list = []
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return seen
            try:
                seen.append(await asyncio.wait_for(subscription.next_event(), remaining))
            except TimeoutError:
                return seen
    finally:
        bus.unsubscribe(subscription)


def _reports(events: list) -> list:
    return [event for event in events if event.type == "job.report"]


def _await_report(subscription) -> asyncio.Task:
    return asyncio.create_task(_collect(subscription, lambda event: event.type == "job.report"))


def _replies(writer: FakeWriter) -> list[dict]:
    return [json.loads(line) for line in writer.lines()]


async def test_pump_survives_session_switch():
    bus = EventBus()
    first = bus.subscribe("s1")
    connection = Connection("c1", "s1", FakeWriter())  # type: ignore[arg-type]
    connection.subscription = first
    pump = asyncio.create_task(_pump(connection))

    bus.publish(make_event("assistant.delta", session_id="s1", text="a"))
    await asyncio.sleep(0.05)

    second = bus.subscribe("s2")
    connection.subscription = second
    connection.session_id = "s2"
    bus.unsubscribe(first)

    bus.publish(make_event("assistant.delta", session_id="s2", text="b"))
    await asyncio.sleep(0.05)
    pump.cancel()

    written = "".join(connection.writer.lines())  # type: ignore[attr-defined]
    assert '"text": "a"' in written
    assert '"text": "b"' in written


# T-DMN-07
async def test_input_state_true_holds_the_batch_without_an_ack(cfg, mcp_server):
    fast = _fast(cfg)
    async with agent_stack(fast, mcp_server, [Script(["ok"])]) as stack:
        services = _services(fast, stack)
        connection = _connection()
        await _dispatch(services, connection, b'{"type":"input.state","capturing":true}\n')
        assert connection.writer.lines() == [], "input.state carries no ack"

        job = await _finish(services)
        held = await _quiet(stack.bus, window=0.2)
        assert not _reports(held), "the gate closed by input.state must hold the batch"

        subscription = stack.bus.subscribe("s1")
        collecting = _await_report(subscription)
        await _dispatch(services, connection, b'{"type":"input.state","capturing":false}\n')
        events = await collecting
        assert connection.writer.lines() == [], "input.state carries no ack on release either"

    assert _reports(events)[0].payload["job_ids"] == [job.job_id]


# T-DMN-08
async def test_input_state_rejects_a_non_boolean_and_leaves_the_state_alone(cfg, mcp_server):
    fast = _fast(cfg)
    async with agent_stack(fast, mcp_server, [Script(["ok"])]) as stack:
        services = _services(fast, stack)
        connection = _connection()
        await _dispatch(services, connection, b'{"type":"input.state","capturing":true}\n')

        for raw in (
            b'{"type":"input.state","capturing":"true"}\n',
            b'{"type":"input.state","capturing":1}\n',
            b'{"type":"input.state"}\n',
        ):
            await _dispatch(services, connection, raw)

        replies = _replies(connection.writer)
        assert [reply["code"] for reply in replies] == ["bad_request"] * 3, replies

        job = await _finish(services)
        held = await _quiet(stack.bus, window=0.2)
        assert not _reports(held), "a malformed input.state must not release the gate"

        subscription = stack.bus.subscribe("s1")
        collecting = _await_report(subscription)
        await _dispatch(services, connection, b'{"type":"input.state","capturing":false}\n')
        events = await collecting

    assert _reports(events)[0].payload["job_ids"] == [job.job_id]


# T-DMN-09
async def test_closing_the_connection_releases_a_held_batch(cfg, mcp_server):
    fast = _fast(cfg)
    async with agent_stack(fast, mcp_server, [Script(["ok"])]) as stack:
        services = _services(fast, stack)
        reader = FakeReader()
        writer = FakeWriter()
        serving = asyncio.create_task(
            handle_connection(reader, writer, services)  # type: ignore[arg-type]
        )

        reader.feed(json.dumps({"type": "hello", "protocol": 1, "session_id": "s1"}).encode() + b"\n")
        async with asyncio.timeout(3.0):
            while not writer.lines():
                await asyncio.sleep(0.005)

        reader.feed(b'{"type":"input.state","capturing":true}\n')
        reader.feed(b'{"type":"ping","id":"p"}\n')
        async with asyncio.timeout(3.0):
            while len(writer.lines()) < 2:
                await asyncio.sleep(0.005)

        job = await _finish(services)
        held = await _quiet(stack.bus, window=0.2)
        assert not _reports(held)

        subscription = stack.bus.subscribe("s1")
        collecting = _await_report(subscription)
        reader.feed(None)  # the frontend closes mid-utterance
        events = await collecting
        await serving

    assert _reports(events)[0].payload["job_ids"] == [job.job_id]


# T-DMN-10
async def test_session_new_reopens_the_old_gate_and_starts_the_new_one_open(cfg, mcp_server):
    fast = _fast(cfg)
    async with agent_stack(fast, mcp_server, [Script(["ok"])]) as stack:
        services = _services(fast, stack)
        connection = _connection("s1")
        await _dispatch(services, connection, b'{"type":"input.state","capturing":true}\n')
        old_job = await _finish(services, "s1")

        old = stack.bus.subscribe("s1")
        collecting = asyncio.create_task(_collect(old, lambda event: event.type == "job.report"))
        await _dispatch(services, connection, b'{"type":"session.new","id":"n1"}\n')
        events = await collecting

        ack = _replies(connection.writer)[0]
        assert ack["type"] == "ack" and ack["id"] == "n1"
        new_session = connection.session_id
        assert new_session != "s1" and ack["session_id"] == new_session

        # The new session's gate is open: a job reports with no release message.
        fresh = stack.bus.subscribe(new_session)
        collecting = asyncio.create_task(_collect(fresh, lambda event: event.type == "job.report"))
        new_job = await _finish(services, new_session)
        fresh_events = await collecting

    assert _reports(events)[0].payload["job_ids"] == [old_job.job_id]
    assert _reports(fresh_events)[0].payload["job_ids"] == [new_job.job_id]


# T-DMN-15
async def test_input_state_rejects_null_and_zero_and_leaves_the_gate_closed(cfg, mcp_server):
    fast = _fast(cfg)
    async with agent_stack(fast, mcp_server, [Script(["ok"])]) as stack:
        services = _services(fast, stack)
        connection = _connection()
        await _dispatch(services, connection, b'{"type":"input.state","capturing":true}\n')

        for raw in (
            b'{"type":"input.state","capturing":null}\n',
            b'{"type":"input.state","capturing":0}\n',
        ):
            await _dispatch(services, connection, raw)

        replies = _replies(connection.writer)
        assert [reply["code"] for reply in replies] == ["bad_request"] * 2, replies

        job = await _finish(services)
        held = await _quiet(stack.bus, window=0.2)
        assert not _reports(held), "neither null nor 0 may open the gate"

        subscription = stack.bus.subscribe("s1")
        collecting = _await_report(subscription)
        await _dispatch(services, connection, b'{"type":"input.state","capturing":false}\n')
        events = await collecting

    assert _reports(events)[0].payload["job_ids"] == [job.job_id]


# T-DMN-16
async def test_speech_report_rejects_malformed_fields_and_job_report_is_not_inbound(cfg, mcp_server):
    from mind.core.agent import MAX_HEARD_CHARS

    fast = _fast(cfg)
    async with agent_stack(fast, mcp_server, [Script(["ok"])]) as stack:
        services = _services(fast, stack)
        connection = _connection()
        malformed = [
            b'{"type":"speech.report","heard_chars":1,"reason":"barge_in"}\n',
            b'{"type":"speech.report","turn_id":"t","heard_chars":true}\n',
            b'{"type":"speech.report","turn_id":"t","heard_chars":"1"}\n',
            b'{"type":"speech.report","turn_id":5,"heard_chars":1}\n',
            json.dumps(
                {"type": "speech.report", "turn_id": "t", "heard_chars": MAX_HEARD_CHARS + 1}
            ).encode()
            + b"\n",
            b'{"type":"job.report","turn_id":"t","text":"x"}\n',
        ]

        for raw in malformed:
            await _dispatch(services, connection, raw)

        replies = _replies(connection.writer)
        assert [reply["code"] for reply in replies] == ["bad_request"] * len(malformed), replies
        session = stack.memory.session_path("s1")
        assert not session.exists() or "playback" not in session.read_text(encoding="utf-8"), (
            "a malformed report must not write a playback record"
        )
