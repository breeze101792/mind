from __future__ import annotations

import pytest

from mcp import Client

from mind.toolshell.server import build_server


@pytest.fixture
def shell_server(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("hello\nworld\n", encoding="utf-8")
    (root / "big.bin").write_bytes(b"\x00\x01\x02")
    return build_server([str(root)]), root


async def test_lists_and_reads_inside_root(shell_server):
    server, root = shell_server
    async with Client(server) as client:
        listing = await client.call_tool("fs_list", {"path": str(root)})
        assert not listing.is_error
        assert {item["name"] for item in listing.structured_content["items"]} == {"a.txt", "big.bin"}
        read = await client.call_tool("fs_read", {"path": str(root / "a.txt")})
        assert "1: hello" in read.content[0].text


async def test_rejects_paths_outside_root(shell_server):
    server, _ = shell_server
    async with Client(server) as client:
        result = await client.call_tool("fs_read", {"path": "/etc/passwd"})
        assert result.is_error


async def test_rejects_dotdot(shell_server):
    server, root = shell_server
    async with Client(server) as client:
        result = await client.call_tool("fs_read", {"path": str(root / ".." / "a.txt")})
        assert result.is_error


async def test_rejects_binary(shell_server):
    server, root = shell_server
    async with Client(server) as client:
        result = await client.call_tool("fs_read", {"path": str(root / "big.bin")})
        assert result.is_error


async def test_listing_truncates(shell_server):
    server, root = shell_server
    for index in range(5):
        (root / f"f{index}.txt").write_text("x", encoding="utf-8")
    async with Client(server) as client:
        result = await client.call_tool("fs_list", {"path": str(root), "max_entries": 2})
        assert result.structured_content["truncated"] is True
        assert len(result.structured_content["items"]) == 2


async def test_grep_is_literal(shell_server):
    server, root = shell_server
    async with Client(server) as client:
        result = await client.call_tool("grep", {"pattern": "wor", "path": str(root)})
        assert result.structured_content["items"][0]["line"] == 2
