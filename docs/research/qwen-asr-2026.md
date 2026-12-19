# Qwen ASR for the zh–en streaming pipeline (December 2026)

Checked 2026-12-19. Baseline: local sherpa-onnx streaming Zipformer zh–en with
partials feeding endpoint and barge-in; endpoint = 1200 ms silence AND 300 ms
stable transcript; target x86_64 CPU-only, dev box has RTX 4060 Ti 8 GB and RTX
2070 8 GB. Observation = read in the cited page; vendor claim = vendor says it,
not reproduced; inference = mine.

## Correction to the previous note

The previous report said Qwen realtime partials were unsupported, citing the
`qwen3-asr-flash-realtime` capability table ("Partial mode: Not supported"). That
row is still on the model page [10], but the WebSocket guide updated 2026-12-18
documents `conversation.item.input_audio_transcription.text` interim events and
a VAD/manual interaction [6][7]. Correct reading: the **file/HTTP** model has no
streaming input and no interim hypotheses; the **realtime WebSocket** model does.
The capability row is stale or refers to a different `partial` flag. Flagging the
conflict rather than hiding it.

## 1. Hosted Qwen3-ASR-Flash

| Item | Value | Source |
|---|---|---|
| Model IDs | `qwen3-asr-flash` (sync), `qwen3-asr-flash-filetrans` (async), `qwen3-asr-flash-realtime` (WebSocket) | [5][6][10] |
| OpenAI-compatible | Yes for `qwen3-asr-flash`: `POST /compatible-mode/v1/chat/completions`, audio as `input_audio` URL or base64 data URI. **US region does not support OpenAI-compatible mode.** | [5] |
| Endpoints | SG `https://{WorkspaceId}.ap-southeast-1.maas.aliyuncs.com/...`; US `us-east-1`; CN `cn-beijing`; realtime `wss://.../api-ws/v1/realtime` | [5][6] |
| Regions serving realtime | Singapore and China (Beijing) only | [7] |
| Regions serving file ASR | Singapore, US (Virginia), China (Beijing) | [5][9] |
| Auth | Alibaba Cloud Model Studio account + region API key, `Authorization: Bearer`, workspace ID in URL; pay-as-you-go key prefix `sk-` | [5][11] |
| Audio input | File: public URL or base64 data URI; local absolute path only through the DashScope SDK. Up to 5 min, 10 MB. Realtime: base64 PCM/Opus over WebSocket, unlimited | [5][7] |
| Input streaming | File: no. `stream:true` streams **output** after the file is uploaded. Realtime: yes | [5][6] |
| Interim results | Realtime: yes, `.text` interim and `.completed` final. File: no | [6] |
| Price, SG | File $0.000035/s = $0.126/hr = $0.0021/min. Realtime $0.00009/s = $0.324/hr = $0.0054/min | [9] |
| Price, CN | File $0.000032/s; realtime $0.000047/s | [9] |
| Per token | Not token-billed; audio usage is 25 tokens/s, output not billed. Derived: $1.40/1M audio tokens (file), $3.60/1M (realtime) | [5][9] |
| 2 s utterance | $0.00007 file; $0.00018 realtime SG; $0.000094 realtime CN | arithmetic |

## 2. Open-weight checkpoints

| Model | Params (HF) | Licence | zh+en CS documented | Mode | Engines | Measured speed | Partials |
|---|---|---|---|---|---|---|---|
| Qwen3-ASR-0.6B | 0.94B | Apache-2.0 | **Not documented** | Offline + streaming | vLLM (official), transformers, SGLang, llama.cpp/GGUF, Ollama community | RTF 0.0094 at conc 1, TTFT 92 ms avg (vendor paper, GPU unspecified); HF RTFx 166 | Yes (vLLM streaming) |
| Qwen3-ASR-1.7B | 2.35B | Apache-2.0 | **Not documented** | Offline + streaming | vLLM, transformers, SGLang, llama.cpp/GGUF | RTF 0.0148 at conc 1, TTFT 102 ms avg (paper); HF RTFx 148; Coval hosted TTFT 766 ms, TTFS 37 ms | Yes |
| Qwen3-ForcedAligner-0.6B | 0.6B | Apache-2.0 | Code-switched alignment supported | NAR | PyTorch only | not measured | No |
| Qwen3-Omni-30B-A3B | 35.26B (3B active) | Apache-2.0 | Not documented | Streaming text+audio | vLLM, transformers | TTFT 211.5 ms median on Ascend NPU | Text tokens stream |
| Qwen2.5-Omni-3B | 5.54B | Qwen Research (non-commercial) | Not documented | Streaming | transformers; SGLang-Omni | not measured | Yes |
| Qwen2.5-Omni-7B | 10.7B | Apache-2.0 | Not documented | Streaming | transformers, vLLM | not measured | Yes |

Caveats, stated plainly: the paper's RTF/TTFT is "a single typical compute
resource", not CPU and not an 8 GB card [3]. No CPU RTF and no RTX 4060 Ti/2070
measurement was found — **unmeasured**. By parameter size the 0.6B (~1.9 GB BF16)
and 1.7B (~4.7 GB BF16) fit 8 GB; that is arithmetic, not a measurement.
Streaming in the official example uses `chunk_size_sec=2.0` and steps of
500–4000 ms, so partial cadence is chunk-bound, not 100 ms [4].

## 3. Endpointing / turn-end

- `qwen3-asr-flash-realtime`: server VAD only — `session.turn_detection =
  {type:"server_vad", threshold, silence_duration_ms}`, default 800 ms, 400 ms
  recommended for conversation; `speech_started`/`speech_stopped` events; or
  manual `input_audio_buffer.commit` [6][7]. No semantic VAD is documented for
  the ASR model.
- Qwen-Omni-Realtime: `turn_detection.type` supports `server_vad`,
  `semantic_vad`, and `semantic_vad_ec` (Qwen3.8/3.5 Omni series) [8]. Semantic
  endpointing therefore exists in the Omni API, not in the ASR-only API.
- Open weights: no endpoint/turn event. The model returns text; the client must
  run VAD/silence itself [1][2].

## 4. Qwen3-Omni

Smallest Qwen3-Omni release is 30B-A3B (Instruct, Thinking, Captioner); there is
no smaller Qwen3-Omni [12]. Official BF16 minimum is 68.74 GB (Thinking) and
78.85 GB (Instruct) for 15 s video with FlashAttention-2 [12]. No official
int8/int4 figures. Arithmetic from 35.26B parameters: ~35 GB int8, ~18 GB int4
for weights alone, plus audio encoder and KV — **does not fit 8 GB**. Inference,
not measurement.

Latency: 211.5 ms median TTFT measured on an Ascend NPU serving benchmark [16];
234 ms theoretical end-to-end first-packet latency in the paper (cold start)
[13]. These are server-class numbers.

ASR-only path: yes in principle — text output with the prompt "Transcribe the
audio into text." and `modalities:["text"]` or the Thinking model [12][13]. On an
8 GB card, no: the weights do not fit. A 1–2 s turn is plausible only on hosted
Omni (or ≥24 GB GPU at int4), not on the target hardware.

## 5. Reachability and cost

Reachable from outside China through Alibaba Cloud International (Singapore)
with a self-serve Model Studio API key; no enterprise contract is required by the
documented signup path [5][11]. Whether international signup needs extra
real-name or payment verification was not verified. The US region serves file ASR
but not the OpenAI-compatible route; realtime is SG/CN only [5][7].

2 s utterance, list prices:

| Path | 2 s cost | Per hour |
|---|---|---|
| Local sherpa-onnx | $0 marginal | hardware/electricity only |
| Qwen3-ASR-Flash file | $0.00007 | $0.126 |
| Qwen3-ASR-Flash realtime SG | $0.00018 | $0.324 |
| Deepgram Nova-3 multilingual | $0.00019 | $0.35 |
| Qwen Paraformer realtime (CN only) | $0.00007 | $0.126 |

## Bottom line

Qwen3-ASR open weights are the only Qwen path that fits the deployment shape:
1.7B/0.6B, Apache-2.0, real streaming with partials through vLLM or SGLang, and
small enough for an 8 GB card. The hosted realtime API is cheapest of the hosted
options and does expose interim results plus a silence VAD, but only in
Singapore/China, and its endpointing is acoustic, not semantic.

What is missing for this pipeline: no Qwen document claims intra-sentence zh–en
code-switching for the ASR model (only the forced aligner mentions code-switched
input), and there is no measured CPU or 8 GB-GPU RTF. The 2 s cost is irrelevant
next to the LLM/TTS; the real cost is the unmeasured zh–en accuracy and the
chunk-bound partial cadence. Qwen3-Omni is not an 8 GB option at 30B.

## Sources (read 2026-12-19)

1. https://huggingface.co/Qwen/Qwen3-ASR-0.6B
2. https://huggingface.co/Qwen/Qwen3-ASR-1.7B
3. https://arxiv.org/html/2601.21337v1 (Qwen3-ASR Technical Report)
4. https://github.com/QwenLM/Qwen3-ASR/blob/main/examples/example_qwen3_asr_vllm_streaming.py
5. https://www.alibabacloud.com/help/en/model-studio/qwen-asr-api-reference
6. https://www.alibabacloud.com/help/en/model-studio/qwen-asr-realtime-interaction-process
7. https://www.alibabacloud.com/help/en/model-studio/real-time-speech-recognition-user-guide
8. https://www.alibabacloud.com/help/en/model-studio/client-events
9. https://www.alibabacloud.com/help/en/model-studio/model-pricing
10. https://www.alibabacloud.com/help/en/model-studio/qwen3-asr-flash-realtime
11. https://www.alibabacloud.com/help/en/model-studio/get-api-key
12. https://huggingface.co/Qwen/Qwen3-Omni-30B-A3B-Instruct
13. https://arxiv.org/html/2509.17765v1 (Qwen3-Omni Technical Report)
14. https://huggingface.co/Qwen/Qwen2.5-Omni-3B
15. https://huggingface.co/Qwen/Qwen2.5-Omni-7B
16. https://docs.vllm.ai/projects/ascend/zh-cn/v0.18.0/tutorials/models/Qwen3-Omni-30B-A3B-Thinking.html
17. https://benchmarks.coval.ai/models/nova-3 and https://benchmarks.coval.ai/benchmarks/time-to-final-segment
18. https://github.com/sgl-project/sglang-omni/blob/main/docs/cookbook/qwen3_asr.md
19. https://github.com/shershah1024/qwen3-asr-llamacpp
20. https://ollama.com/frozenlab/qwen3-asr
21. https://deepgram.com/pricing
