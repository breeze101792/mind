from __future__ import annotations

from mcp import Client

from mind.core.memory.server import build_server
from mind.core.memory.store import Memory


async def test_model_can_write_memory_through_mcp(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    memory.active_session = "s1"
    async with Client(build_server(memory)) as client:
        result = await client.call_tool(
            "write_memory",
            {"kind": "preference", "body": "editor is neovim", "reason": "user said so"},
        )
    assert not result.is_error
    assert result.structured_content["id"].startswith("MEM-")
    files = list((cfg.data_dir / "memory" / "permanent").glob("*.md"))
    assert files and "editor is neovim" in files[0].read_text(encoding="utf-8")
    assert memory.search("neovim")


async def test_memory_tool_rejects_bad_kind(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    async with Client(build_server(memory)) as client:
        result = await client.call_tool("write_memory", {"kind": "nonsense", "body": "x", "reason": "y"})
    assert result.is_error


async def test_note_roundtrip(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    async with Client(build_server(memory)) as client:
        result = await client.call_tool("write_note", {"slug": "layout", "title": "專案佈局", "body": "src 放程式"})
    assert not result.is_error
    assert (cfg.data_dir / "notes" / "layout.md").exists()
    assert memory.search("佈局")


async def test_note_tool_rejects_a_slug_that_leaves_the_notes_dir(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    async with Client(build_server(memory)) as client:
        result = await client.call_tool("write_note", {"slug": "../../x", "title": "t", "body": "b"})
    assert result.is_error
    assert "ERR-MEM-007" in str(result.content)
    assert not (cfg.data_dir.parent / "x.md").exists()
