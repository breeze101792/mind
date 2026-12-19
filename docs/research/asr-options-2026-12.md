# Local zh–en ASR options against the current sherpa-onnx streaming pipeline

Research note, 2026-12-19. Read-only survey. Observation = read directly from the cited
source; inference = my conclusion; assumption = unverified premise. Every external page
was opened on 2026-12-19 unless a different date is stated.

## Question

What **local, no-network** speech-to-text options exist as of December 2026 that could beat
or supplement the pipeline in this repo, and at what cost? Specifically: newer streaming
zh+en models for sherpa-onnx, CPU-streaming alternatives with real partials, whether a
150–400 ms offline second pass is measurable on CPU, what the local audio-LLMs actually
measure, and whether any local model emits a **semantic** end-of-utterance.

Grounding (the pipeline as given, not re-verified): `pyproject.toml:10` pins
`sherpa-onnx>=2.0.1`; `mind.toml:54` selects
`sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20`; `mind.toml:67` sets
`asr_threads = 4`; `mind.toml:73` sets `asr_engine = "sherpa"`. The installed 2.0.1 wheel
was published **2026-10-27** (PyPI JSON, `releases["2.0.1"][0].upload_time`);
latest at survey time is 2.0.4.

## Finding

1. **Yes, there is a newer true-streaming zh+en model, and it is already in sherpa-onnx:
   X-ASR-zh-en (2026-06-05).** It is a Zipformer transducer with four selectable chunk
   sizes (160/480/960/1920 ms), int8 archives of 134 MB, Apache-2.0 code *and* weights,
   and published *streaming* WER/CER. It produces partials by construction. It is the only
   model released after 2023-02-20 that is a dedicated streaming zh+en transducer.
2. **Nothing else newer is bilingual-zh-en and streaming.** The 2025-06-30 Zipformers are
   Chinese-only; Moonshine Streaming and Nemotron Streaming are English-only;
   Canary-1b-v2 and Parakeet-TDT-0.6B-v3 are 25 European languages with no Chinese.
   The only other multilingual-zh streaming transducer is the 7-language
   `...ar_en_id_ja_ru_th_vi_zh-2025-02-10`, with no published Chinese CER.
3. **A 150–400 ms offline finalize is realistic only for encoder-only models.**
   SenseVoice-Small at ~20× realtime (8 threads, Q8) implies ~150 ms of compute for a 3 s
   utterance; Paraformer at ~21× implies ~143 ms. **Whisper cannot:** openai/whisper pads
   every input to a fixed 30 s / 3000-frame mel window (`whisper/audio.py:17-18,65-67`),
   and whisper.cpp does the same (`src/whisper.cpp:3254-3264`), so short-clip cost is one
   full 30 s encoder pass — measured at 8–17 s for `large` on 8-thread desktop CPUs
   (whisper.cpp issue #89, 2022 code) and 3.2× realtime for `large-v3-turbo` on 8 threads
   (FunASR BENCHMARKS.md, 2026).
4. **No audio-LLM has a published CPU ≥1× realtime measurement on an 8-core desktop.**
   The measured CPU data points that exist are all below 1× (Voxtral-Mini ≈0.16× on 4 cores;
   Qwen2.5-Omni-3B ≈0.11× on a Pi 5; Qwen3-ASR-0.6B ≈0.49× on a Pi 5). Qwen3-Omni exists
   only as **30B-A3B**, which does not fit an 8 GB card even at 4-bit. No published
   RTX 4060 Ti (or any 8 GB consumer GPU) realtime-factor or TTFT figure was found for any
   of the models in this section.
5. **Semantic turn-end detection exists locally and covers Chinese**, as a *separate*
   model rather than an ASR output: Smart Turn v3 (8M params, Whisper-tiny encoder,
   BSD-2-Clause, 23 languages incl. Chinese, 12.6 ms on a CPU instance) and LiveKit Turn
   Detector (Qwen2.5-0.5B + INT8 ONNX, 14 languages incl. Chinese). The one ASR that
   emits a turn-end signal natively (Kyutai semantic VAD) has no Chinese.
6. **No local ASR emits an explicit semantic end-of-turn token.** Kyutai's `stt-1b-en_fr`
   is the only one whose *model output* includes semantic VAD; X-ASR's own docs state
   plainly that "streaming ASR alone is not enough … the decoder can produce partial text,
   but it does not know when a user has finished speaking", and pair it with an external VAD.

## Q1 — sherpa-onnx streaming models after 2023-02-20

Sources: sherpa-onnx docs pretrained-model index and the online-transducer / online-CTC /
online-paraformer / X-ASR pages (accessed 2026-12-19); the `asr-models` release asset list
(GitHub API, 570 assets, 2026-12-19); the sherpa-onnx commit history.

| Model | Date | True streaming + partials | int8 size | Published accuracy | Likely fit here |
|---|---|---|---|---|---|
| **X-ASR-zh-en** 160/480/960/1920 ms (`sherpa-onnx-x-asr-*-streaming-zipformer-transducer-zh-en-*`) | 2026-06-05 | **Yes** (chunked Zipformer2 transducer) | **134 MB** archive (encoder.int8 148 MB in the 480 ms variant) | Streaming 480 ms: LibriSpeech clean 2.99 / GigaSpeech 7.36 / WenetSpeech net 9.70 / meeting 7.46. Offline: 2.56 / 5.56 / 9.17 / 5.83. GigaSpeechBench per-domain tables also published. **No code-switch CER.** | **Direct drop-in candidate; same runtime, same API family** |
| `sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30` | 2025-06-30 | Yes | 154 MB encoder | — (Chinese only) | No English |
| `sherpa-onnx-streaming-zipformer-zh-xlarge-int8-2025-06-30` | 2025-06-30 | Yes | 726 MB encoder | — (Chinese only) | No English; heavy |
| `sherpa-onnx-streaming-zipformer-ctc-zh-*2025-06-30`, `small-ctc-zh-*2025-04-01` | 2025 | Yes (CTC) | 154 MB / small | — | Chinese only |
| `sherpa-onnx-streaming-zipformer-multi-zh-hans-2023-12-12` (+int8 2023-12-13) | 2023-12-12 | Yes | 67 MB encoder | — | Chinese only (docs: "supports only Chinese") |
| `sherpa-onnx-streaming-paraformer-bilingual-zh-en` | undated (2023-era) | Yes (streaming paraformer) | 158 MB + 68 MB | Demo output mangles a zh digit phrase (`礼拜二` → `零八二`) | Bilingual, but the visible code-switch decode is worse than X-ASR's |
| `sherpa-onnx-streaming-zipformer-ar_en_id_ja_ru_th_vi_zh-2025-02-10` | 2025-02-10 | Yes | 296 MB encoder | — (no per-language zh CER found) | 7 languages; zh is one of them |
| `sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20` (**current**) | 2023-02-20 | Yes | 511 MB model dir (`README.md:19`) | — | Baseline |
| `sherpa-onnx-streaming-zipformer-bn-vosk-2026-02-09`, kroko en/es/fr/de 2025-08, ru 2025-08, T-one ru 2025-09, nemotron-en 2026-01, paraformer-trilingual zh-yue-en | 2025–2026 | Yes | — | — | Not zh+en |

**No newer dedicated bilingual zh+en streaming Zipformer exists besides X-ASR.** Verified
two ways: the docs "Online transducer models" page lists only the 2023-02-20 (and its small
2023-02-16 sibling) as bilingual; and the release asset list contains exactly one 2026
streaming zh-en family (X-ASR) plus the 2025-02-10 multilingual one.

X-ASR provenance and licence, read directly:
- Repo <https://github.com/Gilgamesh-J/X-ASR> (Apache-2.0 `LICENSE`, verified): ~1 M hours of
  training data, "offline-streaming unified transducer", 0.16 B params, chunks
  160/480/960/1920 ms, punctuation and casing, "true streaming decoding".
- Weights on HF `GilgameshWind/X-ASR-zh-en`, `license: apache-2.0`, last modified
  2026-07-29; fp32 encoder 592,967,053 B per chunk variant.
- Export landed in sherpa-onnx as commit `f2991e2e36`, "Export X-ASR models to sherpa-onnx
  (#3662)", 2026-06-05; QNN export 2026-06-08; Android QNN demo 2026-06-10.
- Since the installed 2.0.1 wheel (2026-10-27) postdates that commit, the pinned version
  can run these checkpoints. Also note the runtime support is generic `zipformer2`
  transducer inference — the June commit adds export scripts, not new inference code.

Measured in the docs demo: 480 ms int8 model, **1 thread**, 10 s wav → `Elapsed seconds:
0.36, RTF = 0.036`, decoding a genuinely code-switched utterance ("昨天是 Monday，today is
礼拜二， the day after tomorrow 是星期三"). That is an offline file decode, not a
per-chunk streaming measurement; no 4-thread streaming RTF is published.

## Q2 — streaming alternatives for zh+en on CPU

| System | True streaming with partials? | zh+en? | Measured CPU cost | Licence (code / weights) |
|---|---|---|---|---|
| **X-ASR-zh-en** (via sherpa-onnx) | **Yes** | **Yes** (code-switch demo) | RTF 0.036, 1 thread, 10 s file (docs demo) | Apache-2.0 / Apache-2.0 |
| sherpa-onnx streaming Paraformer bilingual | Yes | zh (+方言) + en | RTF 0.21, fp32, 1 thread, 10 s file (docs demo) | FunASR code MIT; weights under the FunASR model licence (see note) |
| FunASR streaming Paraformer (native) | Yes | zh + en (bilingual checkpoint) | no x86 RTF published for the streaming path | MIT / FunASR model licence |
| Fun-ASR-Nano-2512 (800 M) | Streaming SDK exists but **vLLM/GPU**; llama.cpp path offline | zh+en | decoder is a 0.6B LLM; **no clean RTF published** (`BENCHMARKS.md` footnote: "A clean RTF lands once the CLI separates model-load from compute") | Apache-2.0 / Apache-2.0 |
| Moonshine Streaming (tiny 34M, small 123M) | **Yes** (sliding-window encoder, 80 ms lookahead) | **English only** | none published in the card | MIT / MIT |
| Moonshine v2 (zh) | No — offline, docs demonstrate "real-time … with VAD" | zh among 8 languages | no CPU RTF found | MIT (repo) |
| NVIDIA Nemotron Speech Streaming 0.6B | Yes | **English only** | no x86 RTF; card publishes WER only | NVIDIA Open Model License (weights) |
| Canary-1b-v2 / Parakeet-TDT-0.6B-v3 | Offline (VAD-chunked in sherpa-onnx) | **25 European languages, no zh** | — | CC-BY-4.0 / NVIDIA licence |
| whisper.cpp `--stream` | **No** — re-runs `whisper_full` over the last `--length` (10 s) every `--step` (3 s); no local agreement, no endpointing | zh+en | large-v3-turbo 3.2× realtime, 8 threads (FunASR `BENCHMARKS.md`, 2026) | MIT / MIT-ish (repo MIT, HF card apache-2.0 — inconsistent) |
| Vosk `vosk-model-cn-0.22` / `-small-cn-0.22` | Yes (Kaldi nnet3 streaming) | **Chinese only** | no RTF published; CER 13.98 / 23.54 (SpeechIO-02), 27.30 / 38.29 (SpeechIO-06), 7.43 / 17.15 (THCHS) | Apache-2.0 / Apache-2.0 |
| SenseVoice-Small | **No** — offline only | zh, en, yue, ja, ko | ~20× realtime, 8 threads, Q8 | MIT code / FunASR model licence |
| Qwen3-ASR 0.6B / 1.7B | Streaming **only with the vLLM backend** (README: "streaming inference is only available with the vLLM backend"); sherpa-onnx path is offline + VAD | 52 languages/dialects | Pi 5: 0.493× / 1.217× (secondary: repo note `emotion-aware-asr-cpu-2026.md:59`) | Apache-2.0 code (verified LICENSE) |

Licence note (secondary, not re-fetched this pass): FunASR *weights* (SenseVoice, Paraformer)
carry the FunASR `MODEL_LICENSE` v1.1, not an OSI licence —
`docs/research/emotion-aware-asr-cpu-2026.md:129-133` documents that from the file text.
The FunASR *code* LICENSE I re-read this pass: "MIT License Copyright (c) 2025 FunASR".

## Q3 — can a 2–4 s utterance be finalized in 150–400 ms on 8-core CPU?

| Path | Published measurement (quote) | Clip used | Hardware | Implied wall time for a 3 s clip | Fits 400 ms? |
|---|---|---|---|---|---|
| SenseVoice-Small, Q8/int8 | "~20× real-time" (FunASR `BENCHMARKS.md`) | 44–60 s clips | CPU, 8 threads, model load excluded | **≈150 ms** compute | **Yes, at the low end** |
| Paraformer, Q8/int8 | "~21× real-time" (same file) | 44–60 s | 8 threads | ≈143 ms | **Yes** |
| whisper.cpp `large-v3-turbo` | "3.2×", 8 threads (same file) | 44–60 s | 8 threads | one 30 s encoder pass ⇒ **multiple seconds** | **No** |
| whisper.cpp `small` | encoder 1,393 ms on Ryzen 9 5950X 8T (issue #89, commit `fcf515d`, 2022) | n/a (encoder only) | 8T desktop | ≈1.4 s + decode | **No** |
| whisper.cpp `large` | encoder 8,118 ms (5950X 8T), 10,869 ms (i9-13900K 8T), 16,917 ms (3900X 8T), all issue #89, 2022 code, large v1 | n/a | 8T desktop | 8–17 s | **No** |
| faster-whisper `large-v3-turbo` int8 | **no published CPU number found** | — | — | ≥ one 30 s encoder pass by construction | **No (inference)** |
| faster-whisper `small` int8 | 13 min audio in 1m42s = 7.6× (README, i7-12700K 8 threads) | 13 min | 8T desktop | throughput-based only | **No for a short clip** |

**Structural fact, re-verified this pass:** openai/whisper's mel input is a fixed
"480000 samples in a 30-second chunk" / "3000 frames" (`whisper/audio.py:17-18`) with
`pad_or_trim(..., length=N_SAMPLES)` (`:65-67`); whisper.cpp pads "30 seconds of zeros at
the end of audio (480,000 samples)" (`src/whisper.cpp:3254-3264`, master, 2026-12-19).
**Consequence (inference):** every Whisper-family short-clip latency is dominated by one
30 s encoder pass, so throughput RTF measured over long audio *understates* short-clip
latency. faster-whisper/CTranslate2 is faster per pass than ggml, but no published number
exists for a 2–4 s clip.

**Not established:** there is **no published wall-clock measurement of SenseVoice-Small
int8 on a 2–4 s clip** on x86. The 150 ms is arithmetic from a published RTF, not a
measurement on this class of host, and excludes feature extraction, VAD boundaries and
model-load (the RTF excludes load explicitly).

## Q4 — local audio-LLM ASR

| Model | Params shipped | Streaming | Measured CPU | Measured GPU RTF / TTFT | zh+en | Licence |
|---|---|---|---|---|---|---|
| Qwen3-Omni (Instruct / Thinking / Captioner) | **30B-A3B** (no 4B/8B in the official org; HF search returns only 30B-A3B) | chunked streaming responses | none found | no RTF/TTFT in the card; benchmarks are accuracy only | 19 speech-in languages incl. zh, en | not verified this pass |
| Qwen3-ASR 0.6B / 1.7B | 0.6B / 1.7B | offline (streaming = vLLM only) | Pi 5 0.493× / 1.217× (secondary) | no consumer-GPU RTF found | 52 languages/dialects | Apache-2.0 code |
| Voxtral-Mini-3B-2507 | 4.68B | offline | ≈0.16×, 4-core, Q4_K, 11 s clip → 70 s (third-party, in `emotion-aware-asr-cpu-2026.md:201-205`) | card has no RTF | **no zh** (en/fr/de/es/it/pt/nl/hi) | Apache-2.0 |
| GLM-ASR-Nano-2512 | 1.5B | offline | none | none | zh + en + Cantonese + dialects | MIT |
| Step-Audio-2-mini | **8.3B** (`safetensors.total` 8,315,179,264) | end-to-end speech, duplex; "CUDA Toolkit" required | none | none in card | en, zh | Apache-2.0 |
| Fun-ASR-Nano-2512 | 800M | offline on CPU; streaming = vLLM/GPU | no RTF | — | zh+en | Apache-2.0 |
| Kyutai `stt-1b-en_fr`, `stt-2.6b-en` | 1B / 2.6B | **true streaming** (0.5 s / 2.5 s delay) | none | L40S: 64 streams at 3× realtime; H100: 400 streams | **no zh** | CC-BY-4.0 |
| Rumble-2-Flash | 0.5B (Qwen3-ASR-0.6B fine-tune) | offline | none | H200/vLLM: RTFx 4245–7308 | 45 languages incl. zh, yue | Apache-2.0 |

**Can any do ≥1× realtime or ≤400 ms for a 3 s clip locally?**
- On CPU: **no measured evidence at all.** Every measured CPU figure found is below 1×.
- On an 8 GB RTX 4060 Ti: **no published measurement exists** for any of these. The size
  arithmetic rules out Qwen3-Omni-30B-A3B (≈60 GB bf16, ≈17 GB at 4-bit) and
  Step-Audio-2-mini (≈16.6 GB bf16, ≈4–5 GB at 4-bit — fits only quantized, unmeasured).
  GLM-ASR-Nano (1.5B) and Rumble-2-Flash (0.5B) fit comfortably but are unmeasured there.
  That is an evidence gap, not a result.

## Q5 — semantic end-of-utterance / turn-end

| System | Form | What it outputs | Chinese? | Measured latency | Licence |
|---|---|---|---|---|---|
| **Smart Turn v3** (`pipecat-ai/smart-turn-v3`) | 8M params: Whisper-Tiny **encoder** + shallow linear head, 8 MB int8 ONNX | P(turn complete) from the raw waveform, no transcript | **yes, 23 languages incl. Chinese** | "12.6 ms" on AWS c7a.2xlarge CPU; 4.3 ms on A100; 59.8 ms on c8g.medium (Daily blog, 2025-09-11) | BSD-2-Clause |
| **LiveKit Turn Detector v1** (`livekit/turn-detector`) | Qwen2.5-0.5B-Instruct distilled, INT8 ONNX, text-classification | EOU probability from the **transcript** (+ agent's last message in v1.1) | **yes, 14 languages incl. zh** | decision latency 810 ms at 5% cut-off / 414 ms at 10% (English, 2,288 turns); 521 / 329 ms multilingual (blog 2026-11-20) | `livekit-model-license` (not OSI) |
| LiveKit v1.1-mini | audio-only variant, open weights, CPU | EOU from audio | same 14 languages | 1,124 ms at 5% cut-off (English) | same |
| **Kyutai semantic VAD** (`kyutai/stt-1b-en_fr`) | part of the streaming STT model | semantic VAD as a model output — the only ASR-native turn-end found | **no** (en/fr) | none published for CPU | CC-BY-4.0 |
| TEN Turn Detection | Qwen2.5-7B, text-based | EOU from transcript | zh in its benchmark table | GPU-only figures in third-party comparison | not verified |

X-ASR's own README states the problem explicitly: "streaming ASR alone is not enough for
interactive use: the decoder can produce partial text, but it does not know when a user has
finished speaking. Adding VAD-based endpointing makes the system usable". Their demo pairs
X-ASR with FireRedVAD — i.e. still silence/energy, not semantics.

## Observed vs inferred vs assumed

**Observed (read this pass):** X-ASR release dates, asset names, sizes, published WER/CER,
Apache-2.0; the sherpa-onnx docs demos and their RTF lines; the full `asr-models` asset list;
sherpa-onnx 2.0.1 upload date; the commit that added X-ASR export; Moonshine Streaming
language = en and sizes; Moonshine v2 zh support; Nemotron licence and English-only name;
Canary-1b-v2 language list; Vosk Chinese model sizes/CERs/licence; whisper.cpp and
openai/whisper 30 s padding (file:line); FunASR BENCHMARKS RTF table; faster-whisper README
CPU table; whisper.cpp issue #89 encoder timings; Qwen3-ASR streaming = vLLM-only and its
Apache-2.0 LICENSE; Qwen3-Omni = 30B-A3B only and its 19 speech languages; Step-Audio-2-mini
8.3B + Apache-2.0 + CUDA requirement; GLM-ASR-Nano 1.5B + MIT; Voxtral card languages (no zh);
Kyutai 1B/2.6B, semantic VAD, 64 streams @3× on L40S; Smart Turn 8M/8 MB/BSD-2/23 languages/
12.6 ms; LiveKit 0.5B/INT8/languages/latencies.

**Inferred:** that a 3 s clip costs ≈ clip/RTF for SenseVoice/Paraformer (the published RTF
is over 44–60 s clips, so fixed per-call overheads are not represented); that
faster-whisper's short-clip cost is one 30 s encoder pass (shared Whisper input shape, not a
CTranslate2 source read); that Qwen3-Omni-30B-A3B and Step-Audio-2-mini do not fit 8 GB from
parameter count × bytes.

**Assumed:** that this assistant's turns are short, close-mic, and mostly one speaker — the
condition under which the clip-length arithmetic is meaningful.

## Open / conflicting

1. **No code-switch CER for X-ASR.** Its published numbers are monolingual benchmarks
   (LibriSpeech/GigaSpeech/WenetSpeech) plus per-domain GigaSpeechBench. The code-switch
   evidence is a single demo line in the sherpa-onnx docs. Settling it needs an intra-sentence
   zh-en test set decoded by both the current model and X-ASR.
2. **No 4-thread streaming RTF for X-ASR.** The only number is a 1-thread file decode. A
   local run on the Zen 3 host would settle whether 480 ms chunks keep up with 4 threads and
   what the partial-update cadence is.
3. **No measured short-clip wall time for SenseVoice int8 on x86.** The 150 ms is derived.
4. **No consumer-GPU (8 GB) figures for any audio-LLM.** All published RTFx are H100/H200/
   L40S. The 4060 Ti question is unanswered by the literature.
5. **The 7-language streaming zipformer (2025-02-10) has no per-language Chinese CER**, and I
   did not verify its weight licence; it is a PengChengStarling export
   (`yangb05/PengChengStarling`).
6. **X-ASR's technical report is "Coming Soon"** — no training-data composition, no
   code-switch evaluation protocol, so its 1 M-hour claim is unverifiable.
7. **LiveKit's weights are not OSI-licensed** (`livekit-model-license`); redistribution terms
   need a legal read, not an engineering one.

## Bottom line for a CPU-only zh–en assistant that needs partials

- The current 2023-02-20 bilingual Zipformer is no longer the only option: **X-ASR-zh-en
  (2026-06-05) is a same-runtime, same-API, 134 MB int8, Apache-2.0 streaming zh+en
  transducer with four chunk sizes**, and its own docs demo decodes intra-sentence
  code-switching correctly.
- It is the **only** newer streaming zh+en model; everything else released since is
  Chinese-only, English-only, or European-only.
- Partial hypotheses are native to every option in Q1/Q2 — none of them removes the
  endpointing and barge-in signal the pipeline depends on.
- For a second pass, **only encoder-only models fit 150–400 ms**: SenseVoice ~150 ms and
  Paraformer ~143 ms of compute for 3 s. **Whisper is disqualified on CPU** by its fixed
  30 s window, whatever the quantization.
- Audio-LLMs are not evidenced as CPU-viable at ≥1× realtime, and **no 8 GB-GPU measurement
  exists** for them; Qwen3-Omni is 30B-A3B and does not fit.
- Semantic turn-end detection exists and covers Chinese **as a separate 8 MB model**
  (Smart Turn v3, 12.6 ms CPU, BSD-2) or a 0.5B transcript classifier (LiveKit, non-OSI
  licence); **no ASR emits a turn-end token in Chinese**.
