from __future__ import annotations

import asyncio
from typing import Any

from mind.core.bus import EventBus
from mind.core.llm.base import ToolSpec
from mind.core.mcp.manager import CallResult, MCPManager
from mind.core.memory.store import Memory
from mind.core.tools.gateway import CallContext, ToolGateway, call_context
from support import gateway_stack

LARGE_CONTENT = "x" * 5000


class _RecordingMCP:
    def __init__(self, content: str, structured: dict[str, Any] | None = None) -> None:
        self._content = content
        self._structured = structured
        self.contexts: list[tuple[CallContext | None, CallContext | None]] = []

    def tools(self) -> dict[str, ToolSpec]:
        return {
            "t.echo": ToolSpec(
                name="t.echo",
                description="echo",
                input_schema={"type": "object", "properties": {"x": {"type": "string"}}},
                server="t",
                definition_hash="fake",
            )
        }

    async def call(
        self, name: str, args: dict[str, Any], *, cancel: asyncio.Event | None = None
    ) -> CallResult:
        before = call_context()
        await asyncio.sleep(0)
        self.contexts.append((before, call_context()))
        return CallResult(
            ok=True,
            content=self._content,
            structured=self._structured,
            bytes=len(self._content),
        )


def _build_gateway(cfg, mcp: Any) -> ToolGateway:
    memory = Memory(cfg)
    memory.ensure_layout()
    return ToolGateway(cfg, EventBus(), mcp, memory)


async def test_policy_deny_never_calls_the_tool(cfg, mcp_server):
    async with gateway_stack(cfg, mcp_server) as stack:
        outcome = await stack.gateway.call(
            turn_id="turn1",
            call_id="c1",
            name="t.blocked",
            args={"x": "1"},
            frontend="cli",
            origin_session="s",
            cancel=asyncio.Event(),
        )
    assert not outcome.ok
    assert outcome.error_code == "ERR-GW-002"


async def test_ask_times_out_to_deny(cfg, mcp_server):
    async with gateway_stack(cfg, mcp_server) as stack:
        started = asyncio.get_running_loop().time()
        outcome = await stack.gateway.call(
            turn_id="turn1",
            call_id="c2",
            name="t.ask",
            args={"x": "1"},
            frontend="cli",
            origin_session="s",
            cancel=asyncio.Event(),
        )
        elapsed = asyncio.get_running_loop().time() - started
    assert outcome.error_code == "ERR-GW-003"
    assert elapsed >= cfg.permissions.timeout_text_ms / 1000 * 0.5


async def test_allowed_call_is_truncated_and_audited(cfg, mcp_server):
    async with gateway_stack(cfg, mcp_server) as stack:
        outcome = await stack.gateway.call(
            turn_id="turn2",
            call_id="c3",
            name="t.big",
            args={},
            frontend="cli",
            origin_session="s",
            cancel=asyncio.Event(),
        )
    assert outcome.ok
    assert "bytes omitted" in outcome.content
    assert outcome.bytes <= cfg.tools.result_max_bytes + 100
    audit = list((cfg.data_dir / "audit").glob("*.jsonl"))
    assert audit and "c3" in audit[0].read_text(encoding="utf-8")


async def test_denial_cap_disables_tool_for_turn(cfg, mcp_server):
    async with gateway_stack(cfg, mcp_server) as stack:
        codes = []
        for index in range(3):
            outcome = await stack.gateway.call(
                turn_id="turn3",
                call_id=f"c{index}",
                name="t.blocked",
                args={"x": "1"},
                frontend="cli",
                origin_session="s",
                cancel=asyncio.Event(),
            )
            codes.append(outcome.error_code)
    assert codes[-1] == "ERR-GW-004"


async def test_unknown_tool_is_reported(cfg, mcp_server):
    async with gateway_stack(cfg, mcp_server) as stack:
        outcome = await stack.gateway.call(
            turn_id="turn4",
            call_id="c9",
            name="nope.missing",
            args={},
            frontend="cli",
            origin_session="s",
            cancel=asyncio.Event(),
        )
    assert outcome.error_code == "ERR-GW-005"


async def test_schema_validation_blocks_call(cfg, mcp_server):
    async with gateway_stack(cfg, mcp_server) as stack:
        outcome = await stack.gateway.call(
            turn_id="turn5",
            call_id="c10",
            name="t.echo",
            args={},
            frontend="cli",
            origin_session="s",
            cancel=asyncio.Event(),
        )
    assert outcome.error_code == "ERR-GW-001"


async def test_permission_answer_from_other_session_is_ignored(cfg, mcp_server):
    async with gateway_stack(cfg, mcp_server) as stack:
        task = asyncio.create_task(
            stack.gateway.call(
                turn_id="turn6",
                call_id="c11",
                name="t.ask",
                args={"x": "1"},
                frontend="cli",
                origin_session="session-a",
                cancel=asyncio.Event(),
            )
        )
        await asyncio.sleep(0.05)
        assert stack.gateway.broker.resolve("perm-c11", "allow", session_id="session-b") is False
        assert stack.gateway.broker.resolve("perm-c11", "allow", session_id="session-a") is True
        outcome = await task
    assert outcome.ok


async def test_structured_result_survives_content_truncation(cfg):
    structured = {"summary": "the answer", "sources": ["cwa"]}
    mcp = _RecordingMCP(LARGE_CONTENT, structured)
    gateway = _build_gateway(cfg, mcp)
    outcome = await gateway.call(
        turn_id="turn7",
        call_id="c20",
        name="t.echo",
        args={"x": "1"},
        frontend="cli",
        origin_session="s",
        cancel=asyncio.Event(),
    )
    assert outcome.ok
    assert "bytes omitted" in outcome.content
    assert outcome.bytes <= cfg.tools.result_max_bytes + 100
    assert outcome.structured == structured


async def test_call_context_is_none_outside_a_call(cfg):
    mcp = _RecordingMCP("ok")
    gateway = _build_gateway(cfg, mcp)
    assert call_context() is None
    await gateway.call(
        turn_id="turn8",
        call_id="c21",
        name="t.echo",
        args={"x": "1"},
        frontend="cli",
        origin_session="s",
        cancel=asyncio.Event(),
    )
    assert call_context() is None


async def test_call_context_carries_the_call_parameters(cfg):
    mcp = _RecordingMCP("ok")
    gateway = _build_gateway(cfg, mcp)
    await gateway.call(
        turn_id="turn9",
        call_id="c22",
        name="t.echo",
        args={"x": "1"},
        frontend="voice",
        origin_session="session-a",
        cancel=asyncio.Event(),
        job_id="job-a",
    )
    before, after = mcp.contexts[0]
    assert before == CallContext("turn9", "session-a", "voice", "job-a")
    assert after == before


async def test_call_context_does_not_leak_between_concurrent_calls(cfg):
    mcp = _RecordingMCP("ok")
    gateway = _build_gateway(cfg, mcp)

    async def invoke(job_id: str) -> None:
        await gateway.call(
            turn_id=f"turn-{job_id}",
            call_id=f"call-{job_id}",
            name="t.echo",
            args={"x": "1"},
            frontend="cli",
            origin_session=f"session-{job_id}",
            cancel=asyncio.Event(),
            job_id=job_id,
        )

    await asyncio.gather(invoke("job-a"), invoke("job-b"))
    assert [before for before, _ in mcp.contexts] == [
        CallContext("turn-job-a", "session-job-a", "cli", "job-a"),
        CallContext("turn-job-b", "session-job-b", "cli", "job-b"),
    ]
    for before, after in mcp.contexts:
        assert after == before
