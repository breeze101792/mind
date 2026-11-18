"""The GPT-SoVITS adapter, exercised against a local fake server.

The weights are gigabytes and live outside this repo, so the contract that
matters here is the HTTP one: which fields we send, and how the returned wav is
turned back into samples.
"""

from __future__ import annotations

import io
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mind.audio.tts_gpt_sovits import GptSovitsTTS


def _wav_bytes(samples: int = 2400, rate: int = 32000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x10" * samples)
    return buffer.getvalue()


class _Handler(BaseHTTPRequestHandler):
    received: dict = {}
    payload = _wav_bytes()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _Handler.received = json.loads(self.rfile.read(length))
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(_Handler.payload)))
        self.end_headers()
        self.wfile.write(_Handler.payload)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def fake_server():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


def test_request_carries_the_reference_and_language(fake_server):
    tts = GptSovitsTTS(
        url=fake_server,
        ref_audio="/tmp/ref.wav",
        prompt_text="reference words",
        prompt_lang="en",
        text_lang="en",
        streaming_mode=2,
    )
    tts.synthesize("hello there")
    sent = _Handler.received
    assert sent["text"] == "hello there"
    assert sent["ref_audio_path"] == "/tmp/ref.wav"
    assert sent["prompt_text"] == "reference words"
    assert sent["text_lang"] == "en"
    assert sent["streaming_mode"] == 2
    assert sent["media_type"] == "wav"


def test_returned_wav_becomes_samples(fake_server):
    tts = GptSovitsTTS(url=fake_server, ref_audio="/tmp/ref.wav", prompt_text="x")
    spoken = tts.synthesize("hello")
    assert spoken.sample_rate == 32000
    assert len(spoken.samples) == 2400
    assert spoken.duration_s == pytest.approx(0.075, rel=0.01)


def test_missing_reference_is_rejected_early():
    with pytest.raises(ValueError) as exc:
        GptSovitsTTS(url="http://127.0.0.1:1", ref_audio="", prompt_text="")
    assert "reference audio" in str(exc.value)
