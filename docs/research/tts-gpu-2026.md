# Replacing Kokoro-82M on an 8 GB NVIDIA GPU (English, commercial weights)

Verified 2026-11-18. Local facts read from this repo: `sherpa-onnx>=2.0.1` ([pyproject.toml:8](../../pyproject.toml)),
model `kokoro-multi-lang-v1_0` ([mind.toml:36](../../mind.toml)); `nvidia-smi` reports driver 620.70.06,
CUDA UMD 13.5, GPU 0 (4060 Ti) **5270 MiB of 8188 MiB already in use**, GPU 1 (2070) 6 MiB.

## Question

Which commercial-licence open TTS model gives the most natural English on an 8 GB GPU, and what does
adopting it cost in this stack (`sherpa-onnx` 2.0.1, CPU-only wheel)?

## Q1. The field

| Model | Weights licence | Params | Weights on disk | Published speed (GPU) | Incremental output |
|---|---|---|---|---|---|
| Kokoro-82M | Apache-2.0 | 82 M | 0.36 GB | CPU RTF 0.25 here | per sentence |
| GPT-SoVITS v2ProPlus | MIT (code + weights) | n/e | n/e | **RTF 0.028 on 4060 Ti**, 0.014 on 4090 | `streaming_mode` 1–3 |
| CosyVoice2-0.5B | Apache-2.0 | 0.5 B | 4.85 GB | "150 ms" bi-streaming claim | true bi-streaming |
| IndexTTS-2 / 2.5 | bilibili licence | 0.8 B (2.5) | 5.88 GB | **RTF 0.207 bf16 on 4090** | none |
| Dia-1.6B | Apache-2.0 | 1.6 B | 6.44 GB | **1.5–2.2× realtime, ~4.4 GB VRAM** (4090) | none |
| Orpheus-3B | Apache-2.0 (gated) | 3 B | 15.1 GB fp32 shards | "~200 ms" claim | token streaming |
| CSM-1B | Apache-2.0, **needs Llama-3.2-1B** | 1 B | 6.2 GB | n/e | frame streaming |
| Fish S2 Pro | Fish Audio Community Licence | 4 B | 11.0 GB | n/e | n/e |
| KittenTTS-2 | Stellon Labs Community Licence | 1.7 B | 8.0 GB | n/e | n/e |
| KittenTTS 0.8 | Apache-2.0 | ~15 M | ~0.1 GB | CPU realtime claim | no |
| StyleTTS2 | MIT code; ckpt licence unstated | ~ n/e | n/e | n/e | no |
| Piper | MIT voices; GPL-3.0 tool | VITS | ~20–60 MB/voice | CPU realtime | sentence chunks |

Sources: [GPT-SoVITS README](https://github.com/RVC-Boss/GPT-SoVITS) (RTF line), [api_v2.py](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/api_v2.py)
(`streaming_mode`, 32 kHz), [CosyVoice README](https://github.com/FunAudioLLM/CosyVoice), [cosyvoice2.yaml](https://github.com/FunAudioLLM/CosyVoice/blob/main/examples/libritts/cosyvoice2/conf/cosyvoice2.yaml)
(`sample_rate: 24000`), [IndexTTS README](https://github.com/index-tts/index-tts) (RTF + CV3-Eval tables),
[IndexTTS-2 LICENSE](https://huggingface.co/IndexTeam/IndexTTS-2/blob/main/LICENSE.txt), [Dia README](https://github.com/nari-labs/dia),
[Orpheus README](https://github.com/canopyai/Orpheus-TTS), [CSM README](https://github.com/sesameailabs/csm),
[fish-speech LICENSE](https://github.com/fishaudio/fish-speech/blob/main/LICENSE), [KittenTTS-2 card](https://huggingface.co/KittenML/kitten-tts-2),
[Kokoro card](https://huggingface.co/hexgrad/Kokoro-82M). Sizes from the HF tree API. VRAM is published only for Dia.

**Licence exclusions.** Also excluded, beyond XTTS-v2 and F5-TTS: Spark-TTS-0.5B (`license:cc-by-nc-sa-4.0`),
fish-speech-1.5 and S1-mini (CC-BY-NC-SA-4.0). Conditional: Fish S2 Pro (free only under USD 500k revenue,
no hosted service), KittenTTS-2 (under USD 1M, registration, "Powered by KittenML"), CSM and Orpheus (the
Llama-3.2 base carries the Llama 3.2 Community Licence; both repos are gated).

## Q2. Head-to-head listening tests — yes, one, and it does not favour the swap

TTS Arena V2 ([leaderboard](https://tts-agi-tts-arena-v2.hf.space/leaderboard), data read from
`/api/leaderboard`) is a live blind A/B arena: anonymous pair, "which sounds more human", Bradley-Terry/Elo
fit, ± uncertainty, suspended entries for vote manipulation. English-capable rows read today:

| Model | Elo | ± | Votes |
|---|---|---|---|
| Kokoro v1.0 | **1477** | 19 | 1850 |
| CosyVoice 2.0 | 1380 | 41 | 426 |
| StyleTTS 2 | 1370 | 49 | 163 |
| Spark TTS | 1256 | 67 | 154 |
| MiniMax Speech 02 HD (closed) | 1585 | 19 | 2049 |
| Aurora (stealth, closed) | 1694 | 42 | 380 |

Observed: on this arena Kokoro outranks CosyVoice2 by 97 Elo, StyleTTS2 by 107, Spark by 221. GPT-SoVITS,
Orpheus, CSM, Dia, IndexTTS and KittenTTS have **no entry**, so nothing published compares them to Kokoro.
IndexTTS's own table is WER/speaker-similarity on CV3-Eval, not naturalness. A TTSDS2 benchmark exists
([arXiv 2506.19441](https://arxiv.org/html/2506.19441v1)) but I did not extract per-model scores.

## Q3. GPU enablement of the current stack

Prebuilt CUDA wheels exist — the "compile with `-DSHERPA_ONNX_ENABLE_GPU=ON`" message means the PyPI
wheel is the CPU build, not that no GPU build exists. Index: <https://k2-fsa.github.io/sherpa/onnx/cuda.html>.
For 2.0.1, Linux x86_64, cp37–cp315: `sherpa-onnx==2.0.1+cuda12.cudnn9.onnxruntime1.28.2` and
`…+cuda13.cudnn9.onnxruntime1.28.2`; plus `+cuda` (CUDA 11.8/cuDNN 8) and Windows x64 variants. Install:
`pip install sherpa-onnx==2.0.1+cuda12.cudnn9 -f https://k2-fsa.github.io/sherpa/onnx/cuda.html`
([install docs](https://k2-fsa.github.io/sherpa/onnx/python/install.html)). Pass `provider="cuda"`; it always
uses GPU 0, so select with `CUDA_VISIBLE_DEVICES` — relevant here, since GPU 0 already holds 5.2 GB.

From source: `-DSHERPA_ONNX_ENABLE_GPU=ON` builds against ONNX Runtime GPU. ORT 1.28 needs CUDA 12.8+cuDNN 9
or CUDA 13.0+cuDNN 9, and the cuDNN major must match
([ORT CUDA EP](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html)). Driver
620.70.06 with UMD 13.5 satisfies CUDA 13.x (≥580 required; 13.5 features need R620)
([CUDA 13.5 notes](https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/index.html)). **Inference:** the
wheel bundles ORT but not the CUDA/cuDNN runtime.

The stack's TTS backends are `vits, matcha, kokoro, zipvoice, kitten, pocket, supertonic`
([offline-tts-model-config.cc](https://github.com/k2-fsa/sherpa-onnx/blob/master/sherpa-onnx/csrc/offline-tts-model-config.cc)).
**CosyVoice, GPT-SoVITS, Orpheus, Dia, IndexTTS and Fish cannot run inside sherpa-onnx**, so a GPU wheel alone
does not buy you a better voice — only ZipVoice, KittenTTS-2 and Supertonic are new options there.

## Q4. PyTorch path

| Model | Entry point | Download | Rate | Sentence streaming |
|---|---|---|---|---|
| GPT-SoVITS | repo + `api_v2.py` HTTP | n/e | 32 kHz | yes, `streaming_mode` 1–3 |
| CosyVoice2 | repo (`pip install -r`), conda in docs | 4.85 GB | 24 kHz | yes, `stream=True` |
| IndexTTS-2.5 | repo, `uv`/conda | 5.88 GB | 24 kHz | no |
| Orpheus | `pip install orpheus-speech`, vLLM server | 15.1 GB fp32 | 24 kHz (SNAC) | yes, token-level |
| CSM | HF `transformers` ≥4.52.1 + gated Llama | 6.2 GB + 2.5 GB | 24 kHz (Mimi) | frame-level |
| Dia | repo | 6.44 GB | not established | no |

GIL: run TTS in a separate process behind the existing audio socket. Every one of these keeps a Python loop
around the decoder, and Orpheus/Dia already assume a server process. **Inference**, not measured here.

## Q5. Kokoro vs the best, on evidence

On the only blind-preference data available, Kokoro sits ~100 Elo above the open models people usually
recommend as upgrades, and ~108 below a closed mid-tier (MiniMax) — roughly a 65/35 loss rate. So the
"replace Kokoro to sound human" premise is **not supported for CosyVoice2, StyleTTS2 or Spark**. What is
documented as worse in this project is not the voice but the 2.0.1 frontend dropping OOV words and numbers
([issue #4139](https://github.com/k2-fsa/sherpa-onnx/issues/4139), confirmed in `kokoro-naturalness-2026.md`).

## Ranked shortlist

1. **GPT-SoVITS v2ProPlus** — MIT code and weights, RTF 0.028 measured by its authors on your exact GPU,
   32 kHz, chunked streaming. Needs a reference clip; quality unmeasured against Kokoro.
2. **IndexTTS-2.5** — 0.8 B, 24 kHz, permissive-ish bilibili licence, RTF 0.207 on a 4090.
3. **Orpheus-3B** — best-documented latency (~200 ms) and emotion tags, but 3 B on a GPU with 5.2 GB taken
   is marginal, gated, and Llama-3.2 terms attach.
4. **Dia-1.6B** — Apache-2.0, 4.4 GB, faster than realtime, but tuned for dialogue.
5. **ZipVoice in sherpa-onnx** — stays in-stack (Apache-2.0, ONNX, already supported); no evidence on quality.
6. **Kokoro + lexicon fix** — the cheapest option that the published evidence actually supports.

Do not adopt: Spark-TTS, fish-speech-1.5/S1-mini (non-commercial weights).
