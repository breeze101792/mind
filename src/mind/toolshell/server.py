"""Read-only filesystem tools exposed over MCP."""

from __future__ import annotations

import argparse
import fnmatch
import os
from pathlib import Path
from typing import Any, Iterable

from mcp.server import MCPServer

MAX_ENTRIES_LIMIT = 1000
MAX_LINES_LIMIT = 2000
MAX_RESULTS_LIMIT = 1000
MAX_MATCHES_LIMIT = 500
MAX_DEPTH = 8
MAX_FILE_BYTES = 1024 * 1024
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", ".mind"})


class PathRejected(Exception):
    pass


def _resolve(raw: str, roots: tuple[Path, ...]) -> Path:
    if ".." in Path(raw).parts:
        raise PathRejected(f"path outside allowed roots: {[str(r) for r in roots]}")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (roots[0] if roots else Path.cwd()) / candidate
    resolved = candidate.resolve(strict=False)
    if not any(_is_within(resolved, root) for root in roots):
        raise PathRejected(f"path outside allowed roots: {[str(r) for r in roots]}")
    return resolved


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _walk(root: Path, depth: int, out: list[Path], limit: int) -> bool:
    if depth > MAX_DEPTH or len(out) >= limit:
        return len(out) >= limit
    try:
        entries = list(os.scandir(root))
    except OSError:
        return False
    for entry in entries:
        if len(out) >= limit:
            return True
        out.append(Path(entry.path))
        if entry.is_dir(follow_symlinks=False) and entry.name not in SKIP_DIRS:
            if _walk(Path(entry.path), depth + 1, out, limit):
                return True
    return False


def build_server(roots: Iterable[str]) -> MCPServer[Any]:
    resolved_roots = tuple(Path(root).resolve() for root in roots)
    if not resolved_roots:
        raise SystemExit("toolshell requires at least one --root")
    server: MCPServer[Any] = MCPServer("mind-toolshell")

    @server.tool(description="List a directory. Read-only.")
    def fs_list(path: str, recursive: bool = False, max_entries: int = 200) -> dict[str, Any]:
        limit = max(1, min(max_entries, MAX_ENTRIES_LIMIT))
        target = _resolve(path, resolved_roots)
        if not target.exists():
            raise ValueError(f"not found: {path}")
        if not target.is_dir():
            raise ValueError(f"not a directory: {path}")
        items: list[dict[str, Any]] = []
        truncated = False
        if recursive:
            found: list[Path] = []
            truncated = _walk(target, 1, found, limit + 1)
            for path_entry in found[:limit]:
                stat = path_entry.stat()
                items.append(
                    {
                        "name": path_entry.name,
                        "type": "dir" if path_entry.is_dir() else "file",
                        "size": stat.st_size,
                        "mtime": int(stat.st_mtime),
                    }
                )
        else:
            entries = sorted(os.scandir(target), key=lambda entry: entry.name)
            truncated = len(entries) > limit
            for entry in entries[:limit]:
                stat = entry.stat(follow_symlinks=False)
                items.append(
                    {
                        "name": entry.name,
                        "type": "dir" if entry.is_dir(follow_symlinks=False) else "file",
                        "size": stat.st_size,
                        "mtime": int(stat.st_mtime),
                    }
                )
        return {"items": items, "truncated": truncated}

    @server.tool(description="Read a text file by line range. Read-only.")
    def fs_read(path: str, start_line: int = 1, max_lines: int = 200) -> dict[str, Any]:
        target = _resolve(path, resolved_roots)
        if not target.exists():
            raise ValueError(f"not found: {path}")
        if target.is_dir():
            raise ValueError("is a directory")
        size = target.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ValueError(f"file too large: {size} bytes (limit {MAX_FILE_BYTES})")
        raw = target.read_bytes()
        if b"\x00" in raw:
            raise ValueError("binary file")
        lines = raw.decode("utf-8", errors="replace").splitlines()
        start = max(1, start_line)
        count = max(1, min(max_lines, MAX_LINES_LIMIT))
        window = lines[start - 1 : start - 1 + count]
        text = "\n".join(f"{start + offset}: {line}" for offset, line in enumerate(window))
        return {"text": text, "total_lines": len(lines), "truncated": start - 1 + count < len(lines)}

    @server.tool(description="Find files by name glob under a root. Read-only.")
    def fs_find(root: str, glob: str, max_results: int = 100) -> dict[str, Any]:
        limit = max(1, min(max_results, MAX_RESULTS_LIMIT))
        target = _resolve(root, resolved_roots)
        found: list[Path] = []
        truncated = _walk(target, 1, found, limit * 20)
        matches = [str(path) for path in found if fnmatch.fnmatchcase(path.name, glob)][:limit]
        return {"items": matches, "truncated": truncated or len(matches) == limit}

    @server.tool(description="Plain-text search inside files. Read-only, no regex.")
    def grep(pattern: str, path: str, ignore_case: bool = False, max_matches: int = 100) -> dict[str, Any]:
        limit = max(1, min(max_matches, MAX_MATCHES_LIMIT))
        target = _resolve(path, resolved_roots)
        needle = pattern.lower() if ignore_case else pattern
        files: list[Path] = []
        if target.is_file():
            files = [target]
        else:
            found: list[Path] = []
            _walk(target, 1, found, 5000)
            files = [p for p in found if p.is_file()]
        matches: list[dict[str, Any]] = []
        for file in files:
            if len(matches) >= limit:
                break
            try:
                if file.stat().st_size > MAX_FILE_BYTES:
                    continue
                data = file.read_bytes()
            except OSError:
                continue
            if b"\x00" in data:
                continue
            for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
                haystack = line.lower() if ignore_case else line
                if needle in haystack:
                    matches.append({"file": str(file), "line": number, "text": line[:400]})
                    if len(matches) >= limit:
                        break
        return {"items": matches, "truncated": len(matches) >= limit}

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mind.toolshell")
    parser.add_argument("--root", action="append", default=[], help="allowed root directory")
    args = parser.parse_args(argv)
    build_server(args.root).run("stdio")


if __name__ == "__main__":
    main()
