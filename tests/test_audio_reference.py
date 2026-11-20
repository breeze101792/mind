"""The AEC reference timeline: playback samples as the microphone will hear them.

Three things were wrong before: the reference was fed at the playback rate and
read at the capture rate (1.5x), it grew without bound, and each capture frame
consumed 1.25x its own length. Each of those makes the declared `aec_delay_ms`
meaningless, so each gets a test that fails on the drift instead of on the dB.
"""

from __future__ import annotations

import threading

from mind.audio.aec import (
    AEC_FRAME_SAMPLES,
    DEFAULT_MAX_REFERENCE_S,
    EchoCanceller,
    ReferenceBuffer,
    apply_to_chunk,
)

CAPTURE_RATE = 16000
PLAYBACK_RATE = 24000
CHUNK_SAMPLES = 512
CHUNKS = 200


class CountingReference(ReferenceBuffer):
    """The real buffer, recording the size of every read."""

    def __init__(self, rate: int, **kwargs) -> None:
        super().__init__(rate, **kwargs)
        self.reads: list[int] = []

    def read(self, count: int) -> list[float]:
        self.reads.append(count)
        return super().read(count)


# T-AUD-17
def test_a_second_of_playback_reads_as_a_second_of_capture():
    one_call = ReferenceBuffer(CAPTURE_RATE)
    one_call.push([0.5] * PLAYBACK_RATE, PLAYBACK_RATE)
    assert len(one_call) == CAPTURE_RATE, "24 kHz must become 16 kHz, not stay 24 kHz"

    read = one_call.read(AEC_FRAME_SAMPLES * 100)
    assert len(read) == AEC_FRAME_SAMPLES * 100, "100 frames must come out whole, not padded with zeros"
    assert set(read) == {0.5}, "a zero here would be padding: the timeline ran short"

    even = ReferenceBuffer(CAPTURE_RATE)
    for offset in range(0, PLAYBACK_RATE, 1000):
        even.push([0.5] * 1000, PLAYBACK_RATE)
    assert len(even) == CAPTURE_RATE

    uneven = ReferenceBuffer(CAPTURE_RATE)
    offset = 0
    step = 997  # deliberately not a divisor: seams must not shift the timeline
    while offset < PLAYBACK_RATE:
        size = min(step, PLAYBACK_RATE - offset)
        uneven.push([0.5] * size, PLAYBACK_RATE)
        offset += size
    assert len(uneven) == CAPTURE_RATE

    assert even.read(16000) == read
    assert uneven.read(16000) == read, "the resampler must carry its phase across pushes"


# T-AUD-18
def test_the_reference_buffer_is_capped_at_three_seconds_and_cleared():
    buffer = ReferenceBuffer(CAPTURE_RATE)
    ten_seconds = [index / (CAPTURE_RATE * 10) for index in range(CAPTURE_RATE * 10)]

    buffer.push(ten_seconds, CAPTURE_RATE)

    capacity = int(CAPTURE_RATE * DEFAULT_MAX_REFERENCE_S)
    assert DEFAULT_MAX_REFERENCE_S == 3.0
    assert len(buffer) == capacity

    head = buffer.read(1)
    assert head == [ten_seconds[0]], "the head is what the microphone hears now; drop the tail instead"
    rest = buffer.read(capacity - 1)
    assert len(rest) == capacity - 1
    assert rest[-1] == ten_seconds[capacity - 1], "the newest samples are the ones dropped"

    buffer.clear()
    assert len(buffer) == 0
    assert buffer.read(AEC_FRAME_SAMPLES) == [0.0] * AEC_FRAME_SAMPLES


# T-AUD-20
def test_each_processed_frame_reads_exactly_one_reference_frame():
    reference = CountingReference(CAPTURE_RATE)
    reference.push([0.2] * (CAPTURE_RATE * 4), CAPTURE_RATE)
    far_active = threading.Event()
    far_active.set()
    aec = EchoCanceller()

    inputs = [[0.3] * CHUNK_SAMPLES for _ in range(5)]
    outputs = [apply_to_chunk(aec, chunk, reference, far_active) for chunk in inputs]

    assert [len(output) for output in outputs] == [CHUNK_SAMPLES] * len(inputs), "the chunk length is preserved"
    assert set(reference.reads) == {AEC_FRAME_SAMPLES}, "one 10 ms read per processed frame, never a 640-sample gulp"
    total = CHUNK_SAMPLES * len(inputs)
    assert sum(reference.reads) == total, "N captured samples must consume exactly N reference samples"
    assert len(reference.reads) == total // AEC_FRAME_SAMPLES

    # A 512-sample chunk is three whole frames plus a carry; the leftover frame
    # is completed by the next chunk, not dropped.
    single = CountingReference(CAPTURE_RATE)
    single.push([0.2] * CAPTURE_RATE, CAPTURE_RATE)
    fresh = EchoCanceller()
    first = apply_to_chunk(fresh, [0.3] * CHUNK_SAMPLES, single, far_active)
    assert len(first) == CHUNK_SAMPLES
    assert sum(single.reads) == CHUNK_SAMPLES - (CHUNK_SAMPLES % AEC_FRAME_SAMPLES)
    second = apply_to_chunk(fresh, [0.3] * CHUNK_SAMPLES, single, far_active)
    assert len(second) == CHUNK_SAMPLES
    assert sum(single.reads) == 2 * (CHUNK_SAMPLES - (CHUNK_SAMPLES % AEC_FRAME_SAMPLES))


# T-AUD-20
def test_flush_returns_the_cleaned_samples_the_canceller_held_back():
    """`process_chunk` returns what it was given, so up to a frame is still held."""
    aec = EchoCanceller()
    far_active = threading.Event()
    far_active.set()
    reference = ReferenceBuffer(CAPTURE_RATE)
    reference.push([0.0] * CAPTURE_RATE, CAPTURE_RATE)  # nothing is playing

    chunks = [[0.3] * CHUNK_SAMPLES for _ in range(4)]
    outputs = [apply_to_chunk(aec, chunk, reference, far_active) for chunk in chunks]
    assert [len(output) for output in outputs] == [CHUNK_SAMPLES] * len(chunks)

    total = sum(len(output) for output in outputs)
    whole_frames = total // AEC_FRAME_SAMPLES
    expected_held = (AEC_FRAME_SAMPLES - 1) + whole_frames * AEC_FRAME_SAMPLES - total

    held = aec.flush()
    assert len(held) == expected_held
    assert 0 < len(held) < AEC_FRAME_SAMPLES
    assert any(value != 0.0 for value in held), "the tail is cleaned audio, not the silent prime"
    assert all(abs(value - outputs[-1][-1]) < 1e-3 for value in held), "the tail continues the stream"

    # The carry is re-primed with silence, so a second flush adds nothing.
    primed = aec.flush()
    assert len(primed) == AEC_FRAME_SAMPLES - 1
    assert set(primed) == {0.0}


# T-AUD-20
def test_the_next_answer_starts_with_a_silent_prime_after_the_aec_went_idle():
    aec = EchoCanceller()
    far_active = threading.Event()
    far_active.set()
    reference = ReferenceBuffer(CAPTURE_RATE)
    reference.push([0.0] * CAPTURE_RATE, CAPTURE_RATE)

    first = apply_to_chunk(aec, [0.3] * CHUNK_SAMPLES, reference, far_active)
    assert any(abs(value) > 1e-3 for value in first), "the first answer is really cancelled"

    # Playback stops: the next capture chunk is the idle one that resets the carry.
    far_active.clear()
    idle_chunk = [0.25] * CHUNK_SAMPLES
    assert apply_to_chunk(aec, idle_chunk, reference, far_active) == idle_chunk

    far_active.set()
    next_answer = apply_to_chunk(aec, [0.3] * CHUNK_SAMPLES, reference, far_active)
    assert len(next_answer) == CHUNK_SAMPLES
    assert all(value == 0.0 for value in next_answer[: AEC_FRAME_SAMPLES - 1]), (
        "no stale echo from the previous answer may be prepended to the next one"
    )
    assert any(abs(value) > 1e-3 for value in next_answer[AEC_FRAME_SAMPLES - 1 :]), "the new answer is still cancelled"


class _HookedCanceller(EchoCanceller):
    """A canceller that receives an idle request from another thread mid-frame."""

    def __init__(self) -> None:
        super().__init__()
        self.frames = 0
        self.hook_at: int | None = None

    def process(self, capture: list[float], reference: list[float]) -> list[float]:
        self.frames += 1
        if self.hook_at is not None and self.frames == self.hook_at:
            self.hook_at = None
            _from_another_thread(self.mark_idle)
        return super().process(capture, reference)


def _from_another_thread(function) -> None:
    """Run `function` on its own thread and wait for it, like the playback side."""
    thread = threading.Thread(target=function)
    thread.start()
    thread.join()


def _silent_reference() -> ReferenceBuffer:
    reference = ReferenceBuffer(CAPTURE_RATE)
    reference.push([0.0] * CAPTURE_RATE, CAPTURE_RATE)
    return reference


# T-AUD-28
def test_an_idle_request_from_another_thread_lands_at_the_next_call_boundary():
    plain = EchoCanceller()
    hooked = _HookedCanceller()
    far_active = threading.Event()
    far_active.set()
    plain_reference = _silent_reference()
    hooked_reference = _silent_reference()
    chunks = [[0.3] * CHUNK_SAMPLES for _ in range(4)]

    expected = [apply_to_chunk(plain, chunk, plain_reference, far_active) for chunk in chunks]
    # Three frames per 512-sample chunk; frame 7 is the first frame of chunk 3.
    hooked.hook_at = 7
    actual = [apply_to_chunk(hooked, chunk, hooked_reference, far_active) for chunk in chunks]

    assert [len(output) for output in actual] == [CHUNK_SAMPLES] * len(chunks)
    assert actual[0] == expected[0]
    assert actual[1] == expected[1]
    assert actual[2] == expected[2], "a reset requested mid-frame must not splice silence into it"
    assert all(value != 0.0 for value in actual[2][: AEC_FRAME_SAMPLES - 1]), "no zeroed frame"

    # It takes effect at the next boundary: chunk 4 starts on the silent prime.
    assert actual[3] != expected[3]
    assert all(value == 0.0 for value in actual[3][: AEC_FRAME_SAMPLES - 1])
    assert all(value != 0.0 for value in actual[3][AEC_FRAME_SAMPLES - 1 :]), "the new answer is still cancelled"


# T-AUD-28
def test_a_reset_storm_across_two_hundred_chunks_keeps_every_chunk_whole():
    """Every even chunk gets an idle request from another thread mid-frame.

    The prime must therefore move in lock step with the requests: the chunk a
    request lands in is untouched, and the next one starts on the silent prime.
    """

    hooked = _HookedCanceller()
    far_active = threading.Event()
    far_active.set()
    reference = _silent_reference()
    chunk = [0.3] * CHUNK_SAMPLES

    # One chunk to let the adaptive filter settle: its first frames are silent.
    apply_to_chunk(hooked, chunk, reference, far_active)

    for index in range(CHUNKS):
        if index % 2 == 0:
            hooked.hook_at = hooked.frames + 2
        output = apply_to_chunk(hooked, chunk, reference, far_active)

        assert len(output) == CHUNK_SAMPLES, f"chunk {index} lost samples"
        assert all(value != 0.0 for value in output[AEC_FRAME_SAMPLES - 1 :]), f"chunk {index} has a zeroed frame"
        if index % 2 == 0:
            assert output[0] != 0.0, f"the reset requested in chunk {index} was applied too early"
        else:
            assert output[0] == 0.0, f"the reset from chunk {index - 1} did not land at this boundary"

    assert hooked.frames == (CHUNKS + 1) * (CHUNK_SAMPLES // AEC_FRAME_SAMPLES)
