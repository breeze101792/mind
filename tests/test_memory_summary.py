"""Host acceptance tests for ADR-0022 memory interfaces (T-MEM-27..30).

These cover the storage side of compression: summary records stay out of the
recent-turn and FTS paths, retrieval honours its byte budget, the memory write
lock survives a thread and the loop, and spans are read from the head rather
than the 256 KiB tail.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace

import pytest

from mind.core.memory.store import Memory, SESSION_TAIL_BYTES, new_id

TS = "2026-11-28T09:00:00+08:00"
RETRIEVAL_LIMIT = 200
SPAN_BODY_CHARS = 20_000


# ---------------------------------------------------------------- T-MEM-27


async def test_summary_is_invisible_to_recent_turns_and_index(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    await memory.append_turn(session, {"role": "user", "ts": TS, "text": "hello world"})
    await memory.append_turn(
        session,
        {"role": "assistant", "ts": TS, "display_text": "hi there", "reason": "complete"},
    )
    seq = await memory.append_summary(
        session,
        covers=(1, 2),
        text="UNIQUESUMMARYTOKEN",
        model="mock/model",
        fidelity=0.9,
    )
    memory.close()

    reopened = Memory(cfg)
    reopened.ensure_layout()
    summary = reopened.load_summary(session)
    assert summary is not None
    assert summary.seq == seq
    assert summary.covers == (1, 2)
    assert summary.text == "UNIQUESUMMARYTOKEN"
    assert summary.model == "mock/model"
    assert summary.fidelity == 0.9

    turns = reopened.load_recent_turns(session)
    assert [turn.role for turn in turns] == ["user", "assistant"]
    assert all(turn.seq in (1, 2) for turn in turns)
    assert reopened.search("UNIQUESUMMARYTOKEN") == []
    assert reopened.rebuild_index() == 2


# ---------------------------------------------------------------- T-MEM-28


def test_search_respects_the_retrieval_byte_budget(cfg):
    small = replace(cfg, memory=replace(cfg.memory, retrieval_max_bytes=RETRIEVAL_LIMIT))
    memory = Memory(small)
    memory.ensure_layout()
    for index in range(20):
        memory.write_note(f"n{index}", f"專案 {index}", "專案進度 " + "內容" * 40)

    passages = memory.search("專案", top_k=20)
    assert passages, "at least one passage must be returned"
    sizes = [
        len((passage.snippet + passage.doc_id + passage.label + passage.ts).encode("utf-8"))
        for passage in passages
    ]
    assert len(passages) < 20, "the budget must truncate the result set"
    assert sum(sizes) <= max(RETRIEVAL_LIMIT, sizes[0])


# ---------------------------------------------------------------- T-MEM-29


async def test_concurrent_write_memory_from_thread_and_loop_yields_unique_ids(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    ids: list[str] = []
    errors: list[BaseException] = []
    done = asyncio.Event()
    ticks = [0]

    def thread_worker() -> None:
        try:
            for index in range(10):
                ids.append(
                    memory.write_memory(
                        kind="fact",
                        body=f"thread fact {index}",
                        reason="thread",
                        source_session="s29",
                    )
                )
        except BaseException as exc:  # surfaced below
            errors.append(exc)

    async def loop_worker() -> None:
        for index in range(10):
            ids.append(
                await asyncio.to_thread(
                    memory.write_memory,
                    kind="fact",
                    body=f"loop fact {index}",
                    reason="loop",
                    source_session="s29",
                )
            )

    async def heartbeat() -> None:
        while not done.is_set():
            ticks[0] += 1
            await asyncio.sleep(0.001)

    thread = threading.Thread(target=thread_worker)
    pulse = asyncio.create_task(heartbeat())
    thread.start()
    try:
        await loop_worker()
    finally:
        thread.join(timeout=10)
        done.set()
        await pulse

    assert not errors
    assert not thread.is_alive()
    assert len(ids) == 20
    assert len(set(ids)) == 20, "ids must be unique under concurrency"
    assert all(memory_id.startswith("MEM-") for memory_id in ids)
    files = list((cfg.data_dir / "memory" / "permanent").glob("MEM-*.md"))
    assert len(files) == 20
    assert len(memory.search("fact", top_k=50, kinds={"memory"})) == 20
    assert ticks[0] > 0, "the loop kept running while writes happened off it"


# ---------------------------------------------------------------- T-MEM-30


async def test_load_span_reads_past_the_tail_and_honours_max_span_bytes(cfg, caplog):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    count = 60
    body = "a" * SPAN_BODY_CHARS
    for index in range(count):
        if index % 2 == 0:
            record = {"role": "user", "ts": TS, "text": body}
        else:
            record = {
                "role": "assistant",
                "ts": TS,
                "display_text": body,
                "spoken_text": body,
                "reason": "complete",
            }
        await memory.append_turn(session, record)
    path = memory.session_path(session)
    assert path.stat().st_size > SESSION_TAIL_BYTES
    assert path.stat().st_size > 1024 * 1024

    records = memory.load_span(session, 1, count)
    assert len(records) == count, "the whole span is read, not just the tail"
    assert records[0]["seq"] == 1
    assert records[-1]["seq"] == count

    memory.close()
    limited = Memory(replace(cfg, context=replace(cfg.context, max_span_bytes=1024)))
    assert limited.load_span(session, 1, count) == []
    assert "ERR-MEM-009" in caplog.text


# ------------------------------------------------- coverage: store edges


async def test_append_summary_validates_its_arguments(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    with pytest.raises(ValueError):
        await memory.append_summary(
            session, covers=(5, 4), text="x", model="m", fidelity=1.0
        )
    with pytest.raises(ValueError):
        await memory.append_summary(
            session, covers=(1, 2), text="   ", model="m", fidelity=1.0
        )
    with pytest.raises(ValueError):
        await memory.append_summary(
            session, covers=(1, 2), text="x", model="m", fidelity=1.5
        )
    with pytest.raises(ValueError):
        await memory.append_summary(
            session, covers=(1, 2), text="x", model="m", fidelity=-0.1
        )
    assert memory.load_summary(session) is None


async def test_load_summary_drops_malformed_records(cfg, caplog):
    import json

    memory = Memory(cfg)
    memory.ensure_layout()
    sessions = cfg.data_dir / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)

    def write(session: str, records: list[dict]) -> None:
        (sessions / f"{session}.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
        )

    write("no-covers", [{"seq": 1, "role": "summary", "covers": [1]}])
    assert memory.load_summary("no-covers") is None
    write("bad-covers", [{"seq": 1, "role": "summary", "covers": ["a", "b"], "text": "x"}])
    assert memory.load_summary("bad-covers") is None
    assert "ERR-MEM-005" in caplog.text


async def test_load_summary_falls_back_to_the_head_of_a_large_file(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    await memory.append_summary(
        session, covers=(1, 2), text="HEAD-ONLY-SUMMARY", model="m", fidelity=1.0
    )
    body = "padding " * 512  # ~4 KiB per record, past the 256 KiB tail
    for _ in range(80):
        await memory.append_turn(session, {"role": "user", "ts": TS, "text": body})
    path = memory.session_path(session)
    assert path.stat().st_size > SESSION_TAIL_BYTES

    summary = memory.load_summary(session)
    assert summary is not None
    assert summary.text == "HEAD-ONLY-SUMMARY"


def test_find_similar_matches_the_same_kind_and_threshold(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    preference = memory.write_memory(
        kind="preference",
        body="使用者喜歡 neovim 編輯器",
        reason="said so",
        source_session="s1",
    )
    memory.write_memory(
        kind="fact",
        body="使用者喜歡 neovim 編輯器",
        reason="said so",
        source_session="s1",
    )
    assert memory.find_similar("preference", "使用者喜歡 neovim 編輯器") == preference
    assert memory.find_similar("habit", "使用者喜歡 neovim 編輯器") is None
    assert memory.find_similar("preference", "今天天氣很好") is None
    assert memory.find_similar("preference", "   ") is None
    assert memory.find_similar("preference", "neovim vim") is None
    assert memory.find_similar("preference", "neovim vim", threshold=0.4) == preference


def test_find_similar_without_a_memory_directory_is_empty(cfg):
    memory = Memory(cfg)  # no ensure_layout(): the directory does not exist
    assert memory.find_similar("preference", "anything") is None


async def test_load_span_bounds(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    assert memory.load_span(session, 1, 10) == [], "a missing session reads empty"
    for index in range(3):
        await memory.append_turn(session, {"role": "user", "ts": TS, "text": f"u{index}"})
    assert [record["seq"] for record in memory.load_span(session, 2, 2)] == [2]
    assert memory.load_span(session, 3, 1) == [], "an inverted range selects nothing"
