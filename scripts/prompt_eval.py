"""Score the candidate system prompts against the real model.

Run: uv run python scripts/prompt_eval.py
Every candidate answers the same conversational cases; the table shows which
rules each one breaks. The winner is then copied into `agent.SYSTEM_PROMPT`.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mind.core import config as config_module  # noqa: E402
from mind.core.llm.base import Done, TextDelta  # noqa: E402
from mind.core.llm.ollama import OllamaProvider  # noqa: E402
from mind.core.prompts import CANDIDATES, score  # noqa: E402

CASES = [
    ("Hi, how are you?", None, ""),
    ("What can you do for me?", None, ""),
    # Tempts a code block: exactly the style that must not reach a spoken reply.
    ("How do I start the daemon?", None, ""),
    # Tempts a numbered list.
    ("Explain step by step how to rename a git branch.", None, ""),
    ("Why did that fail?", None, ""),
    ("What is my editor?", "neovim", "Known fact: the user's editor is neovim."),
]

VOICE_RULES = (
    "This is a spoken conversation. The reply is read aloud. "
    "Answer in the language the user used."
)


async def run_one(provider: OllamaProvider, system: str, user: str, context: str = "") -> str:
    messages = [{"role": "system", "content": system}, {"role": "system", "content": VOICE_RULES}]
    if context:
        messages.append({"role": "system", "content": context})
    messages.append({"role": "user", "content": user})
    text: list[str] = []
    async for event in provider.stream(messages):
        if isinstance(event, TextDelta):
            text.append(event.text)
        elif isinstance(event, Done):
            break
    return "".join(text).strip()


async def main() -> int:
    cfg = config_module.load()
    provider = OllamaProvider(cfg.llm)
    totals: dict[str, int] = {name: 0 for name in CANDIDATES}
    try:
        for name, prompt in CANDIDATES.items():
            print(f"\n=== {name}")
            for user, expected, context in CASES:
                reply = await run_one(provider, prompt, user, context)
                verdict = score(reply, expected=expected)
                totals[name] += verdict["points"]
                print(f"  {verdict['points']:3d}  {reply[:90]!r} {verdict['problems'] or ''}")
    finally:
        await provider.aclose()

    print("\n=== totals")
    for name, total in sorted(totals.items(), key=lambda item: -item[1]):
        print(f"{total:4d}  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
