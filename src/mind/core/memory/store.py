"""Session transcripts, permanent memory, notes, and tool audit."""

from __future__ import annotations

import secrets
import time
from pathlib import Path
from typing import Any, Iterable

from ..config import Config
from ..llm.base import Message

SCHEMA_VERSION = 1
ID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
SESSION_TAIL_BYTES = 256 * 1024


def new_id() -> str:
    """Monotonic, lexicographically sortable 26-character id (ULID-shaped)."""
    millis = int(time.time() * 1000)
    entropy = secrets.randbits(80)
    value = (millis << 80) | entropy
    chars = []
    for _ in range(26):
        chars.append(ID_ALPHABET[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


class Memory:
    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg
        self._root = cfg.data_dir

    def ensure_layout(self) -> None:
        for name in ("sessions", "memory/permanent", "notes", "audit", "jobs", "outbox", "logs"):
            (self._root / name).mkdir(parents=True, exist_ok=True)

    def session_path(self, session_id: str) -> Path:
        return self._root / "sessions" / f"{session_id}.jsonl"

    async def append_turn(self, session_id: str, record: dict[str, Any]) -> int:
        record = {"schema_version": SCHEMA_VERSION, **record}
        path = self.session_path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        seq = self._last_seq(path) + 1
        record["seq"] = seq
        line = _dumps(record) + "\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
        return seq

    def _last_seq(self, path: Path) -> int:
        if not path.exists():
            return 0
        tail = _read_tail(path)
        for line in reversed(tail.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                return int(_loads(line).get("seq", 0))
            except Exception:
                continue
        return 0

    def load_recent(self, session_id: str, max_turns: int = 40) -> list[Message]:
        path = self.session_path(session_id)
        if not path.exists():
            return []
        records: list[dict[str, Any]] = []
        for line in _read_tail(path).splitlines():
            if not line.strip():
                continue
            try:
                records.append(_loads(line))
            except Exception:
                continue
        messages: list[Message] = []
        for record in records[-max_turns * 2 :]:
            role = record.get("role")
            if role == "user":
                messages.append({"role": "user", "content": record.get("text", "")})
            elif role == "assistant":
                content = record.get("spoken_text") or record.get("display_text") or ""
                if content:
                    messages.append({"role": "assistant", "content": content})
        return messages

    async def append_audit(self, entry: dict[str, Any]) -> None:
        self.ensure_layout()
        month = time.strftime("%Y-%m", time.localtime())
        path = self._root / "audit" / f"tools-{month}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_dumps(entry) + "\n")

    def write_memory(
        self,
        *,
        kind: str,
        body: str,
        reason: str,
        source_session: str | None,
        tags: Iterable[str] = (),
    ) -> str:
        if not reason.strip():
            raise ValueError("memory requires a reason")
        if kind != "reflection" and not source_session:
            raise ValueError("memory requires a source session")
        self.ensure_layout()
        memory_id = f"MEM-{self._next_memory_number():04d}"
        slug = _slugify(body)
        path = self._root / "memory" / "permanent" / f"{memory_id}-{slug}.md"
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        front = [
            "---",
            f"schema_version: {SCHEMA_VERSION}",
            f"id: {memory_id}",
            f"created: {stamp}",
            f"updated: {stamp}",
            f"kind: {kind}",
            f"tags: [{', '.join(tags)}]",
            f"source_session: {source_session or ''}",
            f"reason: {reason.strip()}",
            "---",
            "",
            body.strip(),
            "",
        ]
        path.write_text("\n".join(front), encoding="utf-8")
        return memory_id

    def load_permanent(self) -> str:
        directory = self._root / "memory" / "permanent"
        if not directory.exists():
            return ""
        chunks = []
        for path in sorted(directory.glob("*.md")):
            chunks.append(path.read_text(encoding="utf-8"))
        return "\n\n".join(chunks).strip()

    def _next_memory_number(self) -> int:
        directory = self._root / "memory" / "permanent"
        if not directory.exists():
            return 1
        numbers = []
        for path in directory.glob("MEM-*.md"):
            try:
                numbers.append(int(path.name.split("-")[1]))
            except (IndexError, ValueError):
                continue
        return max(numbers, default=0) + 1


def _dumps(record: dict[str, Any]) -> str:
    import json

    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def _loads(line: str) -> dict[str, Any]:
    import json

    return json.loads(line)


def _read_tail(path: Path) -> str:
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size > SESSION_TAIL_BYTES:
            handle.seek(size - SESSION_TAIL_BYTES)
            handle.readline()
        data = handle.read()
    return data.decode("utf-8", errors="replace")


def _slugify(text: str) -> str:
    cleaned = [ch if ch.isalnum() or ch == "-" else "-" for ch in text[:40].lower()]
    slug = "".join(cleaned).strip("-")
    return slug or "memory"
