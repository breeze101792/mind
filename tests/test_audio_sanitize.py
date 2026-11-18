from __future__ import annotations

from mind.audio.sanitize import sanitize_for_speech


def test_code_blocks_are_not_read():
    text = "先跑這個：\n```bash\nuv run mind daemon\n```\n再開另一個終端。"
    spoken = sanitize_for_speech(text)
    assert "uv run" not in spoken
    assert "uv run" not in spoken
    assert "另一個終端" in spoken


def test_urls_and_paths_are_replaced():
    text = "詳見 https://example.com/a/b 與 /mnt/projects/llm/mind/mind.toml 兩個地方"
    spoken = sanitize_for_speech(text)
    assert "http" not in spoken
    assert "/mnt" not in spoken
    assert "連結" in spoken
    assert "路徑" in spoken


def test_tables_are_summarised():
    spoken = sanitize_for_speech("| a | b |\n|---|---|\n| 1 | 2 |")
    assert "|" not in spoken


def test_lists_lose_their_markers():
    spoken = sanitize_for_speech("1. 第一項\n2. 第二項")
    assert spoken == "第一項；第二項"


def test_long_answers_are_capped_at_a_boundary():
    text = "。".join(f"第{index}句話" for index in range(200))
    spoken = sanitize_for_speech(text, max_chars=50)
    assert len(spoken) <= 50
    assert spoken.endswith("。")


def test_empty_input_stays_empty():
    assert sanitize_for_speech("   \n ") == ""
