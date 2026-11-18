from __future__ import annotations

import asyncio

from mind.core.mcp.manager import MCPManager
from support import gateway_stack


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
