from __future__ import annotations

from mind.audio.sanitize import numbers_to_words, sanitize_for_speech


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


def test_markdown_and_symbols_are_removed():
    spoken = sanitize_for_speech("**Done** — the build passed, see `x`.\n- next step | ok")
    assert "**" not in spoken
    assert "—" not in spoken
    assert "`" not in spoken
    assert "|" not in spoken
    assert "Done" in spoken and "the build passed" in spoken


def test_emoji_and_arrows_are_removed():
    spoken = sanitize_for_speech("好的 ✅ 我來處理 → 完成")
    assert "✅" not in spoken
    assert "→" not in spoken
    assert "我來處理" in spoken


def test_identifiers_and_quotes_are_not_spoken():
    spoken = sanitize_for_speech('The file "largest.txt" is 01M7Q75CYMZ80B3P67BTKWZRK4, size 4.')
    assert "01M7Q75CYMZ80B3P67BTKWZRK4" not in spoken
    assert '"' not in spoken
    assert "size four" in spoken


def test_numbers_are_spelled_out():
    spoken = sanitize_for_speech("The budget is 1969 dollars, up 12.5% from 1,200.")
    assert "1969" not in spoken
    assert "one thousand nine hundred sixty nine" in spoken
    assert "twelve point five percent" in spoken
    assert "one thousand two hundred" in spoken


def test_contractions_are_expanded_before_synthesis():
    spoken = sanitize_for_speech("I'll check it, I don't think it's broken.")
    assert "I'll" not in spoken
    assert "I will check it" in spoken
    assert "do not" in spoken
    assert "it is" in spoken


def test_a_decimal_beyond_a_thousand_does_not_raise():
    # The field crash: a paper id was read as a decimal with a four-digit whole.
    assert numbers_to_words("2606.09900") == (
        "two thousand six hundred six point zero nine nine zero zero"
    )


def test_ids_with_a_leading_zero_are_read_digit_by_digit():
    assert numbers_to_words("0007") == "zero zero zero seven"


def test_numbers_past_the_named_scales_are_read_digit_by_digit():
    assert numbers_to_words("1234567890123456").split()[:3] == ["one", "two", "three"]


def test_the_sentence_that_crashed_the_voice_is_speakable():
    spoken = sanitize_for_speech(
        "真正給每條記憶帶 confidence 和出處的是雙時序記憶引擎那篇 arXiv 2606.09900，"
        "還有 Zep/Graphiti。"
    )
    assert "2606.09900" not in spoken
    assert "point" in spoken
