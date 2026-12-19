# Hosted speech-to-text for a zh–en code-switching voice assistant (December 2026)

Checked 2026-12-19. Repo baseline: local sherpa-onnx streaming zh–en Zipformer
with partial hypotheses, endpoint = 1200 ms silence AND 300 ms stable transcript
(`docs/research/voice-agent-cpu-zh-en.md`; `docs/README.md`, constraint 8: voice
end-to-end 1.2–2.0 s). The endpoint and barge-in logic consume partials, so a
candidate must expose interim results or an equivalent end-of-utterance signal.

Observation = read in the cited page. Vendor claim = the vendor says it and I
did not reproduce it. Inference = mine. Prices are list prices on the date read,
USD unless marked; taxes and volume discounts excluded.

## Finding

Every large vendor now sells streaming zh+en ASR, and five document
intra-sentence code-switching (Deepgram, Speechmatics, AssemblyAI, ElevenLabs,
Gemini Transcribe Live), not merely per-utterance language ID. But only some
expose a usable semantic end-of-turn event, and the independent latency evidence
is narrow: Coval measures server-side time-to-final-segment of 57–215 ms for the
fastest five, while Google Chirp 3 and OpenAI's realtime Whisper sit at 567–687 ms.
No source I read measures these APIs on the user's actual zh–en assistant speech.
Full speech-to-speech audio LLMs are independently measured at 1.0–2.2 s
end-of-speech to first audio, i.e. at or above the budget floor, with one
vendor-claimed 0.39 s.

## Table

Interim = partial results while audio streams. CS = intra-sentence zh–en
code-switching documented. TTFS = Coval's independent median time from
end-of-speech to final segment, 30-day window ending 2026-12-19 (ms; blank = not
measured by Coval). Price = list per hour of audio, with the 2 s utterance cost
in parentheses. Retention is the documented default, not a negotiated term.

| Provider / model | Interim | zh+en CS documented | TTFS (ms) | List price/hr (2 s) | Retention / access |
|---|---|---|---|---|---|
| OpenAI `gpt-live-transcribe` (Realtime, `/v1/realtime?intent=transcription`) | Yes, deltas | **No** — `languages` hint only; no switch claim | — | $1.02 ($0.00057) [1] | No training; 30-day abuse logs; ZDR by approval [4]; global |
| OpenAI `gpt-4o-transcribe` / `-mini` / `whisper-1` | **No** — file only | No | — | $0.36 / $0.18 / $0.36 ($0.0002 / $0.0001 / $0.0002) [1] | `/v1/audio/transcriptions`: no abuse-log retention [4]; global |
| OpenAI `gpt-realtime-2.1` (speech-to-speech) | Input transcription only | No claim | — | token-priced; measured $0.078/min ≈ $4.7/hr ($0.0026) [47] | As above; `/v1/realtime` 30-day logs [4] |
| Google Cloud STT v2 `chirp_3` (StreamingRecognize) | Yes (`interim_results`) | **No** — infers the *most prevalent* language; no switch claim | 687 [45] | $0.96 ($0.00053) [5] | No audio/transcript logging by default; opt-in discount [8]; regional endpoints |
| Google `gemini-transcribe-live-1` (Live API) | Yes (interim + final) | **Yes** — 88 languages, `cmn-Hans-CN`, "supports multilingual audio and code-switching" | not listed; 3.5 predecessor 306 [45] | $0.38 blended ($0.00021) [11] | Paid tier not used for training [12]; 10-min session cap [11] |
| Google `gemini-live-1` (speech-to-speech) | Input/output transcripts | 70+ languages; no CS claim | — | $0.005/min audio in + $0.018/min audio out [12] | Paid tier not used for training [12]; global |
| Azure Speech, real-time + continuous LID (`en-US`,`zh-CN`) | Yes (`Recognizing` events) | **No** — docs: continuous LID "doesn't support changing languages within the same sentence" | — | $1.00 + $0.30 LID ($0.00072) [14] | No verified retention page in this pass; regional resources |
| Azure Transcribe Streaming `azure-transcribe-streaming` (preview) | Yes (intermediate + final) | **Not documented** — continuous multilingual, locale hints only | — | Preview price not confirmed; Azure lists LLM Speech as sharing Fast Transcription's meter, $0.36/hr [14] | Preview, no SLA [16]; regional |
| Deepgram Nova-3 `language=multi` | Yes | **Yes** — code-switching, 55 languages, word-level language labels, `zh-CN` | 81 [45] | $0.35 ($0.00019) [17] | Training opt-out per request; vague retention [21]; EU endpoint/self-host [17] |
| Deepgram Flux `flux-general-multi` v1.5 | Yes (`TurnInfo`, EagerEOT) | **Yes** — "handles code-switching natively"; Mandarin in v1.5 | 101 [45] | $0.47 ($0.00026) [17] | As above; model-native EOT ~260 ms (vendor) [18] |
| AssemblyAI `assemblyai-stt-3-7-realtime-agent` | Yes (~1/s on Realtime; Agent model tuned) | **Yes** — 32 languages incl. Mandarin, "native code switching" | 57 [45] | $0.45 ($0.00025) [22] | Zero audio/transcript retention if training opt-out [25]; EU at same price [22] |
| Speechmatics Realtime `melia-1` | Yes (word-level partials) | **Yes** — mid-sentence; `cmn_en` bilingual pack; switch-point F1 0.928 zh (vendor) | — | $0.40 ($0.00022) [26] | Realtime not stored if not opted in; EU/US/AUS [26] |
| Speechmatics Agent STT `linden-1` | Yes | **No** — no CS in realtime table; turn detection only | 215 [45] | $0.30 ($0.00017) [26] | As above |
| ElevenLabs `scribe_v3_live` | Yes (partials + committed) | **Yes** — multilingual mode follows mid-sentence switches; Mandarin `zho` | 73 [45] | $0.22 ($0.00012) [31] | BAA/EU residency; zero-retention not verified in this pass |
| Gladia `solaria-1` realtime | Yes (`receive_partial_transcripts`) | **Per-utterance only** — docs: switch "between turns", detection per utterance | 358 [45] | €0.43 (€0.00024) [34] | Training opt-in **by default** on self-serve; zero retention only on Pro [34] |
| Gladia `solaria-3` realtime | Yes | No — 29 languages; live uses Solaria-1 for CS [35] | 109 [45] | €0.35 (€0.00019) [34] | As above |
| Mistral `voxtral-mini-transcribe-realtime-3-0` | Yes (partials + eager end) | **No claim** — 45 languages; Chinese listed for file/TTS, not itemised for realtime | — | $0.48 ($0.00027) [38][39] | EU company, regional endpoints (+10%); retention not verified |
| Qwen `qwen3-asr-flash-realtime` | **No** — "Partial mode: Not supported" | No claim; auto language ID | — | $0.32 ($0.00018) [42][43] | Singapore/US/EU/CN endpoints; retention not verified |
| Qwen `paraformer-realtime-v2` | Yes (Paraformer streaming) | No claim | — | $0.126 ($0.00007), **China region only** [43] | China only |
| Groq `whisper-large-v3-turbo` | **No** — file/segment API | No | — | $0.04 ($0.00002) [44] | GroqCloud global |
| iFlytek online ASR | not established | not established | — | no public self-serve price found [51] | Global portal exists; account required |
| Fireworks Whisper | **No** — file API | No | — | no current audio rate on pricing page [52] | Global |

## Answers

**1. Which document intra-sentence zh–en code-switching?**
Deepgram (Nova-3 multi and Flux multi; `zh-CN` in the language list [19][20]),
Speechmatics (Melia realtime; `cmn_en` bilingual pack [27][29][30]), AssemblyAI
(STT-3.7 realtime, 32 languages incl. Mandarin, "native code switching" [23]),
ElevenLabs (Scribe v3 Live "multilingual mode … follows switches in the middle of
a sentence" [33]), and Gemini Transcribe Live 1 (88 languages incl.
`cmn-Hans-CN`, "supports multilingual audio and code-switching" [10][11]).
Not documented: OpenAI (hints only), Azure (continuous LID explicitly excludes
same-sentence switches [15]; preview streaming model does not claim it), Google
Chirp 3 (dominant-language inference [6]), Mistral, Qwen, Groq. Gladia is
explicitly per-utterance, not intra-sentence [35].

**2. Measured end-of-speech to final transcript.**
Independent: Coval runs fixed public audio daily and defines TTFS = final
timestamp − end-of-speech timestamp [45]. 30-day medians (2026-12-19): AssemblyAI
Agent 57 ms, ElevenLabs Scribe v3 Live 73 ms, Deepgram Nova-3 81 ms, Deepgram
Flux 95 ms (multilingual 101 ms), Gladia Solaria-3 109 ms, Speechmatics Linden
215 ms, Gemini 3.5 Transcribe Live 306 ms, Gladia Solaria-1 358 ms, OpenAI GPT
Realtime Whisper 567 ms, Chirp 3 687 ms. These are server-side on Coval's audio,
not the user's zh–en speech. Vendor claims: AssemblyAI 86 ms final after speech
end (47 ms on Cekura's set) [23]; Deepgram ~260 ms end-of-turn [18].

**3. Semantic end-of-utterance, not fixed silence.**
Yes, exposed as an event by: OpenAI `semantic_vad` (speech-to-speech sessions
only; the transcription models `gpt-live-transcribe`/`gpt-realtime-whisper`
require `turn_detection: null` and manual commit) [2][3]; Deepgram Flux
`EndOfTurn`/`EagerEndOfTurn` [18]; AssemblyAI content-aware endpointing with
entity-aware hold-open [23]; ElevenLabs `turn_prediction` committing at
p ≥ 0.9 [32]; Mistral realtime turn detection with eager end [40]. Speechmatics
ships semantic turn detection as an implementation guide, not a default event
[28]. Google (`endpointing_sensitivity`), Azure (segmentation silence) and Gladia
(`endpointing`) are silence thresholds [6][16][37]. Latency is not comparable:
OpenAI's semantic VAD measured p50 3.8 s to turn end at default eagerness and
1.7 s at high, versus 0.3 s for 500 ms server VAD (independent, 180 turns) [47];
Deepgram claims ~260 ms [18]; ElevenLabs and Mistral publish no figure.

**4. Cost of a 2 s utterance, cheapest to most expensive** (streaming-capable
unless marked; per-second/minute billing):
ElevenLabs $0.00012 · AssemblyAI Realtime $0.00017 · Gemini Live 1 audio-in
$0.00017 · Qwen realtime $0.00018 · Deepgram Nova-3 $0.00019 · Gladia Solaria-3
€0.00019 · Speechmatics Melia $0.00022 · Gladia Solaria-1 €0.00024 · AssemblyAI
Agent $0.00025 · Deepgram Flux multi $0.00026 · Mistral $0.00027 · Google Chirp 3
$0.00053 · Azure $0.00056 (with LID $0.00072) · OpenAI gpt-live-transcribe
$0.00057 · OpenAI gpt-realtime ≈ $0.0026. File-only baselines: Groq $0.00002,
OpenAI mini $0.0001. Session-billed products (AssemblyAI streaming, Gemini Live)
make the 2 s figure meaningless for a month: the open socket/second is what
bills.

**5. Audio LLM doing transcription + turn-taking in one call.**
Published measurements exist, and they are near or above the budget, not below:
Cekura (2026-12-18, real calls) measures GPT Realtime 2.1 at 2.16 s typical reply
[48]; Apptycoons (180 turns) measures gpt-realtime-2.1 at 1.0 s p50 with 500 ms
server VAD but 4.5 s with default semantic VAD [47]. For Gemini Live I found no
independently measured voice-to-voice figure I could read; Google's own claim is
0.39 s time-to-first-audio for Gemini 4 Live, reported as vendor-measured, not
independently repeated [50]. None of these is a transcript-latency measurement,
and none covers zh–en.

## Observed vs inferred

Observed: all prices, feature flags, language lists and retention statements
above. Observed: Coval's TTFS values and definition, Cekura's and Apptycoons'
measured turn latencies. Inferred: that a 57–215 ms server-side TTFS leaves room
for WAN RTT plus LLM plus TTS inside 1.2–2.0 s; that per-turn hosted cost is
negligible relative to the LLM/TTS at this usage. Not established: any hosted
model's accuracy on this user's zh–en speech; whether Azure Transcribe Streaming
switches inside a sentence; Mistral realtime Chinese coverage; iFlytek and
Fireworks current audio pricing.

## Open / conflicting

- Azure's own documentation is split: standard continuous LID forbids
  same-sentence switching [15], while the preview `azure-transcribe-streaming`
  "always processes audio continuously across languages" without saying whether
  a single sentence may switch [16]. Only a test on zh–en audio settles it.
- OpenAI's `languages` list accepts `zh-cn`/`cmn` and `en` in one session [2],
  but no page claims intra-sentence switching; the per-item `languages` output of
  `gpt-transcribe` is utterance-level detection [2].
- Deepgram and AssemblyAI default to training on customer content unless opted
  out [21][25]; Gladia self-serve is opt-in by default [34]. Real-time privacy is
  a config switch, not a property of the API.
- Coval's fastest rows are English-centric public audio; its WER set has no
  zh–en code-switch condition. Speechmatics' zh switch-point F1 (0.928) is a
  vendor benchmark on its own set, not comparable to Coval.

## What a hosted option would and would not fix

Would fix: no local model or CPU budget; several vendors expose partials plus a
semantic end-of-turn event (Flux, AssemblyAI Agent, Scribe v3 Live, Mistral),
which the current endpoint logic could consume; and server-side finalization is
57–215 ms for the fastest five, i.e. not the bottleneck.

Would not fix: the WAN round trip is added to every partial and every final,
where local sherpa finalizes on-host with no network; OpenAI's realtime
transcription has no VAD at all, so the local endpoint logic would still be
needed; and no source establishes better zh–en accuracy than the local model on
this speaker, only vendor benchmarks and English-centric independent sets.

Costs named plainly: audio leaves the machine; default training/retention varies
from none (Google, opted-out AssemblyAI/Speechmatics) to opt-out required
(OpenAI 30-day abuse logs, Deepgram, AssemblyAI) to opt-in by default (Gladia
self-serve); per-turn cash is fractions of a cent, but always-on sessions bill
continuously (Gemini Live ~$0.005/min in + $0.018/min out; AssemblyAI per open
socket), and full speech-to-speech measured 1.0–2.2 s per turn is at or over the
1.2 s floor.

## Sources (all read 2026-12-19)

1. OpenAI API pricing — https://developers.openai.com/api/docs/pricing
2. OpenAI realtime transcription — https://developers.openai.com/api/docs/guides/realtime-transcription
3. OpenAI VAD — https://developers.openai.com/api/docs/guides/realtime-vad
4. OpenAI data controls — https://developers.openai.com/api/docs/guides/your-data
5. Google STT pricing — https://cloud.google.com/speech-to-text/pricing
6. Google Chirp 3 — https://docs.cloud.google.com/speech-to-text/v2/docs/chirp_3-model
7. Google STT languages — https://docs.cloud.google.com/speech-to-text/docs/speech-to-text-supported-languages
8. Google STT data logging — https://docs.cloud.google.com/speech-to-text/docs/data-logging
9. Gemini Live overview — https://ai.google.dev/gemini-api/docs/live
10. Gemini live transcription — https://ai.google.dev/gemini-api/docs/live-api/live-transcribe
11. Gemini Transcribe Live 1 — https://ai.google.dev/gemini-api/docs/models/gemini-transcribe-live-1
12. Gemini pricing — https://ai.google.dev/gemini-api/docs/pricing
13. Gemini Live capabilities — https://ai.google.dev/gemini-api/docs/live-api/capabilities
14. Azure Retail Prices API, service `Foundry Tools`, product `Azure Speech`, eastus: `S1 Speech To Text` $1.00/hr, `S1 Speech to Text Enhanced Feature Audio` $0.30/hr; https://prices.azure.com/api/retail/prices
15. Azure language identification — https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-identification
16. Azure Transcribe Streaming — https://learn.microsoft.com/en-us/azure/ai-services/speech-service/azure-transcribe-streaming-speech-sdk
17. Deepgram pricing — https://deepgram.com/pricing
18. Deepgram Flux quickstart — https://developers.deepgram.com/docs/flux/quickstart
19. Deepgram multilingual code-switching — https://developers.deepgram.com/docs/multilingual-code-switching
20. Deepgram models & languages — https://developers.deepgram.com/docs/models-languages-overview
21. Deepgram privacy policy — https://deepgram.com/privacy
22. AssemblyAI pricing — https://www.assemblyai.com/pricing
23. AssemblyAI models — https://www.assemblyai.com/llms/models.md
24. AssemblyAI streaming quickstart — https://www.assemblyai.com/docs/streaming/getting-started/transcribe-streaming-audio.md
25. AssemblyAI data retention — https://www.assemblyai.com/docs/faq/data-retention.md
26. Speechmatics pricing — https://www.speechmatics.com/pricing
27. Speechmatics models — https://docs.speechmatics.com/speech-to-text/models
28. Speechmatics turn detection — https://docs.speechmatics.com/speech-to-text/realtime/turn-detection
29. Speechmatics languages — https://docs.speechmatics.com/speech-to-text/languages
30. Speechmatics Melia Mandarin benchmark — https://www.speechmatics.com/company/articles-and-news/melia-code-switching-arabic-mandarin-tamil
31. ElevenLabs API pricing — https://elevenlabs.io/pricing/api
32. ElevenLabs commit strategies — https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/transcripts-and-commit-strategies
33. ElevenLabs STT capabilities — https://elevenlabs.io/docs/overview/capabilities/speech-to-text
34. Gladia pricing — https://www.gladia.io/pricing
35. Gladia code switching — https://docs.gladia.io/chapters/language/code-switching
36. Gladia partial transcripts — https://docs.gladia.io/chapters/live-stt/features/partial-transcripts
37. Gladia recommended parameters — https://docs.gladia.io/chapters/live-stt/recommended-parameters
38. Mistral pricing — https://docs.mistral.ai/inference/pricing
39. Mistral Voxtral realtime model — https://docs.mistral.ai/models/voxtral-mini-transcribe-realtime-3-0
40. Mistral audio concepts (latency, turns, offline/realtime) — https://docs.mistral.ai/studio/audio/concepts
41. Mistral audio languages — https://docs.mistral.ai/studio/audio/specs-and-limits/languages
42. Qwen3-ASR-Flash realtime — https://www.alibabacloud.com/help/en/model-studio/qwen3-asr-flash-realtime
43. Alibaba Model Studio pricing — https://www.alibabacloud.com/help/en/model-studio/model-pricing
44. Groq Whisper Large v3 Turbo — https://console.groq.com/docs/model/whisper-large-v3-turbo
45. Coval time-to-final-segment benchmark (definition and leaderboard) — https://benchmarks.coval.ai/benchmarks/time-to-final-segment; Nova-3 page https://benchmarks.coval.ai/models/nova-3
46. Coval voice-to-voice definition — https://benchmarks.coval.ai/benchmarks/voice-to-voice-latency
47. Apptycoons OpenAI Realtime latency benchmark, 180 turns, measured 2026-10-26 — https://apptycoons.com/research/voice-agent-latency-benchmark
48. Cekura GPT Realtime 2.1 vs ElevenLabs Agents, updated 2026-12-18 — https://benchmarks.cekura.ai/speech-to-speech/real-calls/compare/elevenlabs-agents-vs-openai-realtime
49. Speko gpt-realtime conversation benchmark — https://speko.com/blog/gpt-realtime-2-1-mini-fastest
50. Gemini 4 Live 0.39 s claim, reported as vendor-measured — https://aiagentupdate.com/post/gemini4-live-2026-12-03
51. iFlytek global portal (no public price page) — https://global.xfyun.cn/
52. Fireworks pricing (no audio rate on page) — https://fireworks.ai/pricing
