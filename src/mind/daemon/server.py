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
from ..core.memory.store import PLAYBACK_COMPLETE, Memory, new_id
from ..core.narration import Narration
from ..core.tools.gateway import ToolGateway

PROTOCOL = 1
MAX_LINE_BYTES = 1 << 20
HELLO_TIMEOUT_S = 10.0
HEARTBEAT_TIMEOUT_S = 60.0
SESSION_ID_FORBIDDEN = ("/", "\\", "\x00", "..")


def valid_session_id(value: Any) -> bool:
    """A session id becomes a file name under `sessions/`, so it is never a path."""
    if not isinstance(value, str) or not value:
        return False
    return not any(token in value for token in SESSION_ID_FORBIDDEN)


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
        if not isinstance(hello, dict):
            _write(writer, {"type": "hello.reject", "code": "ERR-DMN-003", "message": "bad handshake"})
            return
        if hello.get("type") != "hello" or hello.get("protocol") != PROTOCOL:
            _write(writer, {"type": "hello.reject", "code": "ERR-DMN-003", "message": "protocol mismatch"})
            return
        if hello.get("mode", "interactive") != "interactive":
            _write(writer, {"type": "hello.reject", "code": "ERR-DMN-003", "message": "observer mode is not supported"})
            return
        session_id = hello.get("session_id") or new_id()
        if not valid_session_id(session_id):
            _write(writer, {"type": "hello.reject", "code": "ERR-DMN-003", "message": "invalid session_id"})
            return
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
    except (ValueError, asyncio.TimeoutError):
        # A long integer literal and a torn UTF-8 sequence both bypass JSONDecodeError.
        _write(writer, {"type": "hello.reject", "code": "ERR-DMN-003", "message": "bad handshake"})
    except (ConnectionResetError, BrokenPipeError):
        pass
    finally:
        if connection is not None:
            # A frontend that dies mid-utterance never sends `capturing=false`;
            # a held report must not wait for the hold cap because of it.
            services.agent.note_input_state(session_id=connection.session_id, capturing=False)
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
    except ValueError:
        # Python ≥3.11 raises plain `ValueError` for an over-long integer literal.
        _write(connection.writer, {"type": "error", "code": "ERR-DMN-004", "message": "invalid json"})
        return
    if not isinstance(message, dict):
        _write(connection.writer, {"type": "error", "code": "bad_request", "message": "a message is an object"})
        return
    kind = message.get("type")
    request_id = message.get("id")
    if kind == "input.text":
        turn_id = await services.agent.handle_input(
            text=message.get("text", ""), source=connection.frontend, session_id=connection.session_id
        )
        _write(connection.writer, {"type": "ack", "id": request_id, "turn_id": turn_id})
    elif kind == "input.state":
        capturing = message.get("capturing")
        if not isinstance(capturing, bool):
            _write(
                connection.writer,
                {"type": "error", "code": "bad_request", "message": "input.state needs a boolean capturing"},
            )
            return
        services.agent.note_input_state(session_id=connection.session_id, capturing=capturing)
    elif kind == "permission.answer":
        ok = services.gateway.broker.resolve(
            message.get("request_id", ""), message.get("decision", "deny"), session_id=connection.session_id
        )
        _write(connection.writer, {"type": "ack", "id": request_id, "accepted": ok})
    elif kind == "turn.cancel":
        await _cancel_turn(services, connection, message)
    elif kind == "speech.report":
        await _report_playback(services, connection, message)
    elif kind == "job.cancel":
        await services.jobs.cancel(message.get("job_id", ""), reason="user")
    elif kind == "session.new":
        services.agent.note_input_state(session_id=connection.session_id, capturing=False)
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


async def _cancel_turn(services: Services, connection: Connection, message: dict[str, Any]) -> None:
    turn_id = message.get("turn_id")
    if not isinstance(turn_id, str) or not turn_id:
        _write(connection.writer, {"type": "error", "code": "bad_request", "message": "turn.cancel needs a turn_id"})
        return
    await services.agent.cancel(connection.session_id, turn_id)


async def _report_playback(services: Services, connection: Connection, message: dict[str, Any]) -> None:
    """Hand the frontend's playback position to the agent; it owns the semantics."""
    turn_id = message.get("turn_id")
    heard_chars = message.get("heard_chars")
    if (
        not isinstance(turn_id, str)
        or not turn_id
        or isinstance(heard_chars, bool)
        or not isinstance(heard_chars, int)
        or heard_chars > agent_module.MAX_HEARD_CHARS
    ):
        _write(connection.writer, {"type": "error", "code": "bad_request", "message": "malformed speech.report"})
        return
    reason = message.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = PLAYBACK_COMPLETE
    await services.agent.note_playback(
        session_id=connection.session_id, turn_id=turn_id, heard_chars=heard_chars, reason=reason
    )


def _write(writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
    writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
