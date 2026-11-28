"""Live tool coverage: every MCP tool exercised through a real conversation.

Opt in with `-m model`. Needs the Ollama endpoint from `MIND_LIVE_BASE_URL`
(default 127.0.0.1:11434) and the model from `MIND_LIVE_MODEL`. The web tools
also need a SearXNG endpoint, taken from `MIND_LIVE_SEARXNG_URL` or from the
local (unversioned) `mind.toml`; without one those tests skip.

Every case sends ordinary Chinese speech into the agent loop, then checks the
audit log for the tool that was actually called and that something was said
back. Nothing is mocked: real model, real MCP servers, real network.

Run everything:
    uv run pytest -m model -q
Run one tool:
    uv run pytest -m model -q tests/test_live_tools.py -k fs_find
"""

from __future__ import annotations

import asyncio
import json
import os
import tomllib
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from mind.core import agent as agent_module
from mind.core import config as config_module
from mind.core.bus import EventBus
from mind.core.compression import Compressor
from mind.core.jobs import JobManager
from mind.core.llm import ollama
from mind.core.mcp.manager import MCPManager
from mind.core.memory.server import build_server as build_memory_server
from mind.core.memory.store import Memory
from mind.core.narration import Narration
from mind.core.subagents.server import build_server as build_subagent_server
from mind.core.tools.gateway import ToolGateway
from mind.toolshell.server import build_server as build_shell_server
from mind.websearch.server import build_server as build_web_server

pytestmark = pytest.mark.model

BASE_URL = os.environ.get("MIND_LIVE_BASE_URL", "http://127.0.0.1:11434")
MODEL = os.environ.get("MIND_LIVE_MODEL", "deepseek-v4.1-flash:cloud")
SEARXNG_ENV = "MIND_LIVE_SEARXNG_URL"
PROBE_TIMEOUT_S = 2.0
TURN_TIMEOUT_S = 120.0

LIVE_CONFIG = """\
schema_version = 1

[daemon]
data_dir = ".mind"
log_level = "warning"

[llm]
provider = "ollama"
model = "{model}"
base_url = "{base_url}"
first_token_budget_ms = 30000
request_timeout_ms = 120000

[narration]
ack_threshold_ms = 800
progress_threshold_ms = 20000
progress_interval_ms = 60000
report_coalesce_ms = 200

[permissions]
default = "deny"
timeout_text_ms = 5000
timeout_voice_ms = 3000
reask_max_per_turn = 1

[tools]
inline = []
inline_timeout_ms = 25000
max_tool_rounds = 8

[subagent]
timeout_ms = 25000

[permissions.rules]
"shell.fs_list" = "allow"
"shell.fs_read" = "allow"
"shell.fs_find" = "allow"
"shell.grep" = "allow"
"web.search" = "allow"
"web.fetch" = "allow"
"memory.write_memory" = "allow"
"memory.write_note" = "allow"
"subagent.spawn" = "allow"
"""


def _model_available() -> bool:
    try:
        response = httpx.get(f"{BASE_URL}/api/tags", timeout=PROBE_TIMEOUT_S)
        response.raise_for_status()
    except Exception:
        return False
    names = {entry.get("name") or entry.get("model") for entry in response.json().get("models", [])}
    return MODEL in names


def _searxng_url() -> str | None:
    configured = os.environ.get(SEARXNG_ENV)
    if configured:
        return configured
    path = Path(__file__).resolve().parent.parent / "mind.toml"
    if not path.exists():
        return None
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    for server in raw.get("mcp", {}).get("servers", {}).values():
        args = server.get("args", [])
        if "--searxng-url" in args:
            return args[args.index("--searxng-url") + 1]
    return None


def _searxng_available(url: str | None) -> bool:
    if not url:
        return False
    try:
        httpx.get(url, timeout=PROBE_TIMEOUT_S)
    except httpx.ConnectError:
        return False
    except Exception:
        return True
    return True


@pytest.fixture(scope="session")
def live_model() -> str:
    if not _model_available():
        pytest.skip(f"ollama model {MODEL} not available at {BASE_URL}")
    return MODEL


@pytest.fixture(scope="session")
def live_web() -> str:
    url = _searxng_url()
    if not _searxng_available(url):
        pytest.skip(f"no SearXNG endpoint (set {SEARXNG_ENV} or [mcp.servers.web] in mind.toml)")
    return url or ""


@dataclass
class Answer:
    speech: str
    ack: str
    tools: list[str]
    suspended: bool


@dataclass
class Stack:
    cfg: config_module.Config
    agent: agent_module.Agent
    bus: EventBus
    memory: Memory
    mcp: MCPManager
    workspace: Path


@asynccontextmanager
async def live_stack(tmp_path: Path, *, web: str | None = None):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("color: blue\ntodo: rotate logs\n", encoding="utf-8")
    (workspace / "alpha.md").write_text("# alpha\nnothing to see\n", encoding="utf-8")
    (workspace / "beta.md").write_text("# beta\n", encoding="utf-8")
    (workspace / "delta.txt").write_text("status: ready\n", encoding="utf-8")
    (workspace / "sub").mkdir()
    (workspace / "sub" / "nested.txt").write_text("nested: yes\n", encoding="utf-8")

    config_path = tmp_path / "mind.toml"
    config_path.write_text(LIVE_CONFIG.format(model=MODEL, base_url=BASE_URL), encoding="utf-8")
    cfg = config_module.load(config_path)

    bus = EventBus()
    memory = Memory(cfg)
    memory.ensure_layout()
    mcp = MCPManager()
    gateway = ToolGateway(cfg, bus, mcp, memory)
    narration = Narration(cfg, bus)
    jobs = JobManager(cfg, bus, narration, memory)
    jobs.set_gateway(gateway)
    provider = ollama.create(cfg.llm)
    servers = [
        ("shell", build_shell_server([str(workspace)])),
        ("memory", build_memory_server(memory)),
    ]
    if web:
        servers.append(("web", build_web_server(web)))
    for name, server in servers:
        status = await mcp.start_inprocess(name, server)
        assert status.up, status.error
    await mcp.start_inprocess(
        "subagent", build_subagent_server(provider=provider, gateway=gateway, memory=memory, cfg=cfg)
    )

    compressor = Compressor(cfg, provider, memory)
    agent = agent_module.Agent(
        cfg, bus, provider, gateway, jobs, narration, memory, compressor, frontends=lambda: 1
    )
    await agent.start()
    narration_task = asyncio.create_task(narration.run())
    try:
        yield Stack(cfg=cfg, agent=agent, bus=bus, memory=memory, mcp=mcp, workspace=workspace)
    finally:
        await agent.stop()
        compressor.preempt(None)
        await compressor.aclose()
        narration.stop()
        narration_task.cancel()
        with suppress(asyncio.CancelledError):
            await narration_task
        await mcp.stop()
        if hasattr(provider, "aclose"):
            await provider.aclose()


def _audit(data_dir: Path) -> list[dict]:
    records: list[dict] = []
    directory = data_dir / "audit"
    if not directory.exists():
        return records
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


def _names(records: list[dict]) -> list[str]:
    return [f"{record['server']}.{record['tool']}" for record in records]


@dataclass
class Chat:
    stack: Stack
    session_id: str = "live"
    events: list = field(default_factory=list)
    _sub: object = None

    def __post_init__(self) -> None:
        self._sub = self.stack.bus.subscribe(self.session_id)

    async def send(self, text: str) -> int:
        self.events = []
        mark = len(_audit(self.stack.cfg.data_dir))
        await self.stack.agent.handle_input(text=text, source="voice", session_id=self.session_id)
        return mark

    async def next_event(self, timeout: float = TURN_TIMEOUT_S):
        event = await asyncio.wait_for(self._sub.next_event(), timeout=timeout)  # type: ignore[union-attr]
        self.events.append(event)
        return event

    async def answer(self, text: str, timeout: float = TURN_TIMEOUT_S) -> Answer:
        mark = await self.send(text)
        ack = ""
        suspended = False
        async with asyncio.timeout(timeout):
            while True:
                event = await self.next_event()
                if event.type == "assistant.end":
                    if event.payload.get("kind") == "user":
                        ack = event.payload.get("spoken_text") or ""
                    elif event.payload.get("kind") == "report":
                        suspended = True
                elif event.type == "turn.end":
                    if event.payload["reason"] == "suspended":
                        suspended = True
                        continue
                    if not suspended:
                        said = self._said_this_turn()
                        return Answer(said, ack, _names(_audit(self.stack.cfg.data_dir)[mark:]), False)
                elif event.type == "job.report":
                    return Answer(event.payload["text"], ack, _names(_audit(self.stack.cfg.data_dir)[mark:]), True)

    def _said_this_turn(self) -> str:
        for event in reversed(self.events):
            if event.type == "assistant.end" and event.payload.get("kind") == "user":
                return event.payload.get("display_text") or ""
        return ""


def _expect(answer: Answer, tool: str) -> None:
    assert tool in answer.tools, f"{tool} was not called; the turn used {answer.tools}"
    assert answer.speech.strip(), f"nothing was said back for {tool}"


async def _run_prompts(chat: Chat, tool: str, prompts: list[str]) -> None:
    for prompt in prompts:
        answer = await chat.answer(prompt)
        _expect(answer, tool)
        print(f"\n{tool} <- {prompt}\n  said: {answer.speech[:120]}\n  used: {answer.tools}")



async def test_live_fs_list_through_conversation(tmp_path, live_model):
    async with live_stack(tmp_path) as stack:
        chat = Chat(stack)
        ws = stack.workspace
        await _run_prompts(
            chat,
            "shell.fs_list",
            [
                f"用 fs_list 列出 {ws} 目錄裡有哪些檔案",
                f"再用 fs_list 遞迴看一次 {ws}，告訴我總共有幾個項目",
                f"Use fs_list to show what is inside {ws}",
                f"Use fs_list with recursive on {ws} and tell me how deep the tree goes",
            ],
        )


async def test_live_fs_read_through_conversation(tmp_path, live_model):
    async with live_stack(tmp_path) as stack:
        chat = Chat(stack)
        ws = stack.workspace
        await _run_prompts(
            chat,
            "shell.fs_read",
            [
                f"用 fs_read 讀 {ws}/notes.txt 的第一行",
                f"fs_read 讀 {ws}/beta.md，它的標題是什麼",
                f"Read {ws}/alpha.md with fs_read and tell me what the second line says",
                f"Use fs_read on {ws}/delta.txt and tell me what it says",
            ],
        )


async def test_live_fs_find_through_conversation(tmp_path, live_model):
    async with live_stack(tmp_path) as stack:
        chat = Chat(stack)
        ws = stack.workspace
        await _run_prompts(
            chat,
            "shell.fs_find",
            [
                f"用 fs_find 在 {ws} 底下找出所有 .md 檔",
                f"fs_find 找 {ws} 裡檔名以 notes 開頭的檔案",
                f"Use fs_find to find every .txt file under {ws}",
                f"Find files named nested* under {ws} with fs_find",
            ],
        )


async def test_live_grep_through_conversation(tmp_path, live_model):
    async with live_stack(tmp_path) as stack:
        chat = Chat(stack)
        ws = stack.workspace
        await _run_prompts(
            chat,
            "shell.grep",
            [
                f"用 grep 在 {ws} 裡搜尋 todo",
                f"grep 搜 {ws} 裡的 ROTATE，忽略大小寫",
                f"Use grep to search for 'nothing to see' inside {ws}/alpha.md",
                f"Grep {ws}/sub for 'nested'",
            ],
        )


async def test_live_web_search_through_conversation(tmp_path, live_model, live_web):
    async with live_stack(tmp_path, web=live_web) as stack:
        chat = Chat(stack)
        await _run_prompts(
            chat,
            "web.search",
            [
                "查一下台中李方艾美酒店的地址",
                "查一下台積電今天的股價",
                "Look up the address of Taipei 101",
                "Search for tomorrow's weather in Kaohsiung",
            ],
        )


async def test_live_web_fetch_through_conversation(tmp_path, live_model, live_web):
    async with live_stack(tmp_path, web=live_web) as stack:
        chat = Chat(stack)
        await _run_prompts(
            chat,
            "web.fetch",
            [
                "用 web.fetch 打開 https://example.com ，它的標題是什麼",
                "抓 https://example.org 的內容，用一句話說是什麼",
                "Use web.fetch on https://www.iana.org/help/example-domains and summarise it",
                "Fetch https://example.net with web.fetch and tell me the first line",
            ],
        )


async def test_live_write_memory_through_conversation(tmp_path, live_model):
    async with live_stack(tmp_path) as stack:
        chat = Chat(stack)
        await _run_prompts(
            chat,
            "memory.write_memory",
            [
                "用 write_memory 記住：我固定用 neovim 當編輯器",
                "用 write_memory 記住：我的專案都放在 ~/projects",
                "Use write_memory to remember that I prefer short answers",
                "Use write_memory to remember that I work on embedded systems",
            ],
        )
        permanent = stack.memory.load_permanent().lower()
        assert "neovim" in permanent and "embedded" in permanent


async def test_live_write_note_through_conversation(tmp_path, live_model):
    async with live_stack(tmp_path) as stack:
        chat = Chat(stack)
        await _run_prompts(
            chat,
            "memory.write_note",
            [
                "用 write_note 寫一則筆記，slug 用 build-steps：這個專案用 uv run mind daemon 啟動",
                "用 write_note 寫一則筆記，slug 用 audio-path：語音前端是 uv run mind-audio session",
                "Use write_note with slug test-command to note that tests run with uv run pytest",
                "Use write_note with slug logs-path to note that the log lives in .mind/logs/mind.log",
            ],
        )
        notes = list((stack.cfg.data_dir / "notes").glob("*.md"))
        assert len(notes) >= 4, notes


async def test_live_subagent_spawn_through_conversation(tmp_path, live_model, live_web):
    async with live_stack(tmp_path, web=live_web) as stack:
        chat = Chat(stack)
        for prompt in (
            "用 subagent.spawn 去查台中李方艾美酒店的地址",
            "用 subagent.spawn 查台積電今天的股價",
            "Use subagent.spawn to look up tomorrow's weather in Kaohsiung",
            "Use subagent.spawn to look up the address of Taipei 101",
        ):
            answer = await chat.answer(prompt)
            _expect(answer, "subagent.spawn")
            assert answer.suspended, "a subagent task must suspend the turn and report later"
            assert list((stack.cfg.data_dir / "subagents").glob("*.jsonl"))


async def test_live_lookup_keeps_the_conversation_open(tmp_path, live_model, live_web):
    async with live_stack(tmp_path, web=live_web) as stack:
        chat = Chat(stack)
        await chat.send("查一下台北明天的天氣")
        event = await chat.next_event()
        while event.type != "turn.start":
            event = await chat.next_event()
        turn_id = event.payload["turn_id"]
        event = await chat.next_event()
        while event.type != "turn.end":
            event = await chat.next_event()
        assert event.payload["reason"] == "suspended"
        # ADR-0018: exactly one announcement, either the model's own sentence or
        # the mechanism's acknowledgement, never both.
        acks = [
            item.payload["text"]
            for item in chat.events
            if item.type == "narration"
            and item.payload.get("turn_id") == turn_id
            and item.payload.get("kind") == "ack"
        ]
        ended = next(
            item
            for item in chat.events
            if item.type == "assistant.end" and item.payload.get("turn_id") == turn_id
        )
        said = ended.payload["display_text"].strip()
        assert said or acks, "the turn must announce the lookup before the answer exists"
        assert not (said and acks), "the announcement must not be spoken twice"

        await chat.send("Skip the lookup for now and say one encouraging sentence while we wait")
        start = await chat.next_event()
        while start.type != "turn.start":
            start = await chat.next_event()
        chat_turn = start.payload["turn_id"]
        answer = await chat.next_event()
        while answer.type != "assistant.end" or answer.payload.get("kind") != "user":
            answer = await chat.next_event()
        assert answer.payload["display_text"].strip(), "the chat turn must be answered while the lookup runs"
        assert not [
            item
            for item in chat.events
            if item.type == "tool.call" and item.payload.get("turn_id") == chat_turn
        ], "the chat turn must not start its own tool call"

        report = await chat.next_event()
        while report.type != "job.report":
            report = await chat.next_event()
        assert report.payload["text"].strip(), "the finished lookup must be reported"
        assert chat.events.index(report) > chat.events.index(answer)


async def test_live_two_lookups_and_a_plain_turn_in_one_session(tmp_path, live_model, live_web):
    async with live_stack(tmp_path, web=live_web) as stack:
        chat = Chat(stack)
        first = await chat.answer("Look up the address of Le Meridien Taichung")
        assert first.suspended and first.speech.strip() and "web.search" in first.tools

        plain = await chat.answer("你叫什麼名字")
        assert not plain.suspended and plain.speech.strip()

        second = await chat.answer("查一下台積電今天的股價")
        assert second.suspended and second.speech.strip() and "web.search" in second.tools


async def test_live_shell_then_lookup_in_one_session(tmp_path, live_model, live_web):
    async with live_stack(tmp_path, web=live_web) as stack:
        chat = Chat(stack)
        listing = await chat.answer(f"Use fs_list to look at {stack.workspace}")
        _expect(listing, "shell.fs_list")

        lookup = await chat.answer("查一下台北明天的天氣")
        assert lookup.suspended and "web.search" in lookup.tools
        assert lookup.speech.strip()
