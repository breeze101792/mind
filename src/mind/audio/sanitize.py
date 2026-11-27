"""Turn a written answer into something worth reading aloud.

REQ-VOICE-006: code blocks, tables, and URLs must be replaced by a spoken
substitute, never read verbatim. This module is the only place that decides
what is speakable; the pipeline speaks exactly `spoken_text` otherwise.
"""

from __future__ import annotations

import re

MAX_SPEECH_CHARS = 400
CODE_BLOCK = re.compile(r"```.*?```", re.DOTALL)
INLINE_CODE = re.compile(r"`[^`]*`")
URL = re.compile(r"https?://\S+")
ABS_PATH = re.compile(r"(?<![\w:/])(?:/|~/?)[\w.\-]+(?:/[\w.\-]+)+/?")
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.MULTILINE)
IDENTIFIER = re.compile(r"\b[0-9A-HJKMNP-TV-Z]{26}\b")
CONTRACTIONS = {
    "i'll": "I will", "i'm": "I am", "i've": "I have", "i'd": "I would",
    "don't": "do not", "doesn't": "does not", "didn't": "did not",
    "can't": "cannot", "won't": "will not", "isn't": "is not",
    "aren't": "are not", "wasn't": "was not", "weren't": "were not",
    "it's": "it is", "that's": "that is", "there's": "there is",
    "you're": "you are", "we're": "we are", "they're": "they are",
    "you've": "you have", "we've": "we have", "they've": "they have",
    "let's": "let us", "what's": "what is", "here's": "here is",
    "he's": "he is", "she's": "she is", "who's": "who is",
}
CONTRACTION_PATTERN = re.compile(r"\b(" + "|".join(re.escape(k) for k in CONTRACTIONS) + r")\b", re.IGNORECASE)
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?%?")
UNSPEAKABLE = re.compile(r'[^\w\s.,!?;:。，！？；：、]', re.UNICODE)
EMPHASIS = re.compile(r"[*_]{1,3}([^*_]+)[*_]{1,3}")
TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)

CODE_SUBSTITUTE = ""
LINK_SUBSTITUTE = "（連結）"
PATH_SUBSTITUTE = "（某個路徑）"
TABLE_SUBSTITUTE = "（表格省略）"


def sanitize_for_speech(text: str, *, max_chars: int = MAX_SPEECH_CHARS) -> str:
    return sanitize_with_truncation(text, max_chars=max_chars)[0]


def sanitize_with_truncation(
    text: str, *, max_chars: int = MAX_SPEECH_CHARS
) -> tuple[str, bool]:
    """The spoken text and whether the length cap dropped its tail.

    REQ-VOICE-019: a truncated tail is a hole, not silence. The caller reports
    it so the model learns it did not say the end of that sentence.
    """
    if not text.strip():
        return "", False
    cleaned = CODE_BLOCK.sub("", text)
    # ULIDs appear when the model cites a record; nobody says those aloud.
    cleaned = IDENTIFIER.sub("", cleaned)
    cleaned = TABLE_ROW.sub(TABLE_SUBSTITUTE, cleaned)
    cleaned = INLINE_CODE.sub("", cleaned)
    cleaned = URL.sub(LINK_SUBSTITUTE, cleaned)
    cleaned = ABS_PATH.sub(PATH_SUBSTITUTE, cleaned)
    cleaned = BULLET.sub("", cleaned)
    cleaned = EMPHASIS.sub(r"\1", cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "")
    cleaned = re.sub(r"[：:，,]\s*[。；]", "。", cleaned)
    # The English frontend is lexicon-only in this build and silently drops any
    # word it does not know, including every number. Spell them out after list
    # markers are gone, so "1." is a bullet and not "one".
    # The English frontend only knows words from its lexicon; a contraction is
    # dropped silently, which is how "I'll" became "ll".
    cleaned = CONTRACTION_PATTERN.sub(lambda match: CONTRACTIONS[match.group(0).lower()], cleaned)
    cleaned = NUMBER.sub(lambda match: numbers_to_words(match.group(0)), cleaned)
    # Anything that is not a letter, digit, CJK character, space, or basic
    # punctuation is not something a person says out loud.
    cleaned = UNSPEAKABLE.sub(" ", cleaned)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    spoken = "；".join(lines)
    spoken = re.sub(r"\s+", " ", spoken).strip()
    if len(spoken) > max_chars:
        cut = spoken[:max_chars]
        boundary = max(cut.rfind("。"), cut.rfind("；"), cut.rfind("！"), cut.rfind("？"))
        spoken = cut[: boundary + 1] if boundary > max_chars // 2 else cut
        return spoken.strip(), True
    return spoken.strip(), False


_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALES = (
    (1_000_000_000_000, "trillion"),
    (1_000_000_000, "billion"),
    (1_000_000, "million"),
    (1_000, "thousand"),
)
# Beyond this a named scale stops being something a person says; read digits.
_LARGEST_NAMED = _SCALES[0][0] * 1000
# int() refuses very long strings, and no scale above this one has a name.
_MAX_GROUPED_DIGITS = len(str(_SCALES[0][0])) + 2


def _below_thousand(value: int) -> list[str]:
    words: list[str] = []
    if value >= 100:
        words += [_ONES[value // 100], "hundred"]
        value %= 100
    if value >= 20:
        words.append(_TENS[value // 10])
        value %= 10
    if value:
        words.append(_ONES[value])
    return words


def _digits(digits: str) -> list[str]:
    return [_ONES[int(digit)] for digit in digits]


def _integer_words(value: int) -> list[str]:
    """Grouped words for any size; ids and huge values are read digit by digit."""
    if value < 1000:
        return _below_thousand(value) or [_ONES[0]]
    if value >= _LARGEST_NAMED:
        return _digits(str(value))
    parts: list[str] = []
    remainder = value
    for scale_value, scale_name in _SCALES:
        if remainder < scale_value:
            continue
        count, remainder = divmod(remainder, scale_value)
        if count >= 1000:
            return _digits(str(value))
        parts += _below_thousand(count) + [scale_name]
    if remainder:
        parts += _below_thousand(remainder)
    return parts or [_ONES[0]]


def _words_for_digits(digits: str) -> list[str]:
    """Group a value that fits a named scale; read longer runs digit by digit."""
    value = digits.lstrip("0") or "0"
    if len(value) > _MAX_GROUPED_DIGITS:
        # int() has a digit limit (~4300) and no named scale covers this.
        return _digits(value)
    return _integer_words(int(value))


def numbers_to_words(token: str) -> str:
    """Render a number the way a person would say it; never raises."""
    percent = token.endswith("%")
    token = token.rstrip("%").replace(",", "")
    if "." in token:
        whole, _, fraction = token.partition(".")
        if len(whole) > 1 and whole.startswith("0"):
            # A leading zero means an id, not a count: 007 is "zero zero seven".
            left = _digits(whole)
        else:
            left = _words_for_digits(whole or "0")
        spoken = " ".join(left) + " point " + " ".join(_digits(fraction))
    elif len(token) > 1 and token.startswith("0"):
        spoken = " ".join(_digits(token))
    else:
        spoken = " ".join(_words_for_digits(token or "0"))
    return spoken + (" percent" if percent else "")
