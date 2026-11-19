from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import httpx
import pytest
from mcp import Client
from mcp.server import MCPServer

from mind.core.llm.mock import MockProvider, Script, ScriptToolCall
from mind.core.mcp.manager import MCPManager
from mind.core.tools.gateway import ToolGateway
from mind.core.bus import EventBus
from mind.core.config import PermissionRule
from mind.core.memory.store import Memory
from mind.websearch.__main__ import main
from mind.websearch.server import build_server, normalize_endpoint
from support import agent_stack

ENDPOINT = "http://search.local"
SLOW_DRIP_S = 1.0


def _json(body: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


async def _tool(server: MCPServer, name: str, args: dict) -> tuple[dict | None, str]:
    async with Client(server) as client:
        result = await client.call_tool(name, args)
    text = result.content[0].text
    if result.is_error:
        return None, text
    return json.loads(text), text


async def test_search_shapes_and_truncates_results():
    payload = {
        "results": [
            {"title": f"t{i}", "url": f"http://e/{i}", "content": "s" * 400, "engine": "e"}
            for i in range(30)
        ]
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        return _json(payload)

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    data, _ = await _tool(server, "search", {"query": "x", "max_results": 8})
    assert data is not None
    assert len(data["items"]) == 8
    assert data["truncated"] is True
    assert all(len(item["snippet"]) <= 300 for item in data["items"])
    assert set(data["items"][0]) == {"title", "url", "snippet", "engine"}


async def test_search_http_error_hides_the_query():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="busy")

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    data, text = await _tool(server, "search", {"query": "secret-token", "max_results": 3})
    assert data is None
    assert "ERR-WS-001" in text
    assert "503" in text
    assert "search.local" in text
    assert "secret-token" not in text


async def test_search_rejects_non_json():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>nope</html>", headers={"content-type": "text/html"})

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    data, text = await _tool(server, "search", {"query": "x"})
    assert data is None
    assert "ERR-WS-002" in text


def test_startup_requires_a_usable_endpoint():
    with pytest.raises(SystemExit):
        main([])
    with pytest.raises(SystemExit):
        normalize_endpoint("http://user:pw@host:1")
    with pytest.raises(SystemExit):
        normalize_endpoint("http://host:1/search?q=1")
    with pytest.raises(SystemExit):
        normalize_endpoint("file:///etc/passwd")
    assert normalize_endpoint("http://host:1/") == "http://host:1"


async def test_fetch_strips_markup_and_keeps_text():
    html = (
        "<html><head><style>body{}</style><script>alert(1)</script></head>"
        "<body><!-- hidden --><p>hello   &amp; world</p><div>second</div></body></html>"
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    data, _ = await _tool(server, "fetch", {"url": "http://page/one"})
    assert data is not None
    assert "hello & world" in data["text"]
    assert "second" in data["text"]
    assert "alert" not in data["text"]
    assert "body{}" not in data["text"]
    assert "hidden" not in data["text"]
    assert data["text"].splitlines()[0] == "[web page http://page/one]"
    assert data["text"].splitlines()[-1] == "[end of page]"


async def test_fetch_returns_json_verbatim():
    body = json.dumps({"name": "測試", "n": 1}, ensure_ascii=False)

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body, headers={"content-type": "application/json"})

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    data, _ = await _tool(server, "fetch", {"url": "http://api/thing"})
    assert data is not None
    assert body in data["text"]


async def test_fetch_rejects_binary_and_missing_types():
    async def png(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})

    async def untyped(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"raw")

    server = build_server(ENDPOINT, transport=httpx.MockTransport(png))
    data, text = await _tool(server, "fetch", {"url": "http://page/png"})
    assert data is None
    assert "ERR-WS-004" in text and "image/png" in text

    server = build_server(ENDPOINT, transport=httpx.MockTransport(untyped))
    data, text = await _tool(server, "fetch", {"url": "http://page/raw"})
    assert data is None
    assert "ERR-WS-004" in text and "(none)" in text


async def test_fetch_truncates_at_the_byte_and_char_limits():
    big = "a" * (3 * 1024 * 1024)

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=big, headers={"content-type": "text/html"})

    server = build_server(ENDPOINT, max_bytes=262_144, transport=httpx.MockTransport(handler))
    data, _ = await _tool(server, "fetch", {"url": "http://page/big", "max_chars": 500})
    assert data is not None
    assert data["truncated"] is True
    assert data["bytes"] == 262_144
    assert len(data["text"]) <= 500


async def test_fetch_rejects_non_http_schemes_without_a_request():
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="nope")

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    data, text = await _tool(server, "fetch", {"url": "file:///etc/passwd"})
    assert data is None
    assert "ERR-WS-004" in text and "file" in text
    assert seen == []


async def test_fetch_honours_the_total_deadline():
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(SLOW_DRIP_S)
        return httpx.Response(200, text="late", headers={"content-type": "text/html"})

    server = build_server(ENDPOINT, timeout_ms=300, transport=httpx.MockTransport(handler))
    started = asyncio.get_running_loop().time()
    data, text = await _tool(server, "fetch", {"url": "http://page/slow"})
    elapsed = asyncio.get_running_loop().time() - started
    assert data is None
    assert "ERR-WS-003" in text
    assert elapsed < SLOW_DRIP_S


async def test_requests_are_plain_gets():
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="ok", headers={"content-type": "text/plain"})

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    await _tool(server, "search", {"query": "q"})
    await _tool(server, "fetch", {"url": "http://page/x"})
    assert [request.method for request in seen] == ["GET", "GET"]
    for request in seen:
        assert "cookie" not in request.headers
        assert "authorization" not in request.headers
        assert request.headers["user-agent"].startswith("mind-websearch/")


async def test_fetch_stops_at_the_redirect_limit():
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"location": "http://page/loop"})

    server = build_server(ENDPOINT, max_redirects=5, transport=httpx.MockTransport(handler))
    data, text = await _tool(server, "fetch", {"url": "http://page/loop"})
    assert data is None
    assert "ERR-WS-005" in text
    assert len(seen) <= 6


async def test_fetch_rejects_credentials_in_the_url():
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="ok")

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    data, text = await _tool(server, "fetch", {"url": "http://user:pass@page/x"})
    assert data is None
    assert "ERR-WS-004" in text
    assert seen == []


async def test_payload_stays_within_its_own_budget():
    chinese = "中" * 6000

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=chinese, headers={"content-type": "text/plain"})

    server = build_server(ENDPOINT, transport=httpx.MockTransport(handler))
    data, text = await _tool(server, "fetch", {"url": "http://page/cn", "max_chars": 6000})
    assert data is not None
    assert data["truncated"] is True
    assert len(json.dumps(data, ensure_ascii=False).encode()) <= 24_576
    assert len(text.encode()) <= 24_576


class _Capture:
    def __init__(self, inner) -> None:
        self._inner = inner
        self.messages: list[list[dict]] = []

    async def stream(self, messages, tools=None, **kwargs):
        self.messages.append([dict(message) for message in messages])
        async for event in self._inner.stream(messages, tools, **kwargs):
            yield event

    async def aclose(self) -> None:
        close = getattr(self._inner, "aclose", None)
        if close is not None:
            await close()


async def test_inline_tool_keeps_the_turn_open(cfg, mcp_server):
    inline_cfg = replace(cfg, tools=replace(cfg.tools, inline=("t.slowlong",), inline_timeout_ms=5000))
    provider = _Capture(MockProvider([Script([ScriptToolCall("t.slowlong", {})]), Script(["kept it"])]))
    async with agent_stack(inline_cfg, mcp_server, provider=provider) as stack:
        sub = stack.bus.subscribe("s13")
        await stack.agent.handle_input(text="go", source="cli", session_id="s13")
        events = []
        async with asyncio.timeout(5.0):
            while True:
                event = await sub.next_event()
                events.append(event)
                if event.type == "turn.end":
                    break
        await asyncio.sleep(0.2)
    assert next(event for event in events if event.type == "turn.end").payload["reason"] == "complete"
    assert not any(event.type == "job.report" for event in events)
    assert sum(1 for event in events if event.type == "narration" and event.payload["kind"] == "ack") == 1
    tool_messages = [
        message
        for batch in provider.messages
        for message in batch
        if message.get("role") == "tool" and message.get("name") == "t.slowlong"
    ]
    assert tool_messages and tool_messages[-1]["content"] == "y" * 1200


async def test_web_tools_are_visible_only_when_allowed(cfg):
    async def handler(request: httpx.Request) -> httpx.Response:
        return _json({"results": []})

    manager = MCPManager()
    await manager.start_inprocess("web", build_server(ENDPOINT, transport=httpx.MockTransport(handler)))
    bus = EventBus()
    memory = Memory(cfg)
    memory.ensure_layout()
    try:
        allowed = replace(
            cfg,
            permissions=replace(
                cfg.permissions,
                rules=(PermissionRule("web.search", "allow"), PermissionRule("web.fetch", "allow")),
            ),
        )
        specs = ToolGateway(allowed, bus, manager, memory).tool_specs_for_model("turn")
        names = {spec["name"] for spec in specs}
        assert {"web.search", "web.fetch"} <= names

        denied = {spec["name"] for spec in ToolGateway(cfg, bus, manager, memory).tool_specs_for_model("turn")}
        assert not {"web.search", "web.fetch"} & denied
    finally:
        await manager.stop()


async def test_each_fetch_writes_one_audit_line(cfg):
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok", headers={"content-type": "text/plain"})

    manager = MCPManager()
    await manager.start_inprocess("web", build_server(ENDPOINT, transport=httpx.MockTransport(handler)))
    bus = EventBus()
    memory = Memory(cfg)
    memory.ensure_layout()
    allowed = replace(cfg, permissions=replace(cfg.permissions, rules=(PermissionRule("web.fetch", "allow"),)))
    gateway = ToolGateway(allowed, bus, manager, memory)
    audit = cfg.data_dir / "audit"
    before = sum(len(path.read_text().splitlines()) for path in audit.glob("*.jsonl")) if audit.exists() else 0
    try:
        outcome = await gateway.call(
            turn_id="turn1",
            call_id="c1",
            name="web.fetch",
            args={"url": "http://page/x"},
            frontend="cli",
            origin_session="s",
            cancel=asyncio.Event(),
        )
    finally:
        await manager.stop()
    after = sum(len(path.read_text().splitlines()) for path in audit.glob("*.jsonl"))
    assert outcome.ok
    assert after - before == 1
