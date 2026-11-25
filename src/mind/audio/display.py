"""Terminal output for the voice frontend.

Two kinds of open line exist: a streamed answer and a streamed partial. The
partial prints only what is new in each recogniser update, so one spoken
sentence stays one paragraph instead of being reprinted whole every time.
Everything the voice frontend prints goes through `terminal`.
"""

from __future__ import annotations

import sys
import threading
from typing import IO

ANSWER = "answer"
PARTIAL = "partial"


class Display:
    """One lock; at most one open line, either an answer or a partial."""

    def __init__(self, stream: IO[str] | None = None, err: IO[str] | None = None) -> None:
        self._out = stream
        self._err = err
        self._lock = threading.Lock()
        self._open: IO[str] | None = None
        self._kind: str | None = None
        self._shown = ""

    @property
    def streaming_partial(self) -> bool:
        with self._lock:
            return self._open is not None and self._kind == PARTIAL

    def line(self, text: str = "", *, err: bool = False) -> None:
        with self._lock:
            target = self._err_stream() if err else self._out_stream()
            self._finish()
            self._write(target, text + "\n")

    def chunk(self, text: str) -> None:
        """Write part of an answer without a newline; the caller ends it."""
        with self._lock:
            out = self._out_stream()
            if self._open is not out or self._kind != ANSWER:
                self._finish()
                self._open = out
                self._kind = ANSWER
            self._write(out, text)

    def stream(self, text: str) -> None:
        """Write the part of `text` that is new since the last call, no newline.

        `text` is the whole accumulated line, so a recogniser that revises an
        earlier word cannot be reproduced by appending. When that happens the
        already printed text stands; the next update continues from it.
        """
        with self._lock:
            out = self._out_stream()
            if self._open is out and self._kind == ANSWER:
                # An answer is streaming; a partial yields instead of joining it.
                return
            if self._open is not out or self._kind != PARTIAL:
                self._finish()
                self._open = out
                self._kind = PARTIAL
                self._shown = ""
            if not text.startswith(self._shown):
                self._shown = text
                return
            delta = text[len(self._shown) :]
            if not delta:
                return
            self._shown = text
            self._write(out, delta)

    def end(self, text: str = "") -> None:
        """Append the last fragment and a newline, closing the open line."""
        with self._lock:
            out = self._out_stream()
            if self._open is not out or self._kind is None:
                self._finish()
            self._write(out, text + "\n")
            self._open = None
            self._kind = None
            self._shown = ""

    def close(self) -> None:
        with self._lock:
            self._finish()

    def _finish(self) -> None:
        if self._open is None:
            return
        stream = self._open
        self._open = None
        self._kind = None
        self._shown = ""
        try:
            self._write(stream, "\n")
        except (OSError, ValueError):
            # The terminal may already be gone; the state above is what matters.
            pass

    def _out_stream(self) -> IO[str]:
        return sys.stdout if self._out is None else self._out

    def _err_stream(self) -> IO[str]:
        return sys.stderr if self._err is None else self._err

    @staticmethod
    def _write(stream: IO[str], text: str) -> None:
        stream.write(text)
        stream.flush()


terminal = Display()
