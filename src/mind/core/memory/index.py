"""FTS5 index over session transcripts, permanent memory, notes, and reports."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 2
SNIPPET_TOKENS = 24
CJK_RANGES = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x3040, 0x30FF),
)
ASCII_WORD = re.compile(r"[A-Za-z0-9_.\-]+")

SCHEMA = """
CREATE TABLE IF NOT EXISTS doc (
  doc_id     TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,
  label      TEXT NOT NULL,
  ref        TEXT NOT NULL,
  session_id TEXT,
  ts         TEXT NOT NULL,
  title      TEXT,
  body       TEXT NOT NULL,
  refs       TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5(
  doc_id UNINDEXED, title, body, tokenize='unicode61 remove_diacritics 2'
);
"""


@dataclass(frozen=True)
class DocRecord:
    doc_id: str
    kind: str
    label: str
    ref: str
    session_id: str | None
    ts: str
    title: str
    body: str
    refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Document:
    doc_id: str
    kind: str
    label: str
    ref: str
    session_id: str | None
    ts: str
    title: str
    body: str
    refs: tuple[str, ...] = ()
    # Filled from .mind/reports/<id>.json for kind=report; empty otherwise.
    sources: tuple[dict[str, str], ...] = ()
    fetched: tuple[dict[str, Any], ...] = ()
    unresolved: tuple[str, ...] = ()
    partial: bool = False
    brief: str = ""


@dataclass(frozen=True)
class Passage:
    doc_id: str
    kind: str
    label: str
    ref: str
    ts: str
    title: str
    snippet: str
    score: float
    refs: tuple[str, ...] = ()


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in CJK_RANGES)


def tokenize_for_index(text: str) -> str:
    """CJK characters and their bigrams, plus lowercased ASCII words.

    FTS5's own tokenizers split Chinese badly: `unicode61` keeps a whole
    sentence as one token, `trigram` cannot match two-character words. Tokenizing
    here keeps both `專案` and `編輯器` searchable without an external dictionary.
    """
    tokens: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if not run:
            return
        for index, char in enumerate(run):
            tokens.append(char)
            if index + 1 < len(run):
                tokens.append(char + run[index + 1])
        run.clear()

    for char in text:
        if _is_cjk(char):
            run.append(char)
            continue
        flush()
        if char.isalnum() or char in "_.-":
            continue

    if run:
        flush()
    tokens.extend(match.group(0).lower() for match in ASCII_WORD.finditer(text))
    return " ".join(tokens)


class Index:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    def ensure(self) -> bool:
        """Create the schema; True means the caller must rebuild the index.

        An older `user_version` drops the tables and signals a rebuild instead of
        leaving a valid but empty index that would silently return nothing.
        """
        with self._lock:
            conn = self._connection()
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            rebuild_required = version not in (0, SCHEMA_VERSION)
            if rebuild_required:
                conn.executescript("DROP TABLE IF EXISTS doc_fts; DROP TABLE IF EXISTS doc;")
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.commit()
            return rebuild_required

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self._path, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
        return self._conn

    def upsert(self, record: DocRecord) -> None:
        refs = json.dumps(list(record.refs), ensure_ascii=False) if record.refs else None
        with self._lock:
            conn = self._connection()
            conn.execute(
                "INSERT INTO doc(doc_id, kind, label, ref, session_id, ts, title, body, refs) "
                "VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(doc_id) DO UPDATE SET kind=excluded.kind, label=excluded.label, "
                "ref=excluded.ref, session_id=excluded.session_id, ts=excluded.ts, "
                "title=excluded.title, body=excluded.body, refs=excluded.refs",
                (
                    record.doc_id,
                    record.kind,
                    record.label,
                    record.ref,
                    record.session_id,
                    record.ts,
                    record.title,
                    record.body,
                    refs,
                ),
            )
            conn.execute("DELETE FROM doc_fts WHERE doc_id = ?", (record.doc_id,))
            conn.execute(
                "INSERT INTO doc_fts(doc_id, title, body) VALUES (?,?,?)",
                (
                    record.doc_id,
                    tokenize_for_index(record.title),
                    tokenize_for_index(record.body),
                ),
            )
            conn.commit()

    def get(self, doc_id: str) -> Document | None:
        with self._lock:
            row = self._connection().execute(
                "SELECT doc_id, kind, label, ref, session_id, ts, title, body, refs "
                "FROM doc WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
        if row is None:
            return None
        return Document(
            doc_id=row[0],
            kind=row[1],
            label=row[2],
            ref=row[3],
            session_id=row[4],
            ts=row[5],
            title=row[6] or "",
            body=row[7],
            refs=_refs(row[8]),
        )

    def delete(self, doc_id: str) -> None:
        with self._lock:
            conn = self._connection()
            conn.execute("DELETE FROM doc WHERE doc_id = ?", (doc_id,))
            conn.execute("DELETE FROM doc_fts WHERE doc_id = ?", (doc_id,))
            conn.commit()

    def count(self) -> int:
        with self._lock:
            return self._connection().execute("SELECT COUNT(*) FROM doc").fetchone()[0]

    def search(self, query: str, *, top_k: int, kinds: set[str] | None = None) -> list[Passage]:
        tokens = tokenize_for_index(query).split()
        if not tokens:
            return []
        # Bigrams and words carry the meaning; single CJK characters would make
        # any question match everything, so they are only a fallback.
        meaningful = [token for token in tokens if len(token) > 1]
        selected = meaningful or tokens
        expression = " OR ".join(f'"{token}"' for token in selected)
        sql = (
            "SELECT d.doc_id, d.kind, d.label, d.ref, d.ts, d.title, d.body, d.refs, bm25(doc_fts) AS score "
            "FROM doc_fts JOIN doc d ON d.doc_id = doc_fts.doc_id "
            "WHERE doc_fts MATCH ? "
        )
        params: list[object] = [expression]
        if kinds:
            sql += "AND d.kind IN (" + ",".join("?" for _ in kinds) + ") "
            params.extend(sorted(kinds))
        sql += "ORDER BY score LIMIT ?"
        params.append(top_k)
        with self._lock:
            rows = self._connection().execute(sql, params).fetchall()
        passages = [
            Passage(
                doc_id=row[0],
                kind=row[1],
                label=row[2],
                ref=row[3],
                ts=row[4],
                title=row[5] or "",
                snippet=_snippet(row[6], tokens),
                score=float(row[8]),
                refs=_refs(row[7]),
            )
            for row in rows
        ]
        return _demote_echoes(passages, query)

    def rebuild(self, records: Iterable[DocRecord]) -> int:
        with self._lock:
            conn = self._connection()
            conn.execute("DELETE FROM doc")
            conn.execute("DELETE FROM doc_fts")
            conn.commit()
        count = 0
        for record in records:
            self.upsert(record)
            count += 1
        return count

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


def _normalise(text: str) -> str:
    return "".join(char for char in text if char.isalnum()).lower()


def _refs(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    try:
        value = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in value)


def _demote_echoes(passages: list[Passage], query: str) -> list[Passage]:
    """Rank records that merely repeat the query last.

    The current question is indexed before retrieval runs, so an exact echo is
    always present and would otherwise outrank the answer that follows it.
    """
    target = _normalise(query)
    if not target:
        return passages
    echoes = [passage for passage in passages if _normalise(passage.snippet) == target or _normalise(passage.snippet).startswith(target)]
    others = [passage for passage in passages if passage not in echoes]
    return others + echoes


def _snippet(body: str, tokens: list[str], width: int = SNIPPET_TOKENS) -> str:
    text = body.replace("\n", " ").strip()
    lowered = text.lower()
    for token in tokens:
        position = lowered.find(token.lower())
        if position >= 0:
            start = max(0, position - width)
            return text[start : position + width].strip()
    return text[: width * 2]
