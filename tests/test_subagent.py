from __future__ import annotations

import asyncio
import json
from dataclasses import replace

from mcp import Client
from mcp.server import MCPServer

from mind.core.bus import EventBus
from mind.core.config import PermissionRule
from mind.core.llm.mock import MockProvider, Script, ScriptToolCall
from mind.core.memory.store import Memory
from mind.core.subagents.server import build_server
from support import mcp_stack

MISSING_TOOL_MESSAGE = "none of the requested tools are available: nope.missing"


def _with_rules(cfg, *names):
    rules = tuple(PermissionRule(name, "allow") for name in names)
    return replace(cfg, permissions=replace(cfg.permissions, rules=cfg.permissions.rules + rules))


async def _call_spawn(cfg, mcp_server, provider, args, *, extra=()):
    from mind.core.tools.gateway import ToolGateway

    memory = Memory(cfg)
    memory.ensure_layout()
    # Set on purpose: the report must take the session from the call context, not this.
    memory.active_session = "parent"
    async with mcp_stack(mcp_server) as manager:
        for name, extra_server in extra:
            assert (await manager.start_inprocess(name, extra_server)).up
        gateway = ToolGateway(cfg, EventBus(), manager, memory)
        server = build_server(provider=provider, gateway=gateway, memory=memory, cfg=cfg)
        async with Client(server) as client:
            return await client.call_tool("spawn", args), memory


async def _call_spawn_through_gateway(cfg, mcp_server, provider, args, *, frontend, session):
    from mind.core.tools.gateway import ToolGateway

    allowed = _with_rules(cfg, "subagent.spawn")
    memory = Memory(cfg)
    memory.ensure_layout()
    async with mcp_stack(mcp_server) as manager:
        gateway = ToolGateway(allowed, EventBus(), manager, memory)
        server = build_server(provider=provider, gateway=gateway, memory=memory, cfg=allowed)
        await manager.start_inprocess("subagent", server)
        outcome = await gateway.call(
            turn_id="outer-turn",
            call_id="outer-call",
            name="subagent.spawn",
            args=args,
            frontend=frontend,
            origin_session=session,
            cancel=asyncio.Event(),
            job_id="outer-job",
        )
    return outcome, memory


def _web_server():
    server: MCPServer = MCPServer("web")

    @server.tool()
    def search(query: str) -> str:
        return f"results for {query}"

    @server.tool()
    def fetch(url: str) -> str:
        return f"page {url}"

    return server


def _sources_line(count: int) -> str:
    return "SOURCES: " + "; ".join(f"來源{n} https://example.com/{n}" for n in range(count))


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
    result, memory = await _call_spawn(
        cfg, mcp_server, child, {"brief": "x", "tools": ["nope.missing"]}
    )
    payload = result.structured_content
    assert payload["summary"] == MISSING_TOOL_MESSAGE
    assert "{" not in payload["summary"]
    assert payload["partial"] is True
    assert payload["report_id"]
    assert not child.calls

    assert len(list((cfg.data_dir / "reports").glob("*.json"))) == 1
    transcript = cfg.data_dir / "subagents" / f"{payload['report_id']}.jsonl"
    assert transcript.exists()
    report = memory.load_report(payload["report_id"])
    assert report is not None
    assert report.summary == MISSING_TOOL_MESSAGE
    assert report.partial is True
    assert report.brief == "x"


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
    result, memory = await _call_spawn(  # type: ignore[misc]
        cfg, mcp_server, ExplodingProvider(), {"brief": "explode", "tools": ["t.echo"]}
    )
    assert result.is_error
    report_id = next((cfg.data_dir / "subagents").glob("*.jsonl")).stem
    report = memory.load_report(report_id)
    assert report is not None
    assert report.summary == "(no answer)"


async def test_permission_ask_from_a_child_still_reaches_the_user(cfg, mcp_server):
    child = MockProvider([Script([ScriptToolCall("t.ask", {"x": "1"})]), Script(["gave up"])])
    result, _ = await _call_spawn(
        cfg, mcp_server, child, {"brief": "call the ask tool", "tools": ["t.ask"]}
    )
    assert not result.is_error
    assert "gave up" in result.structured_content["summary"]


async def test_footer_is_parsed_and_stripped(cfg, mcp_server):
    child = MockProvider(
        [
            Script(
                [
                    "結論：乾冷多雲。\n"
                    "SOURCES: 中央氣象署 https://www.cwa.gov.tw/x；中央社 https://www.cna.gov.tw/y，\n"
                    "UNRESOLVED: 降雨機率；日夜分段數字為推估"
                ]
            )
        ]
    )
    result, _ = await _call_spawn(cfg, mcp_server, child, {"brief": "查天氣", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["summary"] == "結論：乾冷多雲。"
    assert payload["sources"] == [
        {"name": "中央氣象署", "url": "https://www.cwa.gov.tw/x"},
        {"name": "中央社", "url": "https://www.cna.gov.tw/y"},
    ]
    assert payload["unresolved"] == ["降雨機率", "日夜分段數字為推估"]


async def test_footer_none_means_empty(cfg, mcp_server):
    child = MockProvider([Script(["答案\nSOURCES: none\nUNRESOLVED: 無"])])
    result, _ = await _call_spawn(cfg, mcp_server, child, {"brief": "x", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["summary"] == "答案"
    assert payload["sources"] == []
    assert payload["unresolved"] == []


async def test_footer_accepts_full_width_colons(cfg, mcp_server):
    child = MockProvider(
        [Script(["結論：乾冷多雲。\n來源：中央氣象署 https://www.cwa.gov.tw/x\n未確認：降雨機率"])]
    )
    result, _ = await _call_spawn(cfg, mcp_server, child, {"brief": "查天氣", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["summary"] == "結論：乾冷多雲。"
    assert payload["sources"] == [{"name": "中央氣象署", "url": "https://www.cwa.gov.tw/x"}]
    assert payload["unresolved"] == ["降雨機率"]


async def test_footer_accepts_an_ascii_prefix_with_a_full_width_colon(cfg, mcp_server):
    child = MockProvider(
        [Script(["結論：乾冷多雲。\nSOURCES：中央社 https://www.cna.gov.tw/y\nUNRESOLVED：降雨機率"])]
    )
    result, _ = await _call_spawn(cfg, mcp_server, child, {"brief": "查天氣", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["summary"] == "結論：乾冷多雲。"
    assert payload["sources"] == [{"name": "中央社", "url": "https://www.cna.gov.tw/y"}]
    assert payload["unresolved"] == ["降雨機率"]
    assert "https://" not in payload["summary"]


async def test_payload_carries_the_brief_clamped(cfg, mcp_server):
    brief = "查" * 2500
    child = MockProvider([Script(["答案"])])
    result, _ = await _call_spawn(cfg, mcp_server, child, {"brief": brief, "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["brief"] == brief[:1999] + "…"
    assert len(payload["brief"]) == 2000


async def test_more_than_five_sources_are_cut_and_flagged(cfg, mcp_server):
    child = MockProvider([Script([f"答案\n{_sources_line(7)}"])])
    result, memory = await _call_spawn(cfg, mcp_server, child, {"brief": "x", "tools": ["t.echo"]})
    payload = result.structured_content
    assert [source["name"] for source in payload["sources"]] == [f"來源{n}" for n in range(5)]
    report = memory.load_report(payload["report_id"])
    assert report is not None
    assert report.sources_truncated is True


async def test_more_than_three_unresolved_are_cut_and_flagged(cfg, mcp_server):
    child = MockProvider([Script(["答案\nUNRESOLVED: a；b；c；d"])])
    result, memory = await _call_spawn(cfg, mcp_server, child, {"brief": "x", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["unresolved"] == ["a", "b", "c"]
    report = memory.load_report(payload["report_id"])
    assert report is not None
    assert report.sources_truncated is True


async def test_footer_survives_a_long_answer(cfg, mcp_server):
    small = replace(cfg, reports=replace(cfg.reports, max_chars=1024))
    answer = "長" * 5000 + "\nSOURCES: 中央社 https://www.cna.gov.tw/y"
    child = MockProvider([Script([answer])])
    result, _ = await _call_spawn(small, mcp_server, child, {"brief": "x", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["sources"] == [{"name": "中央社", "url": "https://www.cna.gov.tw/y"}]
    assert len(payload["summary"]) <= small.reports.max_chars
    assert payload["summary"].endswith("…")
    assert "SOURCES:" not in payload["summary"]


async def test_report_is_written_for_a_normal_run(cfg, mcp_server):
    child = MockProvider(
        [Script(["答案\nSOURCES: 中央社 https://www.cna.gov.tw/y\nUNRESOLVED: 降雨機率"])]
    )
    result, memory = await _call_spawn(cfg, mcp_server, child, {"brief": "查天氣", "tools": ["t.echo"]})
    payload = result.structured_content
    report = memory.load_report(payload["report_id"])
    assert report is not None
    assert report.session_id == "unknown"
    assert report.frontend == "unknown"
    assert report.brief == "查天氣"
    assert report.summary == "答案"
    assert report.turn_id == f"sub-{report.report_id}"
    assert report.sources == [{"name": "中央社", "url": "https://www.cna.gov.tw/y"}]
    assert report.unresolved == ["降雨機率"]
    assert report.partial is False


async def test_report_is_written_when_the_child_gives_no_answer(cfg, mcp_server):
    tight = replace(cfg, subagent=replace(cfg.subagent, max_steps=1))
    child = MockProvider([Script([ScriptToolCall("t.echo", {"x": "1"})])])
    result, memory = await _call_spawn(tight, mcp_server, child, {"brief": "x", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["summary"] == "(no answer)"
    report = memory.load_report(payload["report_id"])
    assert report is not None
    assert report.summary == "(no answer)"
    assert report.partial is True


async def test_report_is_written_on_a_timeout(cfg, mcp_server):
    tight = replace(cfg, subagent=replace(cfg.subagent, timeout_ms=100))
    child = MockProvider([Script([("delay", 500), "too late"])])
    result, memory = await _call_spawn(tight, mcp_server, child, {"brief": "x", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["partial"] is True
    report = memory.load_report(payload["report_id"])
    assert report is not None
    assert report.partial is True


async def test_fetched_comes_from_the_calls_not_the_sources(cfg, mcp_server):
    child = MockProvider(
        [
            Script([ScriptToolCall("web.search", {"query": "台北天氣"})]),
            Script([ScriptToolCall("web.fetch", {"url": "https://www.cwa.gov.tw/V8/C/"})]),
            Script(["乾冷多雲\nSOURCES: 中央社 https://www.cna.gov.tw/y"]),
        ]
    )
    result, _ = await _call_spawn(
        _with_rules(cfg, "web.search", "web.fetch"),
        mcp_server,
        child,
        {"brief": "查天氣", "tools": ["web.search", "web.fetch"]},
        extra=(("web", _web_server()),),
    )
    payload = result.structured_content
    assert payload["sources"] == [{"name": "中央社", "url": "https://www.cna.gov.tw/y"}]
    assert payload["fetched"] == [
        {"tool": "web.search", "target": "台北天氣", "ok": True},
        {"tool": "web.fetch", "target": "https://www.cwa.gov.tw/V8/C/", "ok": True},
    ]


async def test_session_and_frontend_come_from_the_call_context(cfg, mcp_server):
    child = MockProvider([Script(["答案"])])
    outcome, memory = await _call_spawn_through_gateway(
        cfg,
        mcp_server,
        child,
        {"brief": "x", "tools": ["t.echo"]},
        frontend="voice",
        session="parent-session",
    )
    assert outcome.ok, outcome.content
    payload = outcome.structured
    assert payload is not None
    assert payload["summary"] == "答案"
    report = memory.load_report(payload["report_id"])
    assert report is not None
    assert report.session_id == "parent-session"
    assert report.frontend == "voice"


async def test_transcript_tool_record_keeps_query_and_url(cfg, mcp_server):
    child = MockProvider(
        [
            Script([ScriptToolCall("web.search", {"query": "台北天氣"})]),
            Script([ScriptToolCall("web.fetch", {"url": "https://www.cwa.gov.tw/V8/C/"})]),
            Script(["乾冷多雲"]),
        ]
    )
    await _call_spawn(
        _with_rules(cfg, "web.search", "web.fetch"),
        mcp_server,
        child,
        {"brief": "查天氣", "tools": ["web.search", "web.fetch"]},
        extra=(("web", _web_server()),),
    )
    transcript = next((cfg.data_dir / "subagents").glob("*.jsonl"))
    records = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines()]
    tools = [record for record in records if record["role"] == "tool"]
    assert tools[0]["query"] == "台北天氣"
    assert tools[1]["url"] == "https://www.cwa.gov.tw/V8/C/"


async def test_a_report_that_cannot_be_written_leaves_no_report_id(cfg, mcp_server, monkeypatch):
    monkeypatch.setattr(Memory, "write_report", lambda self, record: "")
    child = MockProvider([Script(["答案"])])
    result, _ = await _call_spawn(cfg, mcp_server, child, {"brief": "x", "tools": ["t.echo"]})
    payload = result.structured_content
    assert payload["report_id"] == ""
    assert payload["summary"] == "答案"
