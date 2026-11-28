"""Session transcripts, permanent memory, notes, reports, and tool audit."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from ..config import Config
from ..llm.base import Message
from .index import DocRecord, Document, Index, Passage, tokenize_for_index

SCHEMA_VERSION = 1
ID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
SESSION_TAIL_BYTES = 256 * 1024
LAYOUT_DIRS = ("sessions", "memory/permanent", "notes", "reports", "audit", "jobs", "outbox", "logs")
REPORT_SCHEMA_VERSION = 1
REPORT_DIR = "reports"
REPORT_REF_PREFIX = "reports/"
REPORT_REF_PREFIX_INLINE = "report:"
REPORT_TITLE_CHARS = 60
AUTO_RETRIEVAL_KINDS = frozenset({"session", "memory", "note"})
DOC_ID_KINDS = frozenset({"sess", "mem", "note", "report"})
DOC_ID_HINT = (
    "ERR-MEM-007: doc_id must look like sess:<session_id>:<seq>, "
    "report:<report_id>, mem:<id>, or note:<slug>"
)
REPORT_ID_HINT = "ERR-MEM-007: report_id must be 26 characters in [0-9A-Z]"
NOTE_SLUG_HINT = "ERR-MEM-007: note slug must be 1 to 64 characters in [a-z0-9-]"
REPORT_ID_PATTERN = re.compile(r"[0-9A-Z]{26}")
NOTE_SLUG_PATTERN = re.compile(r"[a-z0-9-]{1,64}")
PAYLOAD_BUDGET_NUMERATOR = 3
PAYLOAD_BUDGET_DENOMINATOR = 4
PLAYBACK_ROLE = "playback"
PLAYBACK_COMPLETE = "complete"
PLAYBACK_REASONS = frozenset({"barge_in", "truncated", PLAYBACK_COMPLETE})
SUMMARY_ROLE = "summary"
SESSION_DIR = "sessions"

log = logging.getLogger(__name__)


@dataclass
class ReportRecord:
    report_id: str
    session_id: str
    turn_id: str
    frontend: str
    created_at: str
    brief: str
    summary: str
    sources: list[dict[str, str]] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    fetched: list[dict[str, Any]] = field(default_factory=list)
    partial: bool = False
    duration_ms: int = 0
    tokens: int = 0
    sources_truncated: bool = False


@dataclass
class TurnView:
    """One stored message, with the playback cut folded in for assistant turns.

    `seq` is the record's own sequence number: compression picks its span by it.
    `display_text` carries a user record's text, so callers do not need a
    second field for it. `heard_chars` is None when the turn has no playback
    record; memory never truncates or annotates, that is the agent's prompt.
    """

    role: str
    seq: int = 0
    turn_id: str | None = None
    narration_text: str = ""
    display_text: str = ""
    spoken_text: str = ""
    interrupted: bool = False
    heard_chars: int | None = None


@dataclass
class SummaryRecord:
    seq: int
    covers: tuple[int, int]
    text: str
    model: str
    fidelity: float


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
        self._index = Index(self._root / "index.db")
        self._layout_ready = False
        self._session_writes = asyncio.Lock()
        self._memory_lock = threading.Lock()
        self.payload_budget_bytes = (
            cfg.tools.result_max_bytes * PAYLOAD_BUDGET_NUMERATOR // PAYLOAD_BUDGET_DENOMINATOR
        )
        self.active_session: str | None = None

    def ensure_layout(self) -> None:
        if self._layout_ready:
            return
        for name in LAYOUT_DIRS:
            (self._root / name).mkdir(parents=True, exist_ok=True)
        schema_changed = self._index.ensure()
        records = self._scan_records()
        if schema_changed or len(records) != self._index.count():
            self._index.rebuild(records)
        self._layout_ready = True

    def close(self) -> None:
        self._index.close()

    def session_path(self, session_id: str) -> Path:
        directory = self._root / SESSION_DIR
        path = directory / f"{session_id}.jsonl"
        # A session id is a file name, never a path: `hello.session_id` is client input.
        if not session_id or path.resolve().parent != directory.resolve():
            raise ValueError(f"ERR-MEM-009: session id escapes {SESSION_DIR}/: {session_id!r}")
        return path

    async def append_turn(self, session_id: str, record: dict[str, Any]) -> int:
        record = {"schema_version": SCHEMA_VERSION, **record}
        path = self.session_path(session_id)
        async with self._session_writes:
            path.parent.mkdir(parents=True, exist_ok=True)
            seq = self._last_seq(path) + 1
            record["seq"] = seq
            line = _dumps(record) + "\n"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        indexed = _indexable(session_id, seq, record)
        if indexed is not None:
            self._index.upsert(indexed)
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

    async def append_playback(
        self, session_id: str, *, turn_id: str, heard_chars: int, reason: str
    ) -> bool:
        """Append one playback record; the first report for a turn wins.

        The session file is the only precondition: a barge-in during the ack
        arrives before the assistant record exists. Only the session tail is
        scanned for a duplicate, because a repeat report follows the first
        within the same turn. The tail read runs off the event loop: it is up to
        `SESSION_TAIL_BYTES` and the report arrives from a socket.
        """
        async with self._session_writes:
            return await asyncio.to_thread(
                self._append_playback,
                session_id,
                turn_id=turn_id,
                heard_chars=heard_chars,
                reason=reason,
            )

    def _append_playback(
        self, session_id: str, *, turn_id: str, heard_chars: int, reason: str
    ) -> bool:
        path = self.session_path(session_id)
        if not path.exists():
            return False
        records = _recent_records(path)
        if any(_is_playback_of(record, turn_id) for record in records):
            return False
        record = {
            "schema_version": SCHEMA_VERSION,
            "seq": _max_seq(records) + 1,
            "ts": _now_iso(),
            "role": PLAYBACK_ROLE,
            "turn_id": turn_id,
            "heard_chars": max(heard_chars, 0),
            "reason": reason,
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_dumps(record) + "\n")
        return True

    def load_recent_turns(self, session_id: str, since_seq: int = 1) -> list[TurnView]:
        """Every user/assistant record after `since_seq`, with its playback cut.

        The session tail is the normal read. When `since_seq` falls before the
        tail, the head is read too: the caller wants everything since the last
        summary, and there is no turn-count cap here (ADR-0022).
        """
        path = self.session_path(session_id)
        if not path.exists():
            return []
        records = _recent_records(path)
        if _needs_head(records, since_seq):
            records = _all_records(path)
        heard = _heard_by_turn(records)
        turns = [
            record
            for record in records
            if record.get("role") in ("user", "assistant") and _seq_of(record) >= since_seq
        ]
        return [_turn_view(record, heard) for record in turns]

    def load_recent(self, session_id: str, since_seq: int = 1) -> list[Message]:
        """Kept for old callers; new code uses `load_recent_turns()`."""
        messages: list[Message] = []
        for view in self.load_recent_turns(session_id, since_seq):
            if view.role == "user":
                messages.append({"role": "user", "content": view.display_text})
                continue
            content = view.spoken_text or view.display_text
            if content:
                messages.append({"role": "assistant", "content": content})
        return messages

    def load_span(self, session_id: str, from_seq: int, to_seq: int) -> list[dict[str, Any]]:
        """Raw records `from_seq`–`to_seq`, scanned from the head for compression.

        Reads past the 256 KiB tail because the span is older than the window.
        A range larger than `context.max_span_bytes` returns empty (ERR-MEM-009).
        """
        path = self.session_path(session_id)
        if not path.exists():
            return []
        limit = self._cfg.context.max_span_bytes
        selected: list[dict[str, Any]] = []
        covered_turns: set[str] = set()
        used = 0
        for line, record in _iter_records(path):
            seq = _seq_of(record)
            if seq < from_seq:
                continue
            if seq > to_seq:
                # The playback record for the last covered answer lands after
                # it: without it the summary would claim words nobody heard.
                if record.get("role") == PLAYBACK_ROLE and record.get("turn_id") in covered_turns:
                    used += len(line.encode("utf-8"))
                    if used > limit:
                        log.warning(
                            "ERR-MEM-009: span %s..%s in %s exceeds %d bytes",
                            from_seq,
                            to_seq,
                            session_id,
                            limit,
                        )
                        return []
                    selected.append(record)
                    continue
                break
            used += len(line.encode("utf-8"))
            if used > limit:
                log.warning(
                    "ERR-MEM-009: span %s..%s in %s exceeds %d bytes",
                    from_seq,
                    to_seq,
                    session_id,
                    limit,
                )
                return []
            selected.append(record)
            if record.get("role") == "assistant" and isinstance(record.get("turn_id"), str):
                covered_turns.add(record["turn_id"])
        return selected

    async def append_summary(
        self,
        session_id: str,
        *,
        covers: tuple[int, int],
        text: str,
        model: str,
        fidelity: float,
    ) -> int:
        """Append one `role="summary"` record; the raw turns stay untouched."""
        if covers[0] > covers[1]:
            raise ValueError("summary covers must be ordered")
        if not text.strip():
            raise ValueError("summary text must not be empty")
        if not 0.0 <= fidelity <= 1.0:
            raise ValueError("summary fidelity must be between 0 and 1")
        path = self.session_path(session_id)
        async with self._session_writes:
            path.parent.mkdir(parents=True, exist_ok=True)
            seq = self._last_seq(path) + 1
            record = {
                "schema_version": SCHEMA_VERSION,
                "seq": seq,
                "ts": _now_iso(),
                "role": SUMMARY_ROLE,
                "covers": list(covers),
                "text": text,
                "model": model,
                "fidelity": fidelity,
            }
            with path.open("a", encoding="utf-8") as handle:
                handle.write(_dumps(record) + "\n")
        return seq

    def load_summary(self, session_id: str) -> SummaryRecord | None:
        """The last summary record; tail first, head fallback for a large file."""
        path = self.session_path(session_id)
        if not path.exists():
            return None
        record = _last_role(_recent_records(path), SUMMARY_ROLE)
        if record is None and path.stat().st_size > SESSION_TAIL_BYTES:
            record = _last_role(_all_records(path), SUMMARY_ROLE)
        return _summary_record(record) if record is not None else None

    def find_similar(self, kind: str, body: str, *, threshold: float = 0.8) -> str | None:
        """The id of an existing memory of the same kind that says the same thing."""
        target = _token_set(body)
        if not target:
            return None
        directory = self._root / "memory" / "permanent"
        if not directory.exists():
            return None
        for path in sorted(directory.glob("*.md")):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as exc:
                log.warning("ERR-MEM-006: unreadable memory %s: %s", path.name, exc)
                continue
            if _front_matter_kind(text) != kind:
                continue
            if _overlap(target, _token_set(_memory_body(text))) >= threshold:
                return "-".join(path.name.split("-")[:2])
        return None

    async def append_audit(self, entry: dict[str, Any]) -> None:
        self.ensure_layout()
        month = time.strftime("%Y-%m", time.localtime())
        path = self._root / "audit" / f"tools-{month}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_dumps(entry) + "\n")

    def append_memory_audit(self, entry: dict[str, Any]) -> None:
        self.ensure_layout()
        month = time.strftime("%Y-%m", time.localtime())
        path = self._root / "audit" / f"memory-{month}.jsonl"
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
        with self._memory_lock:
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
            _atomic_write(path, "\n".join(front))
            self._index.upsert(
                DocRecord(
                    doc_id=f"mem:{memory_id}",
                    kind="memory",
                    label="memory",
                    ref=str(path.name),
                    session_id=source_session,
                    ts=stamp,
                    title=f"{kind} {' '.join(tags)}".strip(),
                    body=body.strip(),
                )
            )
        return memory_id

    def load_permanent(self) -> str:
        directory = self._root / "memory" / "permanent"
        if not directory.exists():
            return ""
        chunks = []
        for path in sorted(directory.glob("*.md")):
            chunks.append(path.read_text(encoding="utf-8"))
        return "\n\n".join(chunks).strip()

    def search(self, query: str, *, top_k: int | None = None, kinds: set[str] | None = None) -> list[Passage]:
        passages = self._index.search(
            query, top_k=top_k or self._cfg.memory.retrieval_top_k, kinds=kinds
        )
        return _within_budget(passages, self._cfg.memory.retrieval_max_bytes)

    def search_for_turn(self, query: str) -> list[Passage]:
        """The only automatic-retrieval entry point; it never returns reports."""
        return self.search(query, kinds=set(AUTO_RETRIEVAL_KINDS))

    async def show(self, doc_id: str) -> Document | None:
        kind, key = _parse_doc_id(doc_id)
        document = self._index.get(doc_id)
        if document is None:
            return None
        if kind != "report":
            return document
        record = await asyncio.to_thread(self.load_report, key)
        if record is None:
            return document
        return replace(
            document,
            sources=tuple(record.sources),
            fetched=tuple(record.fetched),
            unresolved=tuple(record.unresolved),
            partial=record.partial,
            brief=record.brief,
        )

    def write_report(self, record: ReportRecord) -> str:
        if not REPORT_ID_PATTERN.fullmatch(record.report_id):
            raise ValueError(REPORT_ID_HINT)
        doc_id = f"{REPORT_REF_PREFIX_INLINE}{record.report_id}"
        try:
            self.ensure_layout()
            path = self._root / REPORT_DIR / f"{record.report_id}.json"
            payload = {"schema_version": REPORT_SCHEMA_VERSION, **asdict(record)}
            _atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2))
            self._index.upsert(_report_doc(record))
        except Exception as exc:  # the caller still owes the user the summary
            log.warning("ERR-SUB-005: report %s not written: %s", record.report_id, exc)
            return ""
        return doc_id

    def load_report(self, report_id: str) -> ReportRecord | None:
        if not REPORT_ID_PATTERN.fullmatch(report_id):
            log.warning("ERR-MEM-007: rejected report id %r", report_id)
            return None
        path = self._root / REPORT_DIR / f"{report_id}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("ERR-MEM-008: unreadable report %s: %s", path.name, exc)
            return None
        if not isinstance(data, dict) or data.get("schema_version") != REPORT_SCHEMA_VERSION:
            log.warning("ERR-MEM-008: unsupported report schema in %s", path.name)
            return None
        try:
            return _report_from_dict(report_id, data)
        except (AttributeError, OverflowError, TypeError, ValueError) as exc:
            log.warning("ERR-MEM-008: malformed report %s: %s", path.name, exc)
            return None

    def write_note(self, slug: str, title: str, body: str) -> None:
        _require_note_slug(slug)
        self.ensure_layout()
        directory = self._root / "notes"
        path = directory / f"{slug}.md"
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        path.write_text(
            "\n".join(
                ["---", f"schema_version: {SCHEMA_VERSION}", f"title: {title}", f"updated: {stamp}", "---", "", body, ""]
            ),
            encoding="utf-8",
        )
        self._index.upsert(
            DocRecord(
                doc_id=f"note:{slug}",
                kind="note",
                label="note",
                ref=str(path.name),
                session_id=None,
                ts=stamp,
                title=title,
                body=body,
            )
        )

    def delete_note(self, slug: str) -> None:
        _require_note_slug(slug)
        path = self._root / "notes" / f"{slug}.md"
        if not path.exists():
            return
        trash = self._root / "notes" / ".trash"
        trash.mkdir(parents=True, exist_ok=True)
        path.replace(trash / path.name)
        self._index.delete(f"note:{slug}")

    def rebuild_index(self) -> int:
        return self._index.rebuild(self._scan_records())

    def _scan_records(self) -> list[DocRecord]:
        records: list[DocRecord] = []
        sessions = self._root / "sessions"
        if sessions.exists():
            for path in sorted(sessions.glob("*.jsonl")):
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not line.strip():
                        continue
                    try:
                        record = _loads(line)
                    except ValueError as exc:
                        log.warning("ERR-MEM-005: dropped unreadable line in %s: %s", path.name, exc)
                        continue
                    if not isinstance(record, dict):
                        log.warning("ERR-MEM-005: dropped non-object line in %s", path.name)
                        continue
                    try:
                        indexed = _indexable(path.stem, int(record.get("seq", 0)), record)
                    except (TypeError, ValueError):
                        log.warning("ERR-MEM-005: dropped malformed line in %s", path.name)
                        continue
                    if indexed is not None:
                        records.append(indexed)
        for path in sorted((self._root / "memory" / "permanent").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            memory_id = path.name.split("-", 1)[0]
            body = text.split("---", 2)[-1].strip()
            records.append(
                DocRecord(
                    doc_id=f"mem:{memory_id}",
                    kind="memory",
                    label="memory",
                    ref=path.name,
                    session_id=None,
                    ts="",
                    title=path.stem,
                    body=body,
                )
            )
        for path in sorted((self._root / "notes").glob("*.md")):
            slug = path.stem
            records.append(
                DocRecord(
                    doc_id=f"note:{slug}",
                    kind="note",
                    label="note",
                    ref=path.name,
                    session_id=None,
                    ts="",
                    title=slug,
                    body=path.read_text(encoding="utf-8"),
                )
            )
        reports = self._root / REPORT_DIR
        if reports.exists():
            for path in sorted(reports.glob("*.json")):
                record = self.load_report(path.stem)
                if record is not None:
                    records.append(_report_doc(record))
        return records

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
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def _loads(line: str) -> dict[str, Any]:
    return json.loads(line)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def _recent_records(path: Path) -> list[dict[str, Any]]:
    """Readable records from the session tail; a torn last line is dropped (ERR-MEM-005)."""
    records: list[dict[str, Any]] = []
    for line in _read_tail(path).splitlines():
        if not line.strip():
            continue
        try:
            record = _loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _iter_records(path: Path) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every readable record from the file head, with its original line."""
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                record = _loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                yield line, record


def _all_records(path: Path) -> list[dict[str, Any]]:
    return [record for _, record in _iter_records(path)]


def _seq_of(record: dict[str, Any]) -> int:
    try:
        return int(record.get("seq", 0))
    except (TypeError, ValueError):
        return 0


def _needs_head(records: list[dict[str, Any]], since_seq: int) -> bool:
    if not records:
        return False
    return min(_seq_of(record) for record in records) > since_seq


def _last_role(records: list[dict[str, Any]], role: str) -> dict[str, Any] | None:
    for record in reversed(records):
        if record.get("role") == role:
            return record
    return None


def _summary_record(record: dict[str, Any]) -> SummaryRecord | None:
    covers = record.get("covers")
    if not isinstance(covers, list) or len(covers) != 2:
        log.warning("ERR-MEM-005: dropped summary record without a covers pair")
        return None
    try:
        start, end = int(covers[0]), int(covers[1])
        fidelity = float(record.get("fidelity") or 0.0)
    except (TypeError, ValueError):
        log.warning("ERR-MEM-005: dropped malformed summary record")
        return None
    return SummaryRecord(
        seq=_seq_of(record),
        covers=(start, end),
        text=str(record.get("text") or ""),
        model=str(record.get("model") or ""),
        fidelity=fidelity,
    )


def _memory_body(text: str) -> str:
    return text.split("---", 2)[-1].strip()


def _front_matter_kind(text: str) -> str:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("kind:"):
            return line.split(":", 1)[1].strip()
    return ""


def _token_set(text: str) -> set[str]:
    return set(tokenize_for_index(text).split())


def _overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


def _within_budget(passages: list[Passage], limit: int) -> list[Passage]:
    """Keep passages until their text would exceed the retrieval budget."""
    selected: list[Passage] = []
    used = 0
    for passage in passages:
        size = len(
            (passage.snippet + passage.doc_id + passage.label + passage.ts).encode("utf-8")
        )
        if selected and used + size > limit:
            break
        selected.append(passage)
        used += size
    return selected


def _max_seq(records: list[dict[str, Any]]) -> int:
    seqs: list[int] = []
    for record in records:
        try:
            seqs.append(int(record.get("seq", 0)))
        except (TypeError, ValueError):
            continue
    return max(seqs, default=0)


def _is_playback_of(record: dict[str, Any], turn_id: str) -> bool:
    return record.get("role") == PLAYBACK_ROLE and record.get("turn_id") == turn_id


def _heard_by_turn(records: list[dict[str, Any]]) -> dict[str, int]:
    """First playback record per turn; later reports must not move the cut back."""
    heard: dict[str, int] = {}
    for record in records:
        if record.get("role") != PLAYBACK_ROLE:
            continue
        turn_id = record.get("turn_id")
        if not isinstance(turn_id, str) or not turn_id or turn_id in heard:
            continue
        try:
            heard[turn_id] = int(record.get("heard_chars") or 0)
        except (TypeError, ValueError):
            continue
    return heard


def _turn_view(record: dict[str, Any], heard: dict[str, int]) -> TurnView:
    role = str(record.get("role"))
    seq = _seq_of(record)
    if role == "user":
        return TurnView(role="user", seq=seq, display_text=str(record.get("text", "")))
    turn_id = record.get("turn_id")
    turn_id = turn_id if isinstance(turn_id, str) else None
    return TurnView(
        role="assistant",
        seq=seq,
        turn_id=turn_id,
        narration_text=str(record.get("narration_text") or ""),
        display_text=str(record.get("display_text") or ""),
        spoken_text=str(record.get("spoken_text") or ""),
        interrupted=bool(record.get("interrupted", False)),
        heard_chars=heard.get(turn_id) if turn_id is not None else None,
    )


def _read_tail(path: Path) -> str:
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size > SESSION_TAIL_BYTES:
            handle.seek(size - SESSION_TAIL_BYTES)
            handle.readline()
        data = handle.read()
    return data.decode("utf-8", errors="replace")


def _indexable(session_id: str, seq: int, record: dict[str, Any]) -> DocRecord | None:
    role = record.get("role")
    stamp = str(record.get("ts", ""))
    if role == "user":
        body = str(record.get("text", ""))
        title = "user"
        refs: tuple[str, ...] = ()
    elif role == "assistant":
        body = str(record.get("display_text", ""))
        title = f"assistant {record.get('reason', '')}".strip()
        refs = tuple(f"{REPORT_REF_PREFIX_INLINE}{item}" for item in record.get("report_ids") or () if item)
    else:
        return None
    if not body.strip():
        return None
    return DocRecord(
        doc_id=f"sess:{session_id}:{seq}",
        kind="session",
        label=role,
        ref=f"{session_id}.jsonl",
        session_id=session_id,
        ts=stamp,
        title=title,
        body=body,
        refs=refs,
    )


def _report_doc(record: ReportRecord) -> DocRecord:
    return DocRecord(
        doc_id=f"{REPORT_REF_PREFIX_INLINE}{record.report_id}",
        kind="report",
        label="report",
        ref=f"{REPORT_REF_PREFIX}{record.report_id}.json",
        session_id=record.session_id,
        ts=record.created_at,
        title=record.brief[:REPORT_TITLE_CHARS],
        body=_report_body(record),
    )


def _report_body(record: ReportRecord) -> str:
    """Indexed text for a report: no fetched URLs, so addresses cannot match."""
    parts = [record.brief, record.summary]
    parts.extend(source.get("name", "") for source in record.sources)
    parts.extend(record.unresolved)
    return "\n".join(part.strip() for part in parts if part and part.strip())


def _report_from_dict(report_id: str, data: dict[str, Any]) -> ReportRecord:
    return ReportRecord(
        report_id=str(data.get("report_id") or report_id),
        session_id=str(data.get("session_id", "")),
        turn_id=str(data.get("turn_id", "")),
        frontend=str(data.get("frontend", "")),
        created_at=str(data.get("created_at", "")),
        brief=str(data.get("brief", "")),
        summary=str(data.get("summary", "")),
        sources=[
            {"name": str(item.get("name", "")), "url": str(item.get("url", ""))}
            for item in _items(data.get("sources"))
        ],
        unresolved=[item for item in _items(data.get("unresolved")) if isinstance(item, str)],
        fetched=[item for item in _items(data.get("fetched")) if isinstance(item, dict)],
        partial=bool(data.get("partial", False)),
        duration_ms=int(data.get("duration_ms") or 0),
        tokens=int(data.get("tokens") or 0),
        sources_truncated=bool(data.get("sources_truncated", False)),
    )


def _items(raw: Any) -> list[Any]:
    return raw if isinstance(raw, list) else []


def _parse_doc_id(doc_id: str) -> tuple[str, str]:
    kind, _, key = doc_id.partition(":")
    if kind not in DOC_ID_KINDS or not key:
        raise ValueError(DOC_ID_HINT)
    if kind == "sess":
        session_id, _, seq = key.rpartition(":")
        if not session_id or not seq.isdigit():
            raise ValueError(DOC_ID_HINT)
    if kind == "report" and not REPORT_ID_PATTERN.fullmatch(key):
        raise ValueError(DOC_ID_HINT)
    return kind, key


def _require_note_slug(slug: str) -> None:
    if not NOTE_SLUG_PATTERN.fullmatch(slug):
        raise ValueError(NOTE_SLUG_HINT)


def _atomic_write(path: Path, text: str) -> None:
    """Write through a sibling temp file so a crash cannot leave half a record."""
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def _slugify(text: str) -> str:
    """ASCII-only slug; CJK filenames break tools that assume a byte-per-char."""
    cleaned = [ch if ch.isascii() and (ch.isalnum() or ch == "-") else "-" for ch in text[:40].lower()]
    slug = "".join(cleaned).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "memory"
