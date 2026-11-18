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
UNSPEAKABLE = re.compile(r'[^\w\s.,!?;:。，！？；：、]', re.UNICODE)
EMPHASIS = re.compile(r"[*_]{1,3}([^*_]+)[*_]{1,3}")
TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)

CODE_SUBSTITUTE = ""
LINK_SUBSTITUTE = "（連結）"
PATH_SUBSTITUTE = "（某個路徑）"
TABLE_SUBSTITUTE = "（表格省略）"


def sanitize_for_speech(text: str, *, max_chars: int = MAX_SPEECH_CHARS) -> str:
    if not text.strip():
        return ""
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
    return spoken.strip()
