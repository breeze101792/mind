"""The Qwen3-TTS adapter against a local fake speech.cpp server.

The model is a multi-GB file that lives outside this repo, so the contract that
matters here is the HTTP one: which members we send, that the reply is raw PCM
streamed in arbitrary byte counts, and that a refused request surfaces as an
error instead of silence.
"""

from __future__ import annotations

import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mind.audio.tts_qwen3 import Qwen3TTS

SAMPLE_COUNT = 2400
PCM = struct.pack("<{}h".format(SAMPLE_COUNT), *([1000, -1000] * (SAMPLE_COUNT // 2)))


class _Handler(BaseHTTPRequestHandler):
    received: dict = {}
    status = 200
    body = PCM
    # Two odd-length writes: a client that assumes one write per sample pair
    # drops half a sample at each boundary.
    splits = (3, 8193)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _Handler.received = json.loads(self.rfile.read(length))
        self.send_response(_Handler.status)
        self.send_header("Content-Type", "audio/pcm")
        self.send_header("Content-Length", str(len(_Handler.body)))
        self.end_headers()
        if _Handler.status != 200:
            self.wfile.write(_Handler.body)
            return
        start = 0
        for size in _Handler.splits:
            self.wfile.write(_Handler.body[start:start + size])
            start += size
        self.wfile.write(_Handler.body[start:])

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def fake_server():
    _Handler.status = 200
    _Handler.body = PCM
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


def test_request_names_the_voice_and_asks_for_pcm(fake_server):
    tts = Qwen3TTS(url=fake_server, voice="ryan", voice_zh="dylan")
    list(tts.stream("hello", language="en"))
    assert _Handler.received["input"] == "hello"
    assert _Handler.received["voice"] == "ryan"
    assert _Handler.received["language"] == "en"
    assert _Handler.received["response_format"] == "pcm"
    # The model has no speed option and speech.cpp refuses a member it does not
    # take, so the request must not carry one.
    assert "speed" not in _Handler.received


def test_language_picks_the_turn_voice(fake_server):
    tts = Qwen3TTS(url=fake_server, voice="ryan", voice_zh="dylan")
    list(tts.stream("你好", language="zh"))
    assert _Handler.received["voice"] == "dylan"
    list(tts.stream("hi", language="en"))
    assert _Handler.received["voice"] == "ryan"
    list(tts.stream("hi", language=None))
    assert _Handler.received["language"] == "auto"


def test_stream_rebuilds_samples_split_across_writes(fake_server):
    tts = Qwen3TTS(url=fake_server)
    samples = [sample for chunk in tts.stream("hello") for sample in chunk]
    assert len(samples) == SAMPLE_COUNT
    assert samples[0] == pytest.approx(1000 / 32768)
    assert samples[1] == pytest.approx(-1000 / 32768)


def test_synthesize_collects_the_stream_at_the_model_rate(fake_server):
    tts = Qwen3TTS(url=fake_server)
    spoken = tts.synthesize("hello")
    assert spoken.sample_rate == 24000
    assert len(spoken.samples) == SAMPLE_COUNT
    assert spoken.duration_s == pytest.approx(SAMPLE_COUNT / 24000)


def test_a_refused_request_raises_instead_of_returning_silence(fake_server):
    _Handler.status = 400
    _Handler.body = b'{"error":{"message":"voice"}}'
    tts = Qwen3TTS(url=fake_server)
    with pytest.raises(RuntimeError) as exc:
        list(tts.stream("hello"))
    assert "400" in str(exc.value)


def test_declares_its_rate_and_measured_padding():
    tts = Qwen3TTS(url="http://127.0.0.1:8080")
    assert tts.stream_rate == 24000
    assert tts.padding_ms == (200, 150)
