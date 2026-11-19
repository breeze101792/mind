from __future__ import annotations

import pytest
import pytest_asyncio

from mind.core import config as config_module

CONFIG = """\
schema_version = 1

[daemon]
data_dir = ".mind"
log_level = "warning"

[llm]
provider = "mock"
model = "mock"
first_token_budget_ms = 1000
request_timeout_ms = 5000

[narration]
ack_threshold_ms = 100
progress_threshold_ms = 200
progress_interval_ms = 300
report_coalesce_ms = 50

[permissions]
default = "deny"
timeout_text_ms = 200
timeout_voice_ms = 100
reask_max_per_turn = 1

[tools]
result_max_bytes = 2048
retry_max = 2
denial_max_per_turn = 2
max_tool_rounds = 8

[permissions.rules]
"t.echo" = "allow"
"t.ask" = "ask"
"t.slow" = "allow"
"t.slowlong" = "allow"
"t.big" = "allow"
"t.slow2" = "allow"
"""


@pytest.fixture
def project(tmp_path):
    (tmp_path / "mind.toml").write_text(CONFIG, encoding="utf-8")
    return tmp_path


@pytest.fixture
def cfg(project):
    return config_module.load(project / "mind.toml")


@pytest_asyncio.fixture
async def mcp_server():
    from mcp.server import MCPServer

    server: MCPServer = MCPServer("t")

    @server.tool()
    def echo(x: str) -> str:
        return f"echo:{x}"

    @server.tool()
    def blocked(x: str) -> str:
        return "nope"

    @server.tool()
    def ask(x: str) -> str:
        return "asked"

    @server.tool()
    async def slow() -> str:
        import asyncio

        await asyncio.sleep(0.3)
        return "slow result"

    @server.tool()
    async def slow2() -> str:
        import asyncio

        await asyncio.sleep(1.2)
        return "slow2 result"

    @server.tool()
    async def slowlong() -> str:
        import asyncio

        await asyncio.sleep(0.3)
        return "y" * 1200

    @server.tool()
    def big() -> str:
        return "x" * 5000

    return server
