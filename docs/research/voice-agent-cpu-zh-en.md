# Voice agent on CPU-only Linux: streaming zh–en ASR, TTS, latency, AEC

Research note, 2026-11-18. Question: which local models and audio front-ends can carry a
Mandarin + embedded-English (code-switched) voice agent on an x86 Linux box with no GPU,
and what latency is defensible. Observation = read from the cited source; inference = mine.

## 1. ASR

| Model (params) | True streaming? | CPU speed (source-measured) | Size / RAM | Licence | zh–en CS evidence |
|---|---|---|---|---|---|
| sherpa-onnx streaming Zipformer bilingual zh-en 2023-02-20 (~tens of M) | Yes, partial hypotheses | RTF 0.221 = 4.5× realtime, 1 thread, 17.6 s file | int8 transducer + tokens; small variant 158 MB total | Apache-2.0 | Demo output is code-switched; **no published CER** |
| FunASR streaming Paraformer (220M) | Chunked, 600 ms chunk + 300 ms lookahead | 15.6× realtime (offline Paraformer-Large, CPU); streaming not published | ~400 MB f16 | MIT (repo) | CS-Dialogue: Paraformer MER 9.65 % |
| SenseVoice-Small (234M) | **No** — offline, needs VAD segment | 17.2× realtime CPU | 449 MB f16 / ~250 MB q8 | see repo licence file | CS-Dialogue: **MER 6.71 %** (best of 4) |
| faster-whisper large-v3-turbo (809M) | No (VAD-chunked) | ~5× realtime, int8, i5-13400F | ~2.5 GB int8 | MIT | Whisper large-v2 MER 15.29 %; turbo not measured |
| whisper.cpp large-v3-turbo | No (VAD- or window-chunked) | RTF 0.026 ≈ 38× realtime CPU | ~1.6 GB q5 | MIT | as above |
| Parakeet TDT 0.6B v3 | No (chunk streaming in NeMo) | 26× RTF int8, 8 vCPU EPYC | 1.5 GB RSS int8 | CC-BY-4.0 | **No zh**; NVIDIA: "not fully tuned for code-switching" |
| Moonshine v2 Mandarin tiny (34M) | Yes | not published | ~30 MB | MIT | 16.1 % no-space CER, Mandarin-only model |
| Canary-1B-v2 | Chunked | not published | — | CC-BY-4.0 | 25 European languages, no zh |

Sources: sherpa-onnx docs (`k2-fsa.github.io/sherpa/onnx/python/decode-files.html`,
`.../pretrained_models/online-transducer/zipformer-transducer-models.html`);
FunASR `README_zh.md` and `docs/python_api.md`; funasr.com benchmark page (184 clips, H100
GPU + CPU rows); CS-Dialogue, arXiv 2502.18913 Table 8; x2q.net whisper backend shootout
(2026-06-10) CPU rows; `github.com/gauravvij/parakeet-optimization`; Moonshine
`docs/models/available-models.md`; NVIDIA HF discussion reply, 2025-09-10.

Observations: (a) the only head-to-head zh–en CS table I found is CS-Dialogue, and it is
single-turn read/ spontaneous dialogue, not assistant speech. (b) Fun-ASR (LLM-ASR) reports
streaming CS WER of 2.28–5.85 % (arXiv 2509.12508 Table 5) but on in-house + TTS-synthesised
sets — not reproducible, and it is offline (3.6× realtime CPU).
Inference: SenseVoice is the accuracy-per-cycle leader for endpoint-final text; sherpa-onnx
streaming Zipformer is the only candidate giving partials at usable CPU cost, with unknown
accuracy on CS speech.

## 2. TTS

| Model | Incremental audio out? | CPU first-audio | Licence (weights) | Mandarin | zh–en in one sentence |
|---|---|---|---|---|---|
| Kokoro-82M | Chunk-per-text; no intra-sentence streaming | ~0.65 s for 12 chars; RTF 0.57–0.79 (4-core EPYC) | Apache-2.0 | 8 voices v1.0; v1.1-zh adds ~100 | Community demo only (zh model + `en_callable`) |
| CosyVoice2-0.5B | **Yes**, bi-streaming | 150 ms claimed; only GPU/Triton P50 335 ms measured; **no CPU number** | Apache-2.0 code+weights; README adds "academic purposes" wording | strong (CER 1.45 %) | trained multilingual; no CS metric published |
| Piper (VITS) | Sentence-level pipe | sub-realtime on Pi 4 | engine GPL-3.0 (was MIT); per-voice | zh_CN voices exist | **no evidence**; espeak front-end |
| GPT-SoVITS v2Pro+ | Sentence-level via external server | RTF 0.526 on M4 CPU | MIT | good, cross-lingual | strength is cross-lingual, not intra-sentence CS; no metric |
| XTTS-v2 | Streaming inference in Coqui API | slow on CPU (no figure read) | **CPML — non-commercial** | yes (zh-cn) | no metric |
| F5-TTS | No (full-utterance flow matching) | not published | **CC-BY-NC-4.0** | yes | no metric |
| Matcha-TTS | No | few-step, fast; no figure read | MIT code, per-checkpoint | sherpa-onnx zh checkpoints | no metric |

Sources: `github.com/hexgrad/kokoro`, HF card, heyneo CPU benchmark (2026-07-06);
arXiv 2412.10117 and CosyVoice issue #1835 (Triton P50 334.91 ms, concurrency 1);
`github.com/rhasspy/piper` + VOICES.md + PyPI piper-tts metadata; GPT-SoVITS README via
localaimaster (2026-08-16); XTTS-v2 LICENSE.txt; F5-TTS README; cartesia.ai licence survey.

Inference: only CosyVoice2 and GPT-SoVITS are architecturally able to start before the
sentence ends; on CPU, CosyVoice2's first-packet figure is unproven and its LM+flow+vocoder
chain is likely the most expensive per token of the list.

## 3. Latency

Published measured numbers, all cloud or GPU-backed:
- 755 ms measured TTFA, streaming cloud stack (arXiv 2603.05413, §7).
- 477–627 ms text-in→first audio locally with Parakeet + Kokoro; full turn 1.3–1.5 s
  (anasnasseur.com, 2026-10-21).
- 1,557 ms first-audio for an STT+local LLM+GPT-SoVITS chain on M4 Pro
  (SSRN 6540098).
I found **no published end-to-end TTFA for a CPU-only zh–en cascade**. Treat any sub-1 s
claim for this configuration as unverified.

Inference, CPU-only budget: ASR final 150–400 ms (SenseVoice on a 3 s utterance at
~17× realtime plus VAD hangover 300–500 ms dominates), LLM first sentence 300–900 ms for a
7–8B Q4 model, TTS first chunk 300–700 ms. Realistic target 1.2–2.0 s mouth-to-ear, with
endpointing the largest single term.

## 4. AEC and VAD

- AEC3 is usable from Python. `pywebrtc-audio` 0.2.0 ships Linux x86_64 wheels (pybind11,
  GIL released, AEC ≈622 µs per 100 ms frame, 161× realtime). `webrtc-audio-processing-python`
  (BSD-3) and `aec-audio-processing` (SWIG) are alternatives; `pipewire-aec` shows the
  system-level `module-echo-cancel aec_method=webrtc` route.
- Requirement observed: AEC3 needs a time-aligned far-end (render) reference and a correct
  `stream_delay_ms`; every wrapper exposes it. Wrong delay degrades cancellation.
- VAD: Silero (MIT, 32 ms chunks, 8/16 kHz, <1 ms/chunk); TEN VAD (16 kHz, 10/16 ms hop,
  faster transitions, but Apache-2.0 **plus an Agora non-compete clause**); webrtcvad
  (BSD, binary output, weakest in benchmarks). Independent: TEN AUC 0.917 vs Silero 0.63 at
  20 ms framing (arXiv 2610.14607) — Silero is framing-sensitive.

## Recommendation ranking (CPU-only, zh–en)

1. **ASR**: sherpa-onnx streaming Zipformer bilingual for partials + SenseVoice-Small on
   VAD endpoint for the final text (two-pass). Best evidence-to-cost ratio.
2. **ASR fallback**: SenseVoice-only if partials are not required.
3. **TTS**: Kokoro-82M (Apache, CPU RTF<1) unless cloning or true incremental audio is
   required; then CosyVoice2, accepting unmeasured CPU latency and the README's academic
   wording.
4. Avoid XTTS-v2 and F5-TTS for any commercial path.
5. Front-end: pywebrtc-audio AEC3 with TEN VAD (licence permitting) or Silero at 32 ms.

## Open questions for hardware testing

1. CER/MER of sherpa-onnx streaming Zipformer vs SenseVoice on the team's own zh–en CS set.
2. Whether partial-hypothesis churn causes TTS restarts (barge-in interaction).
3. CosyVoice2 first-chunk latency and RTF on the target CPU.
4. Kokoro zh quality and English-in-Chinese pronunciation with the `en_callable` path.
5. Kokoro + ASR + LLM resident RAM and thread contention (GIL).
6. Endpointing hangover that still feels natural in Chinese (300 vs 500 ms).
7. AEC3 ERLE with a laptop speaker/mic at realistic volume; required `stream_delay_ms`.
8. Barge-in false-trigger rate with AEC on vs an echo gate.
9. TEN VAD licence acceptability for the intended distribution.
10. Whether a 7–8B Q4 LLM first-sentence time leaves room for 1 s TTFA.
