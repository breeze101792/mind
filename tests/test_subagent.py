from __future__ import annotations

from dataclasses import replace

from mcp import Client

from mind.core.bus import EventBus
from mind.core.llm.mock import MockProvider, Script, ScriptToolCall
from mind.core.memory.store import Memory
from mind.core.subagents.server import build_server
from support import mcp_stack


async def _call_spawn(cfg, mcp_server, provider, args):
    from mind.core.tools.gateway import ToolGateway

    memory = Memory(cfg)
    memory.ensure_layout()
    memory.active_session = "parent"
    async with mcp_stack(mcp_server) as manager:
        gateway = ToolGateway(cfg, EventBus(), manager, memory)
        server = build_server(provider=provider, gateway=gateway, memory=memory, cfg=cfg)
        async with Client(server) as client:
            return await client.call_tool("spawn", args), memory


async def test_child_answers_without_parent_history(cfg, mcp_server):
    child = MockProvider([Script(["結論：檔案在 /tmp。"])])
    result, _ = await _call_spawn(
        cfg, mcp_server, child, {"brief": "找出 /tmp 裡有沒有 a.txt", "tools": ["t.echo"]}
    )
    assert not result.is_error
    assert "結論" in result.structured_content["summary"]
    assert result.structured_content["partial"] is False

    first_call = child.calls[0]
    assert [message["role"] for message in first_call] == ["system", "system", "user"]
    assert first_call[1]["content"].startswith("Now: ")
    assert first_call[2]["content"] == "找出 /tmp 裡有沒有 a.txt"


async def test_child_can_use_a_tool_and_transcript_is_kept(cfg, mcp_server):
    child = MockProvider(
        [Script([ScriptToolCall("t.echo", {"x": "7"})]), Script(["答案 7"])]
    )
    result, _ = await _call_spawn(cfg, mcp_server, child, {"brief": "run echo 7", "tools": ["t.echo"]})
    assert "7" in result.structured_content["summary"]
    transcripts = list((cfg.data_dir / "subagents").glob("*.jsonl"))
    assert transcripts
    assert '"role": "tool"' in transcripts[0].read_text(encoding="utf-8")


async def test_step_budget_marks_the_result_partial(cfg, mcp_server):
    child = MockProvider(
        [
            Script([ScriptToolCall("t.echo", {"x": "1"})]),
            Script([ScriptToolCall("t.echo", {"x": "2"})]),
        ]
    )
    tight = replace(cfg, subagent=replace(cfg.subagent, max_steps=1))
    result, _ = await _call_spawn(tight, mcp_server, child, {"brief": "loop forever", "tools": ["t.echo"]})
    assert result.structured_content["partial"] is True


async def test_unavailable_tool_set_is_reported(cfg, mcp_server):
    child = MockProvider([Script(["should not run"])])
    result, _ = await _call_spawn(
        cfg, mcp_server, child, {"brief": "x", "tools": ["nope.missing"]}
    )
    assert "none of the requested tools" in result.structured_content["summary"]
    assert not child.calls


async def test_summary_uses_only_the_final_round(cfg, mcp_server):
    child = MockProvider(
        [Script(["我先查一下。", ScriptToolCall("t.echo", {"x": "7"})]), Script(["答案 7"])]
    )
    result, _ = await _call_spawn(cfg, mcp_server, child, {"brief": "查 7", "tools": ["t.echo"]})
    assert result.structured_content["summary"] == "答案 7"


async def test_child_answers_without_tools_when_time_is_short(cfg, mcp_server):
    child = MockProvider([Script(["來不及查，先這樣"])])
    tight = replace(cfg, subagent=replace(cfg.subagent, timeout_ms=200))
    result, _ = await _call_spawn(tight, mcp_server, child, {"brief": "x", "tools": ["t.echo"]})
    assert child.tool_sets == [None]
    assert "來不及" in result.structured_content["summary"]


class ExplodingProvider:
    async def stream(self, *args, **kwargs):
        raise RuntimeError("boom")
        yield  # pragma: no cover


async def test_child_failure_is_reported_without_killing_the_parent(cfg, mcp_server):
    result, _ = await (  # type: ignore[misc]
        _call_spawn(cfg, mcp_server, ExplodingProvider(), {"brief": "explode", "tools": ["t.echo"]})
    )
    assert result.is_error


async def test_permission_ask_from_a_child_still_reaches_the_user(cfg, mcp_server):
    child = MockProvider([Script([ScriptToolCall("t.ask", {"x": "1"})]), Script(["gave up"])])
    result, _ = await _call_spawn(
        cfg, mcp_server, child, {"brief": "call the ask tool", "tools": ["t.ask"]}
    )
    assert not result.is_error
    assert "gave up" in result.structured_content["summary"]
