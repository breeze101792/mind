from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from mind.core.memory.server import _fit_document
from mind.core.memory.server import build_server as build_memory_server
from mind.core.memory.store import Memory, ReportRecord, _parse_doc_id, new_id

TS = "2026-11-20T09:00:00+08:00"
REPORT_ID = "01REPORT000000000000000000"
TINY_RESULT_BYTES = 1024

V1_SCHEMA = """
CREATE TABLE doc (
  doc_id     TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,
  ref        TEXT NOT NULL,
  session_id TEXT,
  ts         TEXT NOT NULL,
  title      TEXT,
  body       TEXT NOT NULL
);
CREATE VIRTUAL TABLE doc_fts USING fts5(
  doc_id UNINDEXED, title, body, tokenize='unicode61 remove_diacritics 2'
);
"""


def _report(report_id: str, session_id: str, brief: str, summary: str) -> ReportRecord:
    return ReportRecord(
        report_id=report_id,
        session_id=session_id,
        turn_id=f"sub-{report_id}",
        frontend="cli",
        created_at=TS,
        brief=brief,
        summary=summary,
        sources=[{"name": "CWA", "url": "https://www.cwa.gov.tw"}],
        unresolved=["rain probability"],
        fetched=[{"tool": "web.fetch", "target": "https://www.cwa.gov.tw/page", "ok": True}],
        partial=False,
        duration_ms=1200,
        tokens=900,
    )


def _drop_index(data_dir: Path) -> None:
    for path in data_dir.glob("index.db*"):
        path.unlink()


def _tiny(cfg: Any) -> Any:
    return replace(cfg, tools=replace(cfg.tools, result_max_bytes=TINY_RESULT_BYTES))


async def test_v1_index_is_rebuilt_with_labels(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    await memory.append_turn(session, {"role": "user", "ts": TS, "text": "專案進度如何"})
    memory.write_note("plan", "專案計畫", "專案下一步是驗證")
    memory.close()

    _drop_index(cfg.data_dir)
    conn = sqlite3.connect(cfg.data_dir / "index.db")
    try:
        conn.executescript(V1_SCHEMA)
        conn.execute(
            "INSERT INTO doc VALUES (?,?,?,?,?,?,?)",
            ("sess:stale:1", "session", "stale.jsonl", "stale", TS, "user", "專案"),
        )
        conn.execute(
            "INSERT INTO doc_fts(doc_id, title, body) VALUES (?,?,?)",
            ("sess:stale:1", "user", "專案"),
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()

    upgraded = Memory(cfg)
    upgraded.ensure_layout()
    passages = upgraded.search("專案")
    assert passages
    assert "sess:stale:1" not in {passage.doc_id for passage in passages}
    assert {passage.label for passage in passages} == {"user", "note"}


async def test_report_is_found_after_index_rebuild(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    doc_id = memory.write_report(_report(REPORT_ID, new_id(), "中央氣象署 一週天氣預報", "乾冷多雲，氣溫 14 到 20 度"))
    assert doc_id == f"report:{REPORT_ID}"
    assert (cfg.data_dir / "reports" / f"{REPORT_ID}.json").exists()
    assert [passage.kind for passage in memory.search("氣象")] == ["report"]
    memory.close()

    _drop_index(cfg.data_dir)
    rebuilt = Memory(cfg)
    rebuilt.ensure_layout()
    assert [passage.doc_id for passage in rebuilt.search("氣象")] == [f"report:{REPORT_ID}"]
    assert rebuilt.rebuild_index() == 1
    assert rebuilt.search("氣象")[0].label == "report"


async def test_show_returns_original_text_and_report_sources(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    await memory.append_turn(session, {"role": "user", "ts": TS, "text": "我的編輯器是 neovim"})
    passage = memory.search("neovim")[0]
    document = await memory.show(passage.doc_id)
    assert document is not None
    assert document.body == "我的編輯器是 neovim"
    assert document.label == "user"
    assert document.refs == ()

    memory.write_report(_report(REPORT_ID, session, "天氣簡報", "多雲"))
    report = await memory.show(f"report:{REPORT_ID}")
    assert report is not None
    assert report.kind == "report"
    assert report.brief == "天氣簡報"
    assert report.sources == ({"name": "CWA", "url": "https://www.cwa.gov.tw"},)
    assert report.fetched == (
        {"tool": "web.fetch", "target": "https://www.cwa.gov.tw/page", "ok": True},
    )
    assert report.unresolved == ("rain probability",)
    assert report.partial is False


async def test_assistant_record_links_to_its_reports(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    await memory.append_turn(
        session,
        {
            "role": "assistant",
            "ts": TS,
            "display_text": "明天多雲",
            "reason": "complete",
            "report_ids": [REPORT_ID],
        },
    )
    passage = memory.search("多雲", kinds={"session"})[0]
    assert passage.label == "assistant"
    document = await memory.show(passage.doc_id)
    assert document is not None
    assert document.refs == (f"report:{REPORT_ID}",)


async def test_show_rejects_malformed_doc_id(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    for doc_id in ("nonsense", "sess:only", ":empty", "doc:x"):
        with pytest.raises(ValueError, match="ERR-MEM-007"):
            await memory.show(doc_id)


def test_search_for_turn_never_returns_reports(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    memory.write_note("weather", "天氣", "氣象預報要多看兩個來源")
    memory.write_report(_report(REPORT_ID, new_id(), "氣象簡報", "多雲"))

    automatic = memory.search_for_turn("氣象")
    assert automatic
    assert "report" not in {passage.kind for passage in automatic}
    assert "report" in {passage.kind for passage in memory.search("氣象")}


async def test_search_tool_truncates_to_payload_budget(cfg):
    memory = Memory(_tiny(cfg))
    memory.ensure_layout()
    for index in range(20):
        memory.write_note(f"n{index}", f"專案 {index}", "專案進度報告 " + "內容" * 40)
    assert memory.payload_budget_bytes == TINY_RESULT_BYTES * 3 // 4

    async with Client(build_memory_server(memory)) as client:
        result = await client.call_tool("search", {"query": "專案", "limit": 20})
    payload = result.structured_content
    assert payload["truncated"] is True
    assert 0 < len(payload["results"]) < 20
    assert all(item["label"] == "note" for item in payload["results"])
    assert payload["results"][0]["doc_id"].startswith("note:")
    assert len(json.dumps(payload, ensure_ascii=False).encode()) <= memory.payload_budget_bytes


async def test_show_tool_truncates_body_and_reports_bad_ids(cfg):
    memory = Memory(_tiny(cfg))
    memory.ensure_layout()
    session = new_id()
    await memory.append_turn(session, {"role": "user", "ts": TS, "text": "專案" * 600})
    passage = memory.search("專案")[0]

    async with Client(build_memory_server(memory)) as client:
        result = await client.call_tool("show", {"doc_id": passage.doc_id})
        bad = await client.call_tool("show", {"doc_id": "bogus"})
    payload = result.structured_content
    assert payload["truncated"] is True
    assert payload["found"] is True
    assert len(payload["body"]) < 1200
    assert len(json.dumps(payload, ensure_ascii=False).encode()) <= memory.payload_budget_bytes
    assert bad.is_error
    assert "ERR-MEM-007" in str(bad.content)


async def test_show_tool_returns_the_fetched_targets_of_a_report(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    memory.write_report(_report(REPORT_ID, new_id(), "天氣簡報", "多雲"))

    async with Client(build_memory_server(memory)) as client:
        result = await client.call_tool("show", {"doc_id": f"report:{REPORT_ID}"})
    payload = result.structured_content
    assert payload["fetched"] == [
        {"tool": "web.fetch", "target": "https://www.cwa.gov.tw/page", "ok": True}
    ]
    assert payload["truncated"] is False


def test_unknown_report_version_is_skipped(cfg, caplog):
    memory = Memory(cfg)
    memory.ensure_layout()
    memory.close()
    reports = cfg.data_dir / "reports"
    unknown = new_id()
    (reports / f"{unknown}.json").write_text(
        json.dumps({"schema_version": 99, "brief": "氣象"}), encoding="utf-8"
    )
    unreadable = new_id()
    (reports / f"{unreadable}.json").write_text("{not json", encoding="utf-8")

    started = Memory(cfg)
    started.ensure_layout()
    assert started.rebuild_index() == 0
    assert started.load_report(unknown) is None
    assert started.load_report(unreadable) is None
    assert started.search("氣象") == []
    assert "unsupported report schema" in caplog.text
    assert "unreadable report" in caplog.text


def test_corrupt_report_fields_do_not_block_startup(cfg, caplog):
    memory = Memory(cfg)
    memory.ensure_layout()
    good_id = new_id()
    memory.write_report(_report(good_id, new_id(), "氣象簡報", "多雲"))
    memory.close()
    reports = cfg.data_dir / "reports"
    bad_duration = new_id()
    (reports / f"{bad_duration}.json").write_text(
        json.dumps({"schema_version": 1, "report_id": bad_duration, "brief": "氣象", "duration_ms": "abc"}),
        encoding="utf-8",
    )
    bad_sources = new_id()
    (reports / f"{bad_sources}.json").write_text(
        json.dumps({"schema_version": 1, "report_id": bad_sources, "brief": "氣象", "sources": [1]}),
        encoding="utf-8",
    )

    started = Memory(cfg)
    started.ensure_layout()
    assert [passage.doc_id for passage in started.search("氣象")] == [f"report:{good_id}"]
    assert started.load_report(bad_duration) is None
    assert started.load_report(bad_sources) is None
    assert "ERR-MEM-008" in caplog.text


def test_report_id_cannot_escape_reports_dir(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    with pytest.raises(ValueError, match="ERR-MEM-007"):
        memory.write_report(_report("../escape", new_id(), "x", "y"))
    assert not (cfg.data_dir.parent / "escape.json").exists()
    assert memory.load_report("../../escape") is None
    with pytest.raises(ValueError, match="ERR-MEM-007"):
        _parse_doc_id("report:../escape")


async def test_show_tool_rejects_report_id_outside_ulid(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    with pytest.raises(ValueError, match="ERR-MEM-007"):
        await memory.show("report:../escape")

    async with Client(build_memory_server(memory)) as client:
        result = await client.call_tool("show", {"doc_id": "report:../escape"})
    assert result.is_error
    assert "ERR-MEM-007" in str(result.content)


def test_write_report_does_not_repeat_layout_work(cfg, monkeypatch):
    memory = Memory(cfg)
    memory.ensure_layout()
    scans: list[int] = []
    monkeypatch.setattr(memory, "_scan_records", lambda: scans.append(1) or [])
    memory.write_report(_report(new_id(), new_id(), "一", "二"))
    memory.write_report(_report(new_id(), new_id(), "三", "四"))
    assert scans == []


async def test_show_tool_fits_a_report_into_a_tiny_budget(cfg):
    memory = Memory(_tiny(cfg))
    memory.ensure_layout()
    record = _report(REPORT_ID, new_id(), "標題" * 60, "摘要" * 200)
    record.sources = [{"name": "來源" * 20, "url": "https://example.com/" + "x" * 120}]
    record.fetched = [{"tool": "web.fetch", "target": "https://example.com/" + "y" * 120, "ok": True}]
    record.unresolved = ["未解" * 60]
    memory.write_report(record)

    async with Client(build_memory_server(memory)) as client:
        result = await client.call_tool("show", {"doc_id": f"report:{REPORT_ID}"})
    payload = result.structured_content
    assert not result.is_error
    assert payload["found"] is True
    assert payload["truncated"] is True
    assert payload["sources"] == []
    assert not payload.get("fetched")
    assert len(json.dumps(payload, ensure_ascii=False).encode()) <= memory.payload_budget_bytes


def test_fit_document_returns_an_error_dict_when_fields_cannot_shrink():
    payload = {
        "doc_id": "note:layout",
        "kind": "note",
        "label": "note",
        "ref": "layout.md",
        "session_id": None,
        "ts": "",
        "title": "layout",
        "body": "",
        "refs": [],
        "sources": [],
        "unresolved": [],
        "partial": False,
        "brief": "",
        "fetched": [],
        "found": True,
    }
    fitted = _fit_document(payload, 200)
    assert fitted["error"]
    assert fitted["found"] is False
    assert len(json.dumps(fitted, ensure_ascii=False).encode()) <= 200
