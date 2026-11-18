"""Unix-socket adapter: NDJSON in, NDJSON out. No business logic."""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass, field
from typing import Any

from ..core import agent as agent_module
from ..core.bus import EventBus, Subscription, SubscriptionClosed, make_event
from ..core.config import Config
from ..core.jobs import JobManager
from ..core.memory.store import Memory, new_id
from ..core.narration import Narration
from ..core.tools.gateway import ToolGateway

PROTOCOL = 1
MAX_LINE_BYTES = 1 << 20
HELLO_TIMEOUT_S = 10.0
HEARTBEAT_TIMEOUT_S = 60.0


@dataclass
class Services:
    cfg: Config
    bus: EventBus
    agent: agent_module.Agent
    jobs: JobManager
    gateway: ToolGateway
    narration: Narration
    memory: Memory
    mcp: Any
    connections: dict[str, "Connection"] = field(default_factory=dict)

    def mcp_status(self) -> list[Any]:
        return self.mcp.status()

    def agent_tools(self) -> dict[str, Any]:
        return self.mcp.tools()


@dataclass
class Connection:
    conn_id: str
    session_id: str
    writer: asyncio.StreamWriter
    subscription: Subscription | None = None
    frontend: str = "cli"

    def send(self, payload: dict[str, Any]) -> None:
        self.writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())


def envelope(event: Any) -> dict[str, Any]:
    return {"type": event.type, "at": event.at, **event.payload}


async def handle_connection(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, services: Services
) -> None:
    connection: Connection | None = None
    try:
        line = await asyncio.wait_for(reader.readline(), timeout=HELLO_TIMEOUT_S)
        hello = json.loads(line)
        if hello.get("type") != "hello" or hello.get("protocol") != PROTOCOL:
            _write(writer, {"type": "hello.reject", "code": "ERR-DMN-003", "message": "protocol mismatch"})
            return
        if hello.get("mode", "interactive") != "interactive":
            _write(writer, {"type": "hello.reject", "code": "ERR-DMN-003", "message": "observer mode is not supported"})
            return
        session_id = hello.get("session_id") or new_id()
        conn_id = new_id()
        frontend = str(hello.get("frontend", "cli"))
        if frontend not in ("cli", "voice"):
            frontend = "cli"
        connection = Connection(conn_id, session_id, writer, frontend=frontend)
        services.connections[conn_id] = connection
        connection.subscription = services.bus.subscribe(session_id)
        _write(
            writer,
            {
                "type": "hello.ok",
                "protocol": PROTOCOL,
                "version": "0.1.0",
                "session_id": session_id,
                "servers": [status.name for status in services.mcp_status()],
                "tool_count": len(services.agent_tools()),
            },
        )
        services.bus.publish(make_event("frontend.state", connected=len(services.connections)))
        pump = asyncio.create_task(_pump(connection))
        try:
            while True:
                raw = await asyncio.wait_for(reader.readline(), timeout=HEARTBEAT_TIMEOUT_S * 4)
                if not raw:
                    break
                if len(raw) > MAX_LINE_BYTES:
                    _write(writer, {"type": "error", "code": "ERR-DMN-004", "message": "line too long"})
                    break
                await _dispatch(services, connection, raw)
        except asyncio.TimeoutError:
            pass
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump
    except (json.JSONDecodeError, asyncio.TimeoutError):
        _write(writer, {"type": "hello.reject", "code": "ERR-DMN-003", "message": "bad handshake"})
    except (ConnectionResetError, BrokenPipeError):
        pass
    finally:
        if connection is not None:
            services.bus.unsubscribe(connection.subscription) if connection.subscription else None
            services.gateway.broker.cancel_pending_for_session(connection.session_id)
            services.connections.pop(connection.conn_id, None)
            services.bus.publish(make_event("frontend.state", connected=len(services.connections)))
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def _pump(connection: Connection) -> None:
    while True:
        subscription = connection.subscription
        if subscription is None:
            return
        try:
            event = await subscription.next_event()
        except SubscriptionClosed:
            if connection.subscription is subscription:
                return
            continue
        connection.send(envelope(event))


async def _dispatch(services: Services, connection: Connection, raw: bytes) -> None:
    try:
        message = json.loads(raw)
    except json.JSONDecodeError:
        _write(connection.writer, {"type": "error", "code": "ERR-DMN-004", "message": "invalid json"})
        return
    kind = message.get("type")
    request_id = message.get("id")
    if kind == "input.text":
        turn_id = await services.agent.handle_input(
            text=message.get("text", ""), source=connection.frontend, session_id=connection.session_id
        )
        _write(connection.writer, {"type": "ack", "id": request_id, "turn_id": turn_id})
    elif kind == "permission.answer":
        ok = services.gateway.broker.resolve(
            message.get("request_id", ""), message.get("decision", "deny"), session_id=connection.session_id
        )
        _write(connection.writer, {"type": "ack", "id": request_id, "accepted": ok})
    elif kind == "turn.cancel":
        await services.agent.cancel(message.get("turn_id", ""))
    elif kind == "job.cancel":
        await services.jobs.cancel(message.get("job_id", ""), reason="user")
    elif kind == "session.new":
        previous = connection.subscription
        connection.session_id = new_id()
        connection.subscription = services.bus.subscribe(connection.session_id)
        if previous is not None:
            services.bus.unsubscribe(previous)
        _write(connection.writer, {"type": "ack", "id": request_id, "session_id": connection.session_id})
    elif kind == "ping":
        _write(connection.writer, {"type": "pong", "id": request_id})
    else:
        _write(connection.writer, {"type": "error", "code": "bad_request", "message": f"unknown type {kind!r}"})


def _write(writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
    writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
