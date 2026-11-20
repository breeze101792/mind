from __future__ import annotations

import pytest

from mind.core.memory.index import tokenize_for_index
from mind.core.memory.store import Memory, new_id


def test_tokenizer_emits_cjk_bigrams_and_ascii_words():
    tokens = tokenize_for_index("我把專案放在筆記裡，用 neovim 編輯").split()
    assert "專案" in tokens
    assert "筆記" in tokens
    assert "neovim" in tokens
    assert "專" in tokens


def test_tokenizer_ignores_punctuation():
    assert tokenize_for_index("，。！") == ""


async def test_two_character_and_three_character_terms_both_match(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    memory.write_note("tools", "編輯器與專案", "筆記放在專案目錄，編輯器用 neovim。")
    session = new_id()
    await memory.append_turn(session, {"role": "user", "ts": "2026-11-18T10:00:00+08:00", "text": "我把專案放在筆記裡"})

    assert memory.search("專案")
    assert memory.search("筆記")
    assert memory.search("編輯器")
    assert memory.search("neovim")


async def test_search_returns_ids_and_filters_kinds(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    memory.write_note("n1", "專案筆記", "專案進度")
    session = new_id()
    await memory.append_turn(session, {"role": "user", "ts": "2026-11-18T10:00:00+08:00", "text": "專案怎麼了"})

    everything = memory.search("專案")
    assert {passage.kind for passage in everything} == {"note", "session"}
    assert all(passage.doc_id for passage in everything)

    notes_only = memory.search("專案", kinds={"note"})
    assert [passage.kind for passage in notes_only] == ["note"]


async def test_index_rebuilds_from_files(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    memory.write_note("keep", "重要的筆記", "明天要交專案")
    first = memory.search("筆記")
    assert first

    (cfg.data_dir / "index.db").unlink()
    memory.close()

    # A missing index is detected from the file count, so startup rebuilds it.
    rebuilt = Memory(cfg)
    rebuilt.ensure_layout()
    assert rebuilt.search("筆記")
    assert rebuilt.rebuild_index() >= 1
    assert rebuilt.search("筆記")


async def test_tool_records_arent_indexed(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    await memory.append_turn(session, {"role": "tool", "call_id": "c1", "summary": "專案"})
    assert memory.search("專案") == []


def test_empty_query_returns_nothing(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    assert memory.search("   ") == []


def test_search_respects_top_k(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    for index in range(5):
        memory.write_note(f"n{index}", f"專案 {index}", "專案內容")
    assert len(memory.search("專案", top_k=2)) == 2


async def test_question_echo_is_ranked_last(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    await memory.append_turn(session, {"role": "user", "ts": "2026-11-18T10:00:00+08:00", "text": "我的編輯器是什麼"})
    await memory.append_turn(
        session,
        {"role": "assistant", "ts": "2026-11-18T10:00:01+08:00", "display_text": "你的編輯器是 neovim", "reason": "complete"},
    )
    passages = memory.search("我的編輯器是什麼？")
    assert len(passages) >= 2
    assert passages[0].title.startswith("assistant")
    assert passages[-1].title == "user"
