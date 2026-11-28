"""A scripted conversation against the real model: the delivery gate.

Run with `-m model`. Each turn must complete, produce a usable answer, and the
follow-up must show that the previous turn is still in context. This is the test
that answers "does it still behave like a conversation".
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from mind.core import config as config_module
from mind.core.agent import Agent
from mind.core.bus import EventBus
from mind.core.compression import Compressor
from mind.core.jobs import JobManager
from mind.core.llm.ollama import OllamaProvider
from mind.core.mcp.manager import MCPManager
from mind.core.memory.server import build_server as build_memory_server
from mind.core.memory.store import Memory
from mind.core.narration import Narration
from mind.core.tools.gateway import ToolGateway

pytestmark = [pytest.mark.model, pytest.mark.slow]

TURNS = [
    "My favourite editor is neovim, and I work mostly in Rust. Please remember that.",
    "What is my favourite editor?",
    "And which language did I say I work in?",
]
TURN_TIMEOUT_S = 90.0


@pytest.fixture(scope="module")
def live_config(tmp_path_factory):
    repo_config = Path(__file__).resolve().parents[1] / "mind.toml"
    if not repo_config.exists():
        pytest.skip("mind.toml with an LLM endpoint is missing")
    cfg = config_module.load(repo_config)
    return replace(cfg, data_dir=tmp_path_factory.mktemp("conversation"))


async def test_three_turn_conversation(live_config):
    cfg = live_config
    bus = EventBus()
    memory = Memory(cfg)
    memory.ensure_layout()
    mcp = MCPManager()
    # Mirror production: the memory tools are part of every session.
    await mcp.start_inprocess("memory", build_memory_server(memory))
    gateway = ToolGateway(cfg, bus, mcp, memory)
    narration = Narration(cfg, bus)
    jobs = JobManager(cfg, bus, narration, memory)
    jobs.set_gateway(gateway)
    provider = OllamaProvider(cfg.llm)
    compressor = Compressor(cfg, provider, memory)
    agent = Agent(cfg, bus, provider, gateway, jobs, narration, memory, compressor, frontends=lambda: 1)
    await agent.start()
    narration_task = asyncio.create_task(narration.run())
    subscription = bus.subscribe("conversation")

    answers: list[str] = []
    try:
        for index, text in enumerate(TURNS, start=1):
            await agent.handle_input(text=text, source="voice", session_id="conversation")
            async with asyncio.timeout(TURN_TIMEOUT_S):
                while True:
                    event = await subscription.next_event()
                    if event.type == "turn.end":
                        assert event.payload["reason"] == "complete", event.payload
                        break
                    if event.type == "assistant.end":
                        answer = (event.payload.get("spoken_text") or "").strip()
                        answers.append(answer)
            assert answers[-1], f"turn {index} produced no answer"
            print(f"\nturn {index}: {answers[-1][:160]}")
    finally:
        await agent.stop()
        compressor.preempt(None)
        await compressor.aclose()
        await mcp.stop()
        narration.stop()
        narration_task.cancel()
        await provider.aclose()

    assert len(answers) == len(TURNS)
    assert "neovim" in answers[1].lower(), answers[1]
    assert "rust" in answers[2].lower(), answers[2]
