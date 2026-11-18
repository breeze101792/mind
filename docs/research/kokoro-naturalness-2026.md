# Kokoro naturalness in a real-time voice assistant

Verified 2026-11-18 against this repo: `sherpa-onnx==2.0.1` (released
2026-10-26), model `kokoro-multi-lang-v1_0`, Ryzen 7 5700G, 8 threads.

## Q1. Streaming / chunked TTS architecture

**Documented.** Pipecat aggregates LLM tokens into sentences by default
(`TextAggregationMode.SENTENCE`) and offers `TOKEN` mode "for lower latency";
it claims "end-to-end latency often under 200 ms" for WebSocket providers
(https://docs.pipecat.ai/pipecat/learn/text-to-speech). LiveKit wraps
non-streaming TTS in `StreamAdapter`, which tokenises text with a sentence
tokeniser and synthesises per sentence
(https://github.com/livekit/agents/blob/main/livekit-agents/livekit/agents/tts/stream_adapter.py).
Cartesia keeps one `context_id` across many `transcript` chunks, with
`continue=true` and a default `max_buffer_delay_ms` of 3000
(https://docs.cartesia.ai/api-reference/tts/websocket). ElevenLabs exposes
`previous_text`, `next_text` and `previous_request_ids` explicitly "to improve
the speech's continuity when concatenating together multiple generations" and
"when splitting up a large task into multiple requests"
(https://elevenlabs.io/docs/api-reference/text-to-speech/stream). OpenAI streams
via chunked transfer encoding, PCM at 24 kHz
(https://developers.openai.com/docs/guides/text-to-speech).

So: production pipelines are sentence-level by default, token-level only where
the provider accepts raw tokens, and they avoid seams at the protocol level (one
context, continuity hints) rather than by crossfading.

**What causes the choppiness.** Kokoro's own voice documentation states voices
perform best on 100–200 tokens, are weak "on short utterances, especially less
than 10-20 tokens", and suggests "bundle shorter utterances together"
(https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md). A comma clause
is often under that. Each `generate()` call also ends the utterance, so the
model emits sentence-final pitch fall and the next call resets pitch. Locally,
default `silence_scale=0.2` cuts pauses hard: the same 7.12 s of speech becomes
9.50 s at `silence_scale=1.0`. Playback gaps were already removed here by the
long-lived `aplay` process (`src/mind/audio/devices.py:77`).

**Not established.** I found no published perceptual measurement isolating
comma-level chunking. Vendor docs confirm boundary discontinuity is real and
mitigate it, but publish latency, not naturalness.

**True incremental models.** Kokoro (StyleTTS2/ISTFTNet) and Piper (VITS) are
non-autoregressive and expose no incremental vocoder; sherpa-onnx's callback
fires per `max_num_sentences` (default 1), i.e. per sentence
(`sherpa-onnx/csrc/offline-tts.h`). KittenTTS 2 documents chunk-level streaming
and states plainly "Streaming is chunk-level, not token-level"
(https://github.com/KittenML/KittenTTS). CosyVoice2 claims bi-streaming at
150 ms (https://github.com/FunAudioLLM/CosyVoice). No CPU-viable token-level
vocoder appeared in the sources read.

## Q2. Kokoro specifics in sherpa-onnx

**sid table.** Published: `0->af_alloy … 3->af_heart … 16->am_michael …
21->bf_emma … 53->em_santa`
(https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/kokoro.html). The
same page's heading and the RTF table say 53 speakers, the table lists 54, and
the installed library reports `num_speakers == 54`. Treat 54 as correct; the
prose is stale.

**Most natural English.** Kokoro's `VOICES.md` grades, described as estimates of
training-data quality: `af_heart` A, `af_bella` A-, `af_nicole` B-, `bf_emma`
B-, `am_michael`/`am_fenrir`/`am_puck` C+. No independent perceptual comparison
was found, so this is the author's judgement, not a measurement.

**Parameters.** `speed` is the only duration control; there is no
`length_scale`. `silence_scale` defaults to 0.2 and accepts 0.01–10
(`offline-tts.cc`). `num_steps` applies to flow-matching models, not Kokoro.
Inference: 0.6–1.0 for `silence_scale` restores pauses; 0.95–1.05 for `speed`.

**The load-bearing defect for 2.0.1.** PR #4055 "Remove espeak-ng and
piper-phonemize" (merged 2026-10-20) left the English Kokoro frontend
lexicon-only. Issue #4139 reports that out-of-vocabulary words and numbers are
dropped, and the maintainer replies "We ignore OOVs"
(https://github.com/k2-fsa/sherpa-onnx/issues/4139). Confirmed on this build:
`1969`, `Hedy` and `xylophonix` each log `OOV word skipped`, and
"The budget is 1969 dollars." renders the same length as "The budget is
dollars." (±0.03 s). So the premise about espeak-ng's flat English intonation
does not apply to 2.0.1 — espeak-ng is not used for English at all. Workarounds:
add entries to `lexicon-us-en.txt`, normalise numbers before synthesis (no
English rule FST ships), or pass `phoneme_codepoints`.

## Q3. CPU alternatives, 2026

| Model | Licence | CPU RTF | Incremental output |
|---|---|---|---|
| Kokoro v1.0 | Apache-2.0 | 4.47 @2 threads on RPi 4; **0.25 measured here** (8 threads) | sentence only |
| Piper (piper1-gpl) | GPL-3.0; legacy `rhasspy/piper` MIT, archived 2025-08 | 0.48 @2 threads on RPi 4 (en_US-medium) | sentence chunks, `--output-raw` |
| CosyVoice2 | Apache-2.0 | not published | bi-streaming, 150 ms (GPU) |
| GPT-SoVITS | MIT | not published | no |
| KittenTTS 0.8 | Apache-2.0 (weights) | "real time on a CPU", unquantified | no |
| KittenTTS 2 | code Apache-2.0; weights Stellon Labs Community Licence | claims CPU realtime | chunk-level |

RTF sources: https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/rtf.html
and local measurement (`generate`, 7.12 s audio in 1.79 s).
Licences: GitHub API metadata for `OHF-Voice/piper1-gpl`, `FunAudioLLM/CosyVoice`,
`RVC-Boss/GPT-SoVITS`, `KittenML/KittenTTS`; HF model metadata for weights.
No published head-to-head quality comparison of these on CPU was found.

## Recommendation

Keep sentence chunks. Raise `silence_scale` off 0.2. Fix OOV dropping before
judging voice quality — it silently deletes names and numbers. At RTF 0.25 there
is enough headroom to synthesise multi-sentence paragraphs per call, which is
what Kokoro's own documentation recommends.
