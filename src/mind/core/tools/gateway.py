"""The only path to a tool: policy, validation, truncation, audit."""

from __future__ import annotations

import asyncio
import json
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ..bus import EventBus, make_event, now_iso
from ...core.config import Config, Decision
from ...core.llm.base import ToolSpec
from ...core.mcp.manager import CallResult, MCPManager
from ...core.memory.store import Memory

TRUNCATION_NOTE = "\n[truncated: {omitted} bytes omitted]"
EVENT_SUMMARY_CHARS = 512


@dataclass(frozen=True)
class CallContext:
    turn_id: str
    session_id: str | None
    frontend: str
    job_id: str | None


_CALL_CONTEXT: ContextVar[CallContext | None] = ContextVar("mind_call_context", default=None)


def call_context() -> CallContext | None:
    return _CALL_CONTEXT.get()


@dataclass
class ToolOutcome:
    call_id: str
    ok: bool
    content: str = ""
    denied: str | None = None
    error_code: str | None = None
    bytes: int = 0
    duration_ms: int = 0
    decision: str = "allow"
    source: str = "rule"
    summary: str = ""
    structured: dict[str, Any] | None = None


@dataclass
class _Pending:
    request_id: str
    future: asyncio.Future[str]
    job_id: str | None
    session_id: str


@dataclass
class _TurnState:
    denials: dict[str, int] = field(default_factory=dict)
    decisions: dict[str, str] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)


class PermissionBroker:
    def __init__(self, cfg: Config, bus: EventBus) -> None:
        self._cfg = cfg
        self._bus = bus
        self._pending: dict[str, _Pending] = {}

    def resolve(self, request_id: str, decision: str, *, session_id: str) -> bool:
        pending = self._pending.get(request_id)
        if pending is None or pending.session_id != session_id:
            return False
        if pending.future.done():
            return False
        pending.future.set_result("allow" if decision == "allow" else "deny")
        return True

    def cancel_pending_for_job(self, job_id: str) -> int:
        cancelled = 0
        for request_id, pending in list(self._pending.items()):
            if pending.job_id == job_id and not pending.future.done():
                pending.future.set_result("cancelled")
                cancelled += 1
        return cancelled

    def cancel_pending_for_session(self, session_id: str) -> int:
        cancelled = 0
        for pending in list(self._pending.values()):
            if pending.session_id == session_id and not pending.future.done():
                pending.future.set_result("cancelled")
                cancelled += 1
        return cancelled

    async def ask(
        self,
        *,
        server: str,
        tool: str,
        args: dict[str, Any],
        call_id: str,
        session_id: str,
        job_id: str | None,
        frontend: str,
        cancel: asyncio.Event,
    ) -> tuple[str, str]:
        """Return (decision, source) where decision is allow/deny and source is user/timeout/cancelled."""
        if session_id is None:
            return "deny", "rule"
        request_id = f"perm-{call_id}"
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = _Pending(request_id, future, job_id, session_id)
        timeout_ms = (
            self._cfg.permissions.timeout_voice_ms
            if frontend == "voice"
            else self._cfg.permissions.timeout_text_ms
        )
        self._bus.publish(
            make_event(
                "permission.request",
                session_id=session_id,
                request_id=request_id,
                call_id=call_id,
                server=server,
                tool=tool,
                args=args,
                expires_at=now_iso(),
            )
        )
        source = "user"
        try:
            done, _ = await asyncio.wait(
                {future, asyncio.ensure_future(cancel.wait())},
                timeout=timeout_ms / 1000,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if future in done:
                result = future.result()
                if result == "cancelled":
                    source = "cancelled"
                    result = "deny"
            else:
                result = "deny"
                source = "timeout" if not cancel.is_set() else "cancelled"
        finally:
            self._pending.pop(request_id, None)
        decision = "allow" if result == "allow" else "deny"
        self._bus.publish(
            make_event(
                "permission.resolved",
                session_id=session_id,
                request_id=request_id,
                decision=decision,
                source=source,
            )
        )
        return decision, source


class ToolGateway:
    def __init__(self, cfg: Config, bus: EventBus, mcp: MCPManager, memory: Memory) -> None:
        self._cfg = cfg
        self._bus = bus
        self._mcp = mcp
        self._memory = memory
        self.broker = PermissionBroker(cfg, bus)
        self._turns: dict[str, _TurnState] = {}

    def tool_specs_for_model(self, turn_id: str) -> list[ToolSpec]:
        specs = []
        for spec in self._mcp.tools().values():
            decision = self._cfg.decision_for(spec["server"], spec["name"].split(".", 1)[1], {})
            if decision.action == "deny":
                continue
            specs.append(spec)
        return specs

    async def call(
        self,
        *,
        turn_id: str,
        call_id: str,
        name: str,
        args: dict[str, Any],
        frontend: str,
        origin_session: str | None,
        cancel: asyncio.Event,
        job_id: str | None = None,
    ) -> ToolOutcome:
        state = self._turns.setdefault(turn_id, _TurnState())
        server, _, tool = name.partition(".")
        started = time.monotonic()

        if state.denials.get(name, 0) >= self._cfg.tools.denial_max_per_turn:
            return await self._finish(
                turn_id, call_id, name, args, state, started,
                ToolOutcome(call_id, False, "tool disabled for this turn", error_code="ERR-GW-004"),
                decision="deny", source="rule",
            )

        spec = self._mcp.tools().get(name)
        if spec is None:
            return await self._finish(
                turn_id, call_id, name, args, state, started,
                ToolOutcome(call_id, False, f"unknown tool {name}", error_code="ERR-GW-005"),
                decision="deny", source="rule",
            )

        problem = _validate(spec["input_schema"], args)
        if problem:
            return await self._finish(
                turn_id, call_id, name, args, state, started,
                ToolOutcome(call_id, False, f"invalid arguments: {problem}", error_code="ERR-GW-001"),
                decision="deny", source="rule",
            )

        decision = self._cfg.decision_for(server, tool, args)
        if state.hashes.get(name, spec["definition_hash"]) != spec["definition_hash"]:
            decision = Decision("ask", "definition-changed")
        state.hashes[name] = spec["definition_hash"]

        if name in state.decisions:
            decision = Decision(state.decisions[name], "turn-cache")

        source = "rule"
        if decision.action == "deny":
            state.denials[name] = state.denials.get(name, 0) + 1
            return await self._finish(
                turn_id, call_id, name, args, state, started,
                ToolOutcome(call_id, False, f"denied by policy: {decision.rule_id}", error_code="ERR-GW-002"),
                decision="deny", source=source,
            )

        if decision.action == "ask":
            answer, source = await self.broker.ask(
                server=server,
                tool=tool,
                args=args,
                call_id=call_id,
                session_id=origin_session or "",
                job_id=job_id,
                frontend=frontend,
                cancel=cancel,
            )
            state.decisions[name] = answer
            if answer != "allow":
                state.denials[name] = state.denials.get(name, 0) + 1
                code = "ERR-GW-003"
                return await self._finish(
                    turn_id, call_id, name, args, state, started,
                    ToolOutcome(call_id, False, "denied by user", error_code=code),
                    decision="deny", source=source,
                )

        state.decisions.setdefault(name, "allow")
        self._bus.publish(
            make_event(
                "tool.call",
                session_id=origin_session,
                turn_id=turn_id,
                call_id=call_id,
                server=server,
                tool=tool,
                args=args,
                decision="allow",
            )
        )
        token = _CALL_CONTEXT.set(
            CallContext(turn_id=turn_id, session_id=origin_session, frontend=frontend, job_id=job_id)
        )
        try:
            result = await self._mcp.call(name, args, cancel=cancel)
        finally:
            _CALL_CONTEXT.reset(token)
        outcome = self._shape(call_id, result)
        return await self._finish(
            turn_id, call_id, name, args, state, started, outcome,
            decision="allow", source=source or "rule",
        )

    def _shape(self, call_id: str, result: CallResult) -> ToolOutcome:
        content = result.content
        limit = self._cfg.tools.result_max_bytes
        if len(content.encode()) > limit:
            omitted = len(content.encode()) - limit
            content = content.encode()[:limit].decode(errors="replace") + TRUNCATION_NOTE.format(omitted=omitted)
        return ToolOutcome(
            call_id=call_id,
            ok=result.ok,
            content=content,
            error_code=result.error_code,
            bytes=len(content.encode()),
            duration_ms=result.duration_ms,
            structured=result.structured,
        )

    async def _finish(
        self,
        turn_id: str,
        call_id: str,
        name: str,
        args: dict[str, Any],
        state: _TurnState,
        started: float,
        outcome: ToolOutcome,
        *,
        decision: str,
        source: str,
    ) -> ToolOutcome:
        duration_ms = int((time.monotonic() - started) * 1000)
        outcome.duration_ms = duration_ms
        outcome.decision = decision
        outcome.source = source
        outcome.summary = outcome.content[:EVENT_SUMMARY_CHARS]
        self._bus.publish(
            make_event(
                "tool.result",
                session_id=None,
                call_id=call_id,
                ok=outcome.ok,
                bytes=outcome.bytes,
                summary=outcome.summary,
                duration_ms=duration_ms,
                error=outcome.error_code,
            )
        )
        server, _, tool = name.partition(".")
        await self._memory.append_audit(
            {
                "ts": now_iso(),
                "turn_id": turn_id,
                "call_id": call_id,
                "server": server,
                "tool": tool,
                "args": args,
                "decision": decision,
                "source": source,
                "outcome": "ok" if outcome.ok else (outcome.error_code or "error"),
                "bytes": outcome.bytes,
                "duration_ms": duration_ms,
            }
        )
        return outcome


def _validate(schema: dict[str, Any], args: dict[str, Any]) -> str | None:
    required = schema.get("required", []) if isinstance(schema, dict) else []
    for key in required:
        if key not in args:
            return f"missing required field {key!r}"
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    for key, value in args.items():
        expected = properties.get(key, {}).get("type")
        if expected is None:
            continue
        if not _type_ok(expected, value):
            return f"field {key!r} expects {expected}"
    return None


def _type_ok(expected: str, value: Any) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def dump_args(args: dict[str, Any]) -> str:
    return json.dumps(args, ensure_ascii=False, sort_keys=True)
