"""Terminal output: incremental partials, streamed answers, and one open line.

Every stream is a fake: these tests assert the bytes written, not a screen.
"""

from __future__ import annotations

import threading

from mind.audio.display import Display


class FakeStream:
    def __init__(self) -> None:
        self.text = ""

    def write(self, text: str) -> None:
        self.text += text

    def flush(self) -> None:
        pass


def _display() -> tuple[Display, FakeStream, FakeStream]:
    out = FakeStream()
    err = FakeStream()
    return Display(out, err), out, err


def test_a_partial_prints_only_what_is_new():
    display, out, _ = _display()
    display.stream("you › 我")
    display.stream("you › 我们")
    display.stream("you › 我们去")
    display.end()
    assert out.text == "you › 我们去\n"


def test_a_partial_that_repeats_prints_nothing():
    display, out, _ = _display()
    display.stream("you › 我")
    display.stream("you › 我")
    assert out.text == "you › 我"


def test_a_revised_partial_is_not_reprinted_and_continues_from_the_new_text():
    display, out, _ = _display()
    display.stream("you › VIST")
    display.stream("you › LIST")
    display.stream("you › LIST THREE")
    display.end()
    assert out.text == "you › VIST THREE\n"


def test_a_partial_yields_while_an_answer_is_streaming():
    display, out, _ = _display()
    display.chunk("mind › hel")
    display.stream("you › 我")
    display.end("lo")
    assert out.text == "mind › hello\n"


def test_an_answer_finishes_a_partial_line_before_it_starts():
    display, out, _ = _display()
    display.stream("you › 我")
    display.chunk("mind › hi")
    display.end()
    assert out.text == "you › 我\nmind › hi\n"


def test_a_line_finishes_an_open_partial():
    display, out, _ = _display()
    display.stream("you › 我")
    display.line("mind › 好")
    assert out.text == "you › 我\nmind › 好\n"


def test_a_warning_on_stderr_finishes_the_partial_on_stdout():
    display, out, err = _display()
    display.stream("you › 我")
    display.line("warning: x", err=True)
    assert out.text == "you › 我\n"
    assert err.text == "warning: x\n"


def test_end_continues_a_streamed_answer_and_closes_the_line():
    display, out, _ = _display()
    display.chunk("mind › ")
    display.chunk("hello")
    display.end(" world")
    assert out.text == "mind › hello world\n"


def test_end_without_an_open_line_writes_a_whole_line():
    display, out, _ = _display()
    display.end("x")
    assert out.text == "x\n"


def test_streaming_partial_reports_the_open_partial_and_clears_it():
    display, _, _ = _display()
    assert not display.streaming_partial
    display.stream("you › 我")
    assert display.streaming_partial
    display.end()
    assert not display.streaming_partial


def test_streaming_partial_is_false_while_an_answer_is_open():
    display, _, _ = _display()
    display.chunk("mind › hi")
    assert not display.streaming_partial


def test_close_ends_an_open_partial():
    display, out, _ = _display()
    display.stream("you › 我")
    display.close()
    assert out.text == "you › 我\n"


def test_lines_from_two_threads_are_never_spliced():
    display, out, _ = _display()
    barrier = threading.Barrier(2)

    def writer(prefix: str) -> None:
        barrier.wait()
        for i in range(200):
            display.line(f"{prefix}{i}")

    threads = [threading.Thread(target=writer, args=(prefix,)) for prefix in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    lines = out.text.splitlines()
    assert len(lines) == 400
    assert all(line[1:].isdigit() and line[0] in ("a", "b") for line in lines)
