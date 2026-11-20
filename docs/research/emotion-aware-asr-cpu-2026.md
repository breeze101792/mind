# Emotion / paralinguistic output from ≤3B open-weight ASR on CPU-only Linux (zh–en)

Research note, 2026-11-20. Read-only survey. Observation = read directly from the cited
source; inference = my conclusion; assumption = unverified premise. Every number below is
tied to the exact repo/version in play or to a dated external source.

## Question

Which open-weight speech-recognition models with **≤3B parameters** can give a local,
**CPU-only**, **Mandarin + English** voice assistant more than a transcript — emotion
labels or continuous arousal/valence — and what do they actually deliver: parameter count,
on-disk size, label set, whether emotion is a built-in head or a prompted guess, streaming
vs offline, measured CPU cost, code *and* weight licence, and Chinese quality.

Why it matters here: this repo already runs sherpa-onnx for ASR
(`mind.toml:54` model dir, `mind.toml:73` engine, `mind.toml:67` 4 threads) at version
**2.0.1** (`uv.lock:1641-1643`), on 16 kHz audio with 1200 ms end-silence endpointing
(`mind.toml:56`, `mind.toml:59`). Any change of ASR model is a change of this pipeline and
of the latency budget in `docs/research/voice-agent-cpu-zh-en.md` §3.

## Finding

1. **Exactly one candidate satisfies all of “≤3B”, “Mandarin + English”, “emotion output”,
   and “usable on CPU”: SenseVoice-Small (234M).** Its emotion is a **discrete 4-class
   token** — HAPPY / SAD / ANGRY / NEUTRAL, plus `EMO_UNKNOWN` — emitted once per
   utterance, offline only. No arousal/valence. (read: `model.py:639`, `tokens.txt`)
2. **The emotion output survives the ONNX export and is already exposed by the pinned
   sherpa-onnx**: `result.emotion`, `result.lang`, `result.event`
   (`sherpa-onnx/python/csrc/offline-stream.cc:83-88`). No new dependency, no Python
   post-processing needed.
3. **No other candidate in the list has any emotion output.** Fun-ASR-Nano, Qwen2.5-Omni-3B,
   Voxtral Mini, Canary-Qwen, granite-speech, kyutai stt-1b, Qwen3-ASR and GLM-ASR-Nano all
   return text only. For Qwen2.5-Omni-3B an LLM decoder *could* be prompted for an emotion
   word, but **no published evaluation of that exists** — it is unverified, not a feature.
4. **Four of the named candidates cannot transcribe Chinese at all** (Voxtral Mini, Canary-Qwen,
   granite-speech, kyutai stt-1b). They fail the primary requirement before emotion matters.
5. **Continuous arousal/valence does not exist for zh+en at ≤3B.** emotion2vec+ large is
   categorical (9 classes), not dimensional. Dimensional models I found are English-trained.
6. **CPU viability separates cleanly by architecture, not by parameter count.** Encoder-only
   CTC/transducer models (SenseVoice 234M, Paraformer 220M) run ~20× realtime on 8 CPU
   threads; every audio-LLM at 2–6B measured on CPU runs **slower than realtime**
   (Voxtral 4.68B ≈ 0.16×; Qwen2.5-Omni-3B ≈ 0.11× on a Pi 5).

## Comparison table

Sizes are the actual files on Hugging Face (read via the HF API, `?blobs=true`, 2026-11-20).
“bf16 GB” is the sum of the safetensors/`.pt` weights in the repo.

| # | Model | Params (total) | Weights on disk | Emotion output | Label set | Built-in or prompted | Streaming / partials | CPU evidence | Code / weights licence | Chinese evidence |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | **SenseVoiceSmall** | 234M (paper Tbl 7) | 936 MB fp32 `.pt`; ONNX 938 MB fp32 / 239 MB int8; GGUF 470 MB f16 / 235 MB q8 | **Discrete, per utterance** | HAPPY, SAD, ANGRY, NEUTRAL, EMO_UNKNOWN | **Built-in** (CTC prefix token, position 1) | **Offline only**; no partials | **~20× realtime**, 8 threads, Q8 (`BENCHMARKS.md`) | code MIT; **weights FunASR MODEL_LICENSE v1.1** (attribution, retain names) | CS-Dialogue MER 6.71 % (arXiv 2502.18913); CASIA SER UA 70.0 |
| 2 | Fun-ASR-Nano-2512 | 800M | `.pt` 1.97 GB; GGUF enc 469 MB + Qwen3-0.6B q8 805 MB | **None** | — | — | Streaming SDK exists but **vLLM/GPU**; llama.cpp path offline | CER 8.30 % on 184 zh clips; **RTF not published** | Apache-2.0 (code and weights) | AISHELL-1 1.80, AISHELL-2 2.75, Fleurs-zh 2.56 (self-reported) |
| 3 | Qwen2.5-Omni-3B | **≈6.0B total** (12 GB bf16) | 11.97 GB bf16 | Promptable only, **no head, no benchmark** | free text | **Prompted** (LLM) | 2 s chunked audio prefill; autoregressive text | **≈0.11× realtime on Pi 5** (ai-tier) | code Apache-2.0; **weights Qwen RESEARCH LICENSE — non-commercial** | card lists zh benchmarks; no emotion metric |
| 4 | Voxtral-Mini-3B-2507 | **4.68B** (index `total_parameters`) | 9.36 GB bf16 (repo also ships a 9.3 GB `consolidated`) | **None** | — | — | Offline; 32K ctx, 30 s windows | **≈0.16× realtime**, 4-core CPU, Q4_K, 11 s clip → 70 s; M2 CPU 16.6 s/sentence | **Apache-2.0** | **No Chinese** (8 languages listed) |
| 5 | canary-qwen-2.5b | ≈2.56B | 5.12 GB bf16 | **None** | — | — | Offline / batch (40 s chunks in fairness eval) | No CPU figure; card RTFx 418 is GPU | CC-BY-4.0 | **English only** |
| 6 | granite-speech-3.3-2b | ≈3.0B | 6.02 GB bf16 | **None** | — | — | Offline, two-pass | No CPU figure | Apache-2.0 | **No zh ASR**; En→Zh translation only |
| 7 | kyutai/stt-1b-en_fr | ≈1.0B | 1.98 GB + 385 MB Mimi | **None** | — | — | **True streaming**, 500 ms delay, semantic VAD | No CPU figure (L40S: 64 streams @ 3× RT); MLX RTF 0.67 | CC-BY-4.0 | **English + French only** |
| 8 | emotion2vec+ large (SER stage) | ~300M (card) | 1.95 GB `.pt` fp32 | **Discrete**, 9 classes, utterance-level | angry, disgusted, fearful, happy, neutral, other, sad, surprised, unknown | **Built-in** (SER model) | Offline per segment; 50 Hz frame features exist but classifier is utterance-level | No published CPU RTF | code: **no LICENSE file upstream**; **weights “other” → FunASR model licence** | paper: 10 languages; naturalistic Mandarin UA 55.4 % |
| 9 | *Qwen3-ASR-0.6B / 1.7B* (found, not requested) | 0.6B / 1.7B | GGUF published by `ggml-org` | **None claimed** | — | — | Streaming + offline unified, single model | **0.49× / 1.22× realtime on Pi 5** (ai-tier) | **Apache-2.0** | 30 languages + 22 Chinese dialects; WER 4.3 % / 3.2 % on ai-tier suite |
| 10 | *GLM-ASR-Nano-2512* (found) | 1.5B | 4.52 GB bf16 | **None claimed** | — | — | Offline (GGUF exists) | No published CPU figure | **MIT** | zh + en + Cantonese + dialects; AISHELL-1 1.81 |
| 11 | *LFM3-Omni-2B* (found) | 2.2B | — | **None claimed** | — | — | Omni, text+speech out | No CPU figure | “other” | zh + en speech |

## Evidence, per question

### 1. SenseVoiceSmall (234M) — what its emotion output actually is

**Parameter count and size.** 234M, non-autoregressive, languages zh/yue/en/ja/ko
(arXiv 2407.04051, Table 7). Files: `model.pt` 936,291,369 B (that is fp32 for 234M);
the sherpa-onnx ONNX export is 937,617,178 B fp32 and 239,233,841 B int8; the FunASR GGUF
build ships 470 MB f16 / 235 MB q8 / 936 MB f32 (HF API `?blobs=true` on
`FunAudioLLM/SenseVoiceSmall` and `csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`;
`FunAudioLLM/SenseVoiceSmall-GGUF` card, “Files” table).

**Mechanism — this is the important correction to the marketing.** Emotion is *not* a
separate head. The encoder is prefixed with four query embeddings
(language, two fixed event/emotion slots, text-norm) and the same CTC linear layer predicts
all four prefix tokens plus the transcript; the prefix is trained with its own CE loss:

```python
# SenseVoice/model.py:639
self.emo_dict = {"unk": 25009, "happy": 25001, "sad": 25002, "angry": 25003, "neutral": 25004}
...
# forward(): rich (prefix) tokens vs transcript
loss_ctc,  cer_ctc  = self._calc_ctc_loss(encoder_out[:, 4:, :], ..., text[:, 4:], ...)
loss_rich, acc_rich = self._calc_rich_ce_loss(encoder_out[:, :4, :], text[:, :4])
```

So the trained label set is **4 classes + unknown**, one label per utterance. Inference can
even ban the unknown class (`model.py:859`: `if kwargs.get("ban_emo_unk", False):
ctc_logits[:, :, self.emo_dict["unk"]] = -inf`), which leaves exactly four selectable labels.
The vocabulary
*does* contain `<|FEARFUL|>`, `<|DISGUSTED|>`, `<|SURPRISED|>`, `<|OTHER|>`
(`tokens.txt:25005-25008`, ids 25005-25009) but they are absent from `emo_dict`; building a
7-class UI from `tokens.txt` would advertise classes the checkpoint was not trained to emit
(inference from the code above; the model card's SER figure also shows only the four).

**Does the ONNX export preserve it? Yes — verified in code, not by trusting the card.** The
exporter keeps the full CTC vocabulary as a single `logits` output
(`export-onnx.py`: `output_names=["logits"]`, `vocab_size = params["tokenizer"].sp.vocab_size()`,
and `modified_forward()` returns `self.ctc.ctc_lo(encoder_out)`); the special tokens are in
the exported `tokens.txt`. sherpa-onnx then parses them positionally:

```cpp
// sherpa-onnx/csrc/offline-recognizer-sense-voice-impl.h:37-38
// Funasr NanO does not support emotion, event, language, etc.
int32_t start = is_funasr_nano ? 0 : 4;   // skip lang/emotion/event in the transcript
...
// :60-62
r.lang    = sym_table[src.tokens[0]];
r.emotion = sym_table[src.tokens[1]];
r.event   = sym_table[src.tokens[2]];
```

That parsing was added in commit `62c4d4ab62` “Add emotion, event of SenseVoice” (2024-08-14)
and is present in the pinned 2.0.1 wheel
(`sherpa-onnx/python/csrc/offline-stream.cc:85-88` → `result.emotion`). The FunASR
llama.cpp runtime prints the same tags with `--keep-tags` (GGUF card, “Usage”).

**Streaming.** No. sherpa-onnx implements SenseVoice only as an *offline* recognizer
(`OfflineRecognizerSenseVoiceImpl`); the architecture is one forward pass over a whole
segment. Partials require an external streaming model or overlapping windows.

**CPU cost.** Measured, not vendor-claimed: **~20× realtime on 8 CPU threads at Q8**, 8.17 %
micro-CER over 184 Mandarin clips (f16/fp32 reference 7.81 %)
(`FunAudioLLM/SenseVoice/runtime/llama.cpp/BENCHMARKS.md`, table + methodology). The famous
“70 ms per 10 s audio / RTF 0.007” in the paper is **A800 GPU**, batch 1 (arXiv 2407.04051,
Table 7 caption: “benchmarked on an A800 machine”).

**Licence.** Code: MIT (`LICENSE` in the SenseVoice repo, “MIT License / Copyright (c) 2025
FunASR”; GitHub API reports `spdx_id: MIT`). Weights: the FunASR
`MODEL_LICENSE` v1.1 — free to use, copy, modify and share **provided you attribute and retain
the model names** (§2.1-2.2); it also carries a conduct clause (§4.2) that terminates the
licence. This is redistribution-permitted, but it is not OSI-licensed.

**Chinese quality.** Independent: CS-Dialogue (zh–en code-switched) gives SenseVoice-Small the
lowest MER of the four systems compared, **6.71 %** (arXiv 2502.18913, §“comparison with
pre-trained models”; Paraformer 3.70 % CER, Whisper-large-v2 15.29 % MER). Self-reported SER:
CASIA (Mandarin, acted) UA 70.0 / F1 70.3; ESD 85.5 / 81.0; IEMOCAP 70.5 / 67.9
(arXiv 2407.04051, Table 9, SenseVoice-S columns).

### 2. Fun-ASR-Nano-2512 — no emotion

800M per the model card (“Parameters: 800M”, released 2025-12-15); the checkpoint is
1,971,149,431 B, and `config.yaml` shows the composition: frozen `SenseVoiceEncoderSmall`
+ frozen **Qwen3-0.6B** LLM + a 2-layer transformer adaptor. GGUF for CPU: encoder 469 MB
f16 + Qwen3-0.6B at q8 805 MB / q5 551 MB / q4 484 MB.

Emotion: **none**. Two independent observations — the card never mentions emotion, and
sherpa-onnx's own code says so explicitly: “Funasr NanO does not support emotion, event,
language, etc.” (`offline-recognizer-sense-voice-impl.h:37-38`). sherpa-onnx support for the
checkpoint landed 2025-12-17 (commit `3290e1ce56`, “Support Fun-ASR-Nano-2512”).

Streaming: a real streaming path exists (`FunASRNanoStreamingVLLM`,
`funasr/models/fun_asr_nano/inference_vllm_streaming.py`, per the Fun-ASR README §“Streaming
SDK”) but it is **vLLM, i.e. GPU**. The llama.cpp/GGUF path is offline.

CPU cost: accuracy is published (8.30 % micro-CER, 184 Mandarin clips, built-in VAD,
`BENCHMARKS.md`), **speed is not** — the benchmark table says “LLM decode¹” and footnote 1
states “A clean RTF lands once the CLI separates model-load from compute”. Treat “fast on
CPU” as unestablished.

Licence: Apache-2.0, code and weights (card front-matter).

Chinese: self-reported AISHELL-1 1.80, AISHELL-2 2.75, Fleurs-zh 2.56, WenetSpeech
meeting 6.60 / net 6.01 (card, “Open-Source Dataset Performance”). All from the vendor; I
found no independent Fun-ASR-Nano zh benchmark.

### 3. Qwen2.5-Omni-3B — “3B” is the Thinker only, and the licence is research-only

Weights: the safetensors index reports `total_size = 11,972,343,936` with `torch_dtype
bfloat16` → **≈6.0B parameters in the shipped checkpoint** (inference: 11.97 GB ÷ 2 B).
Memory table in the card agrees the 3B variant needs 18.38 GB VRAM at 15 s video / bf16.

Emotion: **no head and no published benchmark**. The card and the technical report
(arXiv 2503.20215) mention “emotion” only as something the *Talker* can express and as
“emotional context in speech dialogues” in a qualitative claim; there is no SER table. A
prompted “what emotion is in this audio” answer is therefore **possible but unmeasured** —
not a feature I can cite.

Streaming: audio input is processed in 2 s blocks (chunked prefill, arXiv 2503.20215 §2.4),
text output is autoregressive, so partial *text* is possible in principle, but there is no
ASR streaming contract.

CPU: **≈0.11× realtime on a Raspberry Pi 5 (16 GB)** — i.e. 9.49× slower than realtime — with
English WER 12 % on that suite (ai-tier.com/stt, accessed 2026-11-20). x86 CPU numbers: none
found. A community GGUF exists (`Mungert/Qwen2.5-Omni-3B-GGUF`), but no CPU benchmark.

Licence: **Qwen RESEARCH LICENSE AGREEMENT** — “FOR NON-COMMERCIAL PURPOSES ONLY”, commercial
use requires a separate licence (`LICENSE`, §1.i and §2.a-b). Redistribution is allowed with
notice.

### 4–7. The four non-Chinese candidates

| model | what the card says | consequence |
|---|---|---|
| Voxtral Mini 3B | “state-of-the-art performance in … English, Spanish, French, Portuguese, Hindi, German, Dutch, Italian”; card metadata `language: [en, fr, de, es, it, pt, nl, hi]` | no zh; no emotion in card or paper (arXiv 2507.13264 abstract: comprehension + benchmarks, zero “emotion” mentions) |
| Canary-Qwen-2.5B | “is an English speech recognition model”; `language: [en]` | no zh; no emotion; RTFx 418 is GPU; NVIDIA states models are “optimized to run on NVIDIA GPU-accelerated systems” |
| granite-speech-3.3-2b | ASR for en/fr/de/es/pt; En→Mandarin only as *translation* | no zh ASR; no emotion mention anywhere in the card |
| kyutai stt-1b-en_fr | “English and French”; 500 ms delay + semantic VAD | no zh; no emotion; CPU number absent (L40S 64 streams @ 3× RT is GPU) |

Voxtral CPU cost is measured by third parties: 11 s clip → **70 s** total on a 4-core CPU at
Q4_K (encoder 32.7 s, prefill 30.8 s, decode 242 ms/token), i.e. **≈0.16× realtime**
(`cstr/voxtral-mini-3b-2507-GGUF` card, “Performance”); Micdrop reports “about 16.6 seconds
per sentence” on an M2 CPU (micdrop.dev, 2026-11-05). So even if it did zh, it is not a CPU
option for a conversational turn.

### 8. emotion2vec+ large as a separate SER stage

~300M (card), one file `model.pt` 1,945,xxx,xxx B (1.95 GB, fp32). Nine classes:
`angry, disgusted, fearful, happy, neutral, other, sad, surprised, unknown` (card, “supports
the following categories”). `granularity` is `utterance` or `frame`, but the classification
head is utterance-level; frame mode returns 50 Hz *embeddings*, not labels. No streaming.

Licence: HF metadata `license: other`, `license_name: model-license`, link to the FunASR
repo → the same FunASR MODEL_LICENSE as SenseVoice weights. The upstream research repo
(`ddlBoJack/emotion2vec`) has **no LICENSE file** and GitHub reports no licence for it, so the
code side is unlicensed-by-default; only the weights carry a stated licence. This asymmetry is
worth stating in any dependency review.

Quality — and this is the strongest disconfirming evidence in the whole survey: on
**naturalistic Mandarin** outpatient consultations (65 utterances, 6 annotators, κ 0.230),
emotion2vec+ reached **UA 55.4 %** and SenseVoice **61.5 %**, both with **near-zero recall
for Sad, Fear, Anger and Surprised**; 90.8 % of the two models' predictions were identical
(arXiv 2609.26054, 2026-08-24, abstract + §Results). Acted-corpus numbers (IEMOCAP, CASIA,
ESD, MELD, MSP-Podcast) are much higher — arXiv 2407.04051 Table 9 — but they do not
transfer to spontaneous speech.

No published CPU RTF. It is a 300M wav2vec2-class encoder over one segment; cost is of the
same order as SenseVoice's encoder (inference, not measurement).

### 9. Models the brief missed

- **Qwen3-ASR-0.6B / 1.7B** (Apache-2.0, GGUF published by `ggml-org`): 30 languages + 22
  Chinese dialects, **streaming and offline in one model**, and the only ≤3B ASR I found with
  *both* CPU-friendly speed and top-tier zh accuracy — Pi 5 processing factor 0.493 (0.6B)
  and 1.217 (1.7B) with English WER 4.3 % / 3.2 % (ai-tier.com/stt). **No emotion claim.**
- **GLM-ASR-Nano-2512** (1.5B, **MIT**): zh + en + Cantonese + dialects; no emotion claim;
  no CPU benchmark found.
- **LFM3-Omni-2B** (2.2B, “other” licence): omni with zh + en speech; no emotion claim.
- Searching HF for `emotion-recognition` sorted by last-modified (2026-11-20) and arXiv for
  2026 “emotion + ASR” titles produced **no new ≤3B emotion-aware ASR**. The nearest things
  are fine-tunes of Qwen2.5-Omni-3B by individuals
  (`xiaomoqingfeng/MM-Emotion-Qwen2.5-Omni-3B-SFT-…`) and 4B+ models — none with a published
  benchmark or a redistributable licence story.

## What is actually true vs marketing

1. **“SenseVoice beats state-of-the-art SER”** — true of *SenseVoice-Large* (CASIA UA 96.0),
   not of the open *Small* checkpoint (CASIA UA 70.0). The model card's SER figure mixes the
   two (arXiv 2407.04051 Table 9 is the only place both are separated). For the 234M model
   you can download, expect ~70 % UA on acted Mandarin, not ~96 %.
2. **“SenseVoice detects 7 emotions”** — the vocabulary has 10 emotion tokens; the checkpoint's
   own `emo_dict` trains **4 + unknown**. Do not expose FEARFUL/DISGUSTED/SURPRISED in a UI.
3. **“ONNX drops the emotion head”** — false. There is no head to drop: the labels are CTC
   tokens over the full vocabulary, and sherpa-onnx has parsed them since 2024-08-14.
4. **“Qwen2.5-Omni-3B is a 3B model”** — the shipped checkpoint is ≈6.0B / 12 GB bf16, and the
   weights are **research-licence, non-commercial**. Two independent reasons it is not a
   drop-in for a shipped assistant.
5. **“Voxtral Mini 3B”** — 4.68B total, and **no Chinese at all**. Emotion is not even claimed.
   On CPU it is ~6× slower than realtime on a 4-core x86 box.
6. **“Emotion via prompting at 3B”** — plausible for Qwen2.5-Omni / Voxtral / LFM3-Omni, but
   **zero published evaluations**. Treat as unmeasured guesswork, and it costs a full LLM
   decode per turn on CPU.
7. **“emotion2vec+ is universal and language-robust”** — 55.4 % UA on naturalistic Mandarin,
   near-zero recall for the negative classes. If the assistant reacts to SAD or ANGRY, the
   evidence says it will mostly miss them.
8. **“Streaming emotion-aware ASR exists”** — no. The only true-streaming model in the list
   (kyutai) has no emotion and no Chinese; the only emotion-capable ASR (SenseVoice) is
   offline.

## Observed vs inferred

Observed (read directly):
- Parameter counts, file sizes, dtypes, licence strings: HF API + `config.json` /
  `safetensors.index.json` / `LICENSE` for each repo; paper tables where named.
- SenseVoice emotion mechanism and label set: `model.py:639` and `forward()`.
- ONNX/sherpa-onnx emotion path: `export-onnx.py`, `offline-recognizer-sense-voice-impl.h`,
  `offline-stream.cc`, commit `62c4d4ab62`, `tokens.txt`.
- Fun-ASR-Nano has no emotion: sherpa-onnx source comment + absence in card.
- CPU numbers: `BENCHMARKS.md` (SenseVoice 20×, Fun-ASR CER only), CrispASR Voxtral
  timings, ai-tier Pi 5 table, micdrop M2 timing.
- Non-Chinese language lists: card metadata for all four.
- Qwen research licence text; FunASR MODEL_LICENSE text.

Inferred (my conclusion, not stated by the source):
- Qwen2.5-Omni-3B total ≈6.0B from `total_size` 11.97 GB ÷ 2 bytes at bf16.
- SenseVoice's FEARFUL/DISGUSTED/SURPRISED tokens are effectively untrained because they are
  missing from `emo_dict`; I did not run the model to confirm they are never emitted.
- emotion2vec+'s CPU cost is “of the same order as SenseVoice's encoder” — analogy, not data.

Assumed: that this assistant's speech is close-mic, short-turn, and mostly one speaker per
turn, so naturalistic multi-party SER evidence (2609.26054) is a pessimistic but relevant
bound, not a direct measurement.

## Open / conflicting

1. **No published x86-CPU RTF** for Fun-ASR-Nano, emotion2vec+, Canary-Qwen, granite-speech,
   kyutai stt-1b, or Qwen2.5-Omni-3B. The Pi 5 numbers above are ARM; the Apple numbers are
   MLX/GPU. Settling it needs a local run on the target host.
2. **Whether Qwen2.5-Omni-3B can label emotion acceptably via prompting** is unknown. Settling
   it needs a prompt-vs-reference evaluation on emotion-labelled zh audio.
3. **Whether SenseVoice ever emits FEARFUL/DISGUSTED/SURPRISED** — untested. A run over CASIA
   or MER2023 would show the confusion matrix.
4. **SenseVoice's `FunASR MODEL_LICENSE` §4.2 conduct clause** is unusual; whether it survives
   a legal review for redistribution is not something I can establish from the text alone.
5. **Segment-level vs turn-level emotion.** SenseVoice emits one label per VAD segment; nobody
   publishes how stable that label is across segments of the same speaker/turn.
6. **Conflicting SER numbers** between acted corpora (CASIA 70.0 UA) and naturalistic Mandarin
   (61.5 % UA with near-zero recall on 4 of 6 classes). Both are real; they measure different
   distributions. Any behaviour gated on emotion must be validated on the deployment audio.

## Recommendation for the decision

Evidence supports these statements; the choice belongs to `plan` / `architect`.

- **If emotion must ship with the transcript on CPU, SenseVoice-Small is the only option in
  this survey**, and it needs no new dependency: sherpa-onnx 2.0.1 already returns
  `result.emotion` / `.lang` / `.event` from an offline recognizer, at 239 MB int8 and ~20×
  realtime on 8 threads.
- **The cost is partial hypotheses.** The current streaming Zipformer
  (`mind.toml:54`) is the only piece giving incremental text; SenseVoice is offline. Keeping
  both (streaming for partials, SenseVoice on the endpoint for text + emotion) costs one extra
  encoder pass per turn, which the CPU figures above can absorb.
- **Do not design behaviour on fine emotion classes.** The naturalistic Mandarin evidence shows
  near-zero recall for SAD/FEARFUL/ANGRY. A binary “neutral vs aroused” or a confidence-gated
  reaction is defensible; a 4-way reaction policy is not, on this evidence.
- **Do not plan on arousal/valence.** No ≤3B zh+en model provides it; emotion2vec+ is
  categorical and the dimensional models found are English-only.
- **Qwen2.5-Omni-3B, Voxtral Mini, Canary-Qwen, granite-speech and kyutai stt-1b are out on
  requirements, not on taste**: three have no Chinese, one is non-commercial, and all are
  slower than realtime on CPU.
