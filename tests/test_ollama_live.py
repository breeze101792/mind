"""Live tests against a real Ollama endpoint. Run with `-m model`."""

from __future__ import annotations

import asyncio
import os
import time

import httpx
import pytest

from mind.core import config as config_module
from mind.core.agent import Agent
from mind.core.bus import EventBus
from mind.core.jobs import JobManager
from mind.core.llm.base import Done, TextDelta, ToolCalls
from mind.core.llm.ollama import OllamaProvider
from mind.core.mcp.manager import MCPManager
from mind.core.memory.store import Memory
from mind.core.narration import Narration
from mind.core.tools.gateway import ToolGateway
from mind.toolshell.server import build_server

pytestmark = pytest.mark.model

BASE_URL = os.environ.get("MIND_LIVE_BASE_URL", "http://127.0.0.1:11434")
MODEL = os.environ.get("MIND_LIVE_MODEL", "deepseek-v4.1-flash:cloud")
PROBE_TIMEOUT_S = 2.0
STREAM_TIMEOUT_S = 60.0
AGENT_TIMEOUT_S = 120.0

LIVE_CONFIG = f"""\
schema_version = 1

[daemon]
data_dir = ".mind"
log_level = "warning"

[llm]
provider = "ollama"
model = "{MODEL}"
base_url = "{BASE_URL}"
first_token_budget_ms = 30000
request_timeout_ms = 120000

[narration]
ack_threshold_ms = 800
progress_threshold_ms = 20000
progress_interval_ms = 60000

[permissions]
default = "deny"
timeout_text_ms = 5000

[tools]
result_max_bytes = 4096

[permissions.rules]
"shell.fs_list" = "allow"
"""


def _available() -> bool:
    try:
        response = httpx.get(f"{BASE_URL}/api/tags", timeout=PROBE_TIMEOUT_S)
        response.raise_for_status()
    except Exception:
        return False
    names = {entry.get("name") or entry.get("model") for entry in response.json().get("models", [])}
    return MODEL in names


@pytest.fixture(scope="module")
def live_model() -> str:
    if not _available():
        pytest.skip(f"ollama model {MODEL} not available at {BASE_URL}")
    return MODEL


@pytest.fixture
def live_cfg(tmp_path):
    path = tmp_path / "mind.toml"
    path.write_text(LIVE_CONFIG, encoding="utf-8")
    return config_module.load(path)


async def test_live_streaming_produces_text_within_budget(live_model):
    provider = OllamaProvider(
        config_module.LLMConfig(model=live_model, base_url=BASE_URL, first_token_budget_ms=30000, request_timeout_ms=120000)
    )
    started = time.monotonic()
    first_token: float | None = None
    text: list[str] = []
    reason = "none"
    try:
        async with asyncio.timeout(STREAM_TIMEOUT_S):
            async for event in provider.stream([{"role": "user", "content": "用一句中文回答：2 加 2 等於多少？"}]):
                if isinstance(event, TextDelta):
                    first_token = first_token or time.monotonic() - started
                    text.append(event.text)
                elif isinstance(event, Done):
                    reason = event.reason
    finally:
        await provider.aclose()
    print(f"\nfirst_token_s={first_token:.2f} total_s={time.monotonic() - started:.2f}")
    assert reason == "complete"
    assert "".join(text).strip()


async def test_live_model_emits_a_tool_call(live_model):
    provider = OllamaProvider(
        config_module.LLMConfig(model=live_model, base_url=BASE_URL, first_token_budget_ms=30000, request_timeout_ms=120000)
    )
    tool = {
        "name": "fs_list",
        "description": "List a directory. Read-only.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        "server": "shell",
        "definition_hash": "live",
    }
    calls = []
    try:
        async with asyncio.timeout(STREAM_TIMEOUT_S):
            async for event in provider.stream(
                [{"role": "user", "content": "列出 /tmp 目錄的內容"}], [tool]
            ):
                if isinstance(event, ToolCalls):
                    calls.extend(event.calls)
    finally:
        await provider.aclose()
    assert calls, "the model did not ask for the tool"
    assert calls[0].name == "fs_list"
    assert "path" in calls[0].arguments


async def test_live_agent_reaches_the_filesystem(live_model, live_cfg):
    bus = EventBus()
    memory = Memory(live_cfg)
    memory.ensure_layout()
    mcp = MCPManager()
    status = await mcp.start_inprocess("shell", build_server(["/tmp"]))
    assert status.up, status.error

    provider = OllamaProvider(
        config_module.LLMConfig(
            model=live_model, base_url=BASE_URL, first_token_budget_ms=30000, request_timeout_ms=120000
        )
    )
    gateway = ToolGateway(live_cfg, bus, mcp, memory)
    narration = Narration(live_cfg, bus)
    jobs = JobManager(live_cfg, bus, narration, memory)
    jobs.set_gateway(gateway)
    agent = Agent(live_cfg, bus, provider, gateway, jobs, narration, memory, frontends=lambda: 1)
    await agent.start()
    sub = bus.subscribe("live")

    try:
        await agent.handle_input(text="列出 /tmp 目錄裡前五個項目的名稱", source="cli", session_id="live")
        events = []
        async with asyncio.timeout(AGENT_TIMEOUT_S):
            while True:
                event = await sub.next_event()
                events.append(event)
                if event.type == "turn.end":
                    break

        tool_calls = [event for event in events if event.type == "tool.call"]
        assert tool_calls, "the agent never reached the filesystem tool"
        assert tool_calls[0].payload["tool"] == "fs_list"
        assert tool_calls[0].payload["decision"] == "allow"
        end = next(event for event in events if event.type == "assistant.end")
        assert end.payload["spoken_text"] or end.payload["display_text"]
        print(f"\nanswer: {end.payload['display_text'][:200]}")
    finally:
        await agent.stop()
        await mcp.stop()
        await provider.aclose()
