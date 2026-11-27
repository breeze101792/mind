"""Sentence boundaries for the reader (REQ-VOICE-026).

A boundary is a sentence terminator or a line break. A period only ends a
sentence when it is not part of a number ("1.0") or a known abbreviation
("e.g."), and only when the next character is whitespace or the buffer ends.
A period on the last character of a buffer that is not final is provisional:
the caller waits for the next delta rather than cutting a number in half.
"""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path

TERMINATORS = "。！？!?"
LINE_BREAKS = "\n"
PERIOD = "."
TRAILING_SPACE = " \t\r"
OPENERS = "\"'“‘（(【[「『"
WORD_CHARS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789."
)
ABBREVIATIONS_PATH = Path(__file__).resolve().parent.parent / "data" / "abbreviations.toml"


def _load_abbreviations() -> frozenset[str]:
    """The data file is editable; a broken one must not stop the frontend."""
    try:
        with ABBREVIATIONS_PATH.open("rb") as handle:
            data = tomllib.load(handle)
        words = data.get("words", [])
        if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
            raise ValueError("`words` must be a list of strings")
        return frozenset(word.lower() for word in words)
    except (OSError, tomllib.TOMLDecodeError, ValueError) as exc:
        # The file is editable by hand; a broken one costs abbreviations, never
        # the frontend (it would fail at import).
        logging.getLogger(__name__).warning(
            "could not read %s (%s); splitting without an abbreviation list", ABBREVIATIONS_PATH, exc
        )
        return frozenset()


ABBREVIATIONS = _load_abbreviations()


def _token_before(text: str, index: int) -> str:
    """The dotted word ending at `index`, e.g. "e.g" in "e.g. this"."""
    start = index
    while start > 0 and text[start - 1] in WORD_CHARS:
        start -= 1
    return text[start:index].lower().strip(".")


def sentence_end(text: str, *, final: bool = False) -> int | None:
    """Index of the first complete sentence end in `text`, or None."""
    for index, char in enumerate(text):
        if char in TERMINATORS or char in LINE_BREAKS:
            return index
        if char != PERIOD:
            continue
        if index + 1 >= len(text):
            if final:
                return index
            # Only a number or an abbreviation needs the next delta: "1." may
            # still become "1.0", "e.g." may still be mid-sentence. Any other
            # word ends the sentence here, which keeps the first sentence of a
            # streamed answer from waiting for text it does not need.
            token = _token_before(text, index)
            if token.isdigit() or token in ABBREVIATIONS:
                return None
            return index
        following = text[index + 1]
        if following not in TRAILING_SPACE and following not in OPENERS:
            continue
        if _token_before(text, index) in ABBREVIATIONS:
            continue
        return index
    return None
