from __future__ import annotations

import json

from mind.core.memory.store import Memory, new_id


async def test_append_is_append_only_with_sequence(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    for index in range(3):
        seq = await memory.append_turn(session, {"role": "user", "text": f"m{index}"})
        assert seq == index + 1
    lines = memory.session_path(session).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[0])["schema_version"] == 1


async def test_load_recent_maps_roles(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    session = new_id()
    await memory.append_turn(session, {"role": "user", "text": "hello"})
    await memory.append_turn(
        session,
        {"role": "assistant", "display_text": "full", "spoken_text": "said", "reason": "complete"},
    )
    messages = memory.load_recent(session)
    assert messages == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "said"},
    ]


async def test_memory_requires_reason(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    try:
        memory.write_memory(kind="preference", body="x", reason="  ", source_session="s1")
    except ValueError as exc:
        assert "reason" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_memory_ids_increment(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    first = memory.write_memory(kind="preference", body="editor", reason="said so", source_session="s1")
    second = memory.write_memory(kind="fact", body="timezone", reason="observed", source_session="s1")
    assert (first, second) == ("MEM-0001", "MEM-0002")
    assert "reason: said so" in memory.load_permanent()


async def test_audit_file_per_month(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    await memory.append_audit({"call_id": "c1", "decision": "allow"})
    files = list((cfg.data_dir / "audit").glob("*.jsonl"))
    assert len(files) == 1
    assert "c1" in files[0].read_text(encoding="utf-8")


def test_memory_filename_is_ascii(cfg):
    memory = Memory(cfg)
    memory.ensure_layout()
    memory.write_memory(kind="preference", body="使用者的編輯器是 neovim", reason="asked", source_session="s1")
    names = [path.name for path in (cfg.data_dir / "memory" / "permanent").glob("*.md")]
    assert names and all(name.isascii() for name in names)
