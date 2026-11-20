# Hosted TTS for a personal voice assistant (2026)

Checked 2026-11-18. Repo baseline: Chinese-first assistant, "voice end-to-end
1.2–2.0 s" (`docs/README.md`, constraint 8), single user.

## Correction, 2026-11-20

The first pass recorded Azure styles as "English-only". The per-voice style table
on `learn.microsoft.com/.../language-support?tabs=tts` contradicts that: the
`zh-CN` neural voices carry full style sets, and the Dragon HD Flash Chinese
voices do too (`zh-CN-Yunxi:DragonHDFlashLatestNeural` has `angry`, `cheerful`,
`sad`, `depressed`, `fearful`, `news`; `zh-CN-XiaoxiaoNeural` has 19).
Styles are per-voice, not per-language.

The Traditional-Chinese side is the opposite: `zh-TW` has only three voices
(`HsiaoChen`, `YunJhe`, `HsiaoYu`) and **every one has an empty style cell**. No
Azure zh-TW voice has any style or emotion control. Only paralinguistic events
(laughter, sighs, breathing) cross into Chinese on Dragon HD.

Consequence for this repo: Azure's free tier buys emotion on **Simplified**
Chinese, not on the Traditional Chinese this assistant is written in.

## Traditional Chinese, 2026-11-20

The rest of this document does not distinguish Simplified from Traditional. Read
per script, the shortlist above collapses:

- **Inworld TTS-2** is the only service that documents `zh-TW` as a supported
  locale ("Mandarin (Traditional)", Tier 2) *and* documents emotion steering on
  any voice, via bracketed instructions written in English
  (`docs.inworld.ai/tts/capabilities/multilingual.md`, `.../steering.md`). Its
  On-Demand plan is US$0 with "up to 70 min TTS included"; whether that allowance
  resets monthly is not stated.
- **Google Gemini-TTS** lists `cmn-tw` in its language table (Preview) with
  prompt-driven style, but publishes no free tier.
- **Everything else** is zh-TW without emotion (Azure's three voices, Google's
  `cmn-TW` Standard/WaveNet, Alibaba `longantai_v3`, Volcengine `BV025`) or
  emotion without zh-TW (Cartesia states emotion is English-only; MiniMax, Fish
  and ElevenLabs document no zh-TW locale).
- **Amazon Polly** has no zh-TW voice at all.

Open weights do not solve it either: CosyVoice3, IndexTTS-2 and Chatterbox are
trained on Simplified corpora and ship no script conversion (no opencc in
CosyVoice's requirements), so Traditional input is out of distribution. No
vendor documents whether a zh-TW voice reads Simplified characters correctly.

## Question

Which hosted TTS vendors document instructable emotion, streaming with a published
latency figure, Chinese on the same voice, a Python-callable HTTP/WebSocket API, a
list price, and terms that allow a personal assistant?

## Finding

- **Two live vendors** meet all of emotion control + streaming + a latency number:
  ElevenLabs (v4 Turbo) and Cartesia (Sonic 3.6).
- OpenAI's Speech API is a dead end for a new build: `gpt-4o-mini-tts` shuts down
  **2027-01-06**, and its replacement is not a `/v1/audio/speech` model.
- No vendor forbids a personal assistant (details in (d)).

## Table (list prices read 2026-11-18; USD unless noted)

| Vendor / model | Emotion control (documented) | Published latency | Streams | US$ / 1M chars | Chinese, same voice | API |
|---|---|---|---|---|---|---|
| ElevenLabs v4 Turbo | free-text tags `[whispers]`, `[sarcastic]` | ~100 ms p50 server-side | yes | 40 | yes, 90+ langs | REST + WS |
| ElevenLabs v3 | same tags | **not published** | yes | 80 | yes | REST/WS |
| ElevenLabs Flash v2.5 | none (no tags) | ~100 ms | yes | 40 | yes | REST + WS |
| OpenAI gpt-4o-mini-tts | `instructions` free text | **not published** | chunked HTTP | no per-char rate; $12/1M audio tokens | yes | REST |
| Google Chirp 3 HD | voice pick + `[pause]`, `speaking_rate` | **not published** | yes | 30 | yes (cmn-CN) | REST/gRPC stream |
| Google Instant Custom Voice | pace/pause only | **not published** | yes | 60 | yes (cmn-CN) | REST |
| Azure Dragon HD | `[whispering]` inline; `mstts:express-as` + `styledegree` 0.01–2 | **not published** | yes | 15 neural / 22 HD | zh-CN only, per-voice style tables; zh-TW has none | WS/REST |
| Amazon Polly neural | `amazon:domain name="news"` only | **not published** | yes | 16 neural / 30 generative | neural yes; generative no | REST/WS |
| Cartesia Sonic 3.6 | `generation_config.emotion` enum (60), English only | "<90 ms first audio" (marketing) | yes | ~50 (derived) | zh yes; emotion en only | WS |
| PlayHT Play3.0-mini | `emotion` enum + `style_guidance` 1–30 | 190 ms | yes | — **shut down 2025-12-31** | was mandarin | dead |
| Deepgram Aura-2 | voice pick only | **not published** | yes | 30 | **no** | REST/WS |
| LMNT | — | — | — | — **shut down** | — | dead |
| Rime Coda v2 / Mist v3 | none; text semantics only, tags best-effort | 96 / 37 ms TTFA p50 | yes | 50 / 30 (per min, ~1k chars) | Coda: no zh | HTTP/WS/gRPC |
| MiniMax speech-2.8 | `voice_setting.emotion` enum (9) | **not published** | yes | 100 hd / 60 turbo | yes, native | REST/WS |
| 火山引擎 豆包 2.0 | `audio.emotion` string | **not published** | yes | ¥300 (~42) | native | WS/HTTP |
| 阿里云 CosyVoice v2 | `instruction` free text (emotion/dialect/role) | **not published** | SSE | ¥200 (~28); v3.5-flash ¥80 (~11) | native | HTTP/SSE |
| 讯飞 超拟人 | none; `oral_level` high/mid/low only | **not published** | WS bidir | ¥210 (long-text list) | native | WS |

## Observed vs inferred

Every parameter name, price and "not published" is read from a cited vendor page.
ElevenLabs states it publishes no latency for v3, and its v3 Conversational figure
conflicts between pages (~165 ms models, ~280 ms pricing) — unresolved.

Inferred: Cartesia's per-million figure (≈1 credit/char × plan price) and all
CNY→USD conversions. Rime's "about 1,000 characters per minute" makes its
per-minute conversion approximate.

## (a)–(d)

**(a)** ElevenLabs v4 Turbo and Cartesia Sonic 3.6. PlayHT was the third and is
defunct. Azure, MiniMax, Volcengine and CosyVoice document emotion but publish no
latency number — they fail the stated test, not the quality test.

**(b)** ElevenLabs v4 Turbo, US$40/1M. Cartesia undercuts it (~US$37/1M) only from
the US$299/mo Scale plan; at Pro it is ~US$50/1M.

**(c)** OpenAI's gpt-live-1 / gpt-realtime-2.1 **is** the ChatGPT live-audio
lineage, so by definition nothing else is closest. Among TTS-only vendors,
ElevenLabs markets v4 Turbo and Realtime v1 as OpenAI-Realtime-compatible.
Vendor demos are not measurements: I found no vendor publishing a blind,
same-content comparison; Rime's Prism page is the only head-to-head against
GPT-Live-1 I saw, and it is its own benchmark.

**(d)** None forbid it. OpenAI: disclose that the voice is AI-generated. Cartesia:
"personal, non-commercial use only" unless the tier allows commercial use. Aliyun
(`enable_aigc_tag`) and iFlytek (`implicit_watermark`) offer optional AIGC
watermarks; neither is an attribution requirement at default.

## Open

No vendor publishes client-side TTFA per region, so "under 400 ms from here" is
unproven. Chinese emotion fidelity is undocumented wherever emotion is sold.

## Recommendation

ElevenLabs v4 Turbo meets all six requirements on paper (~US$0.04 per 1,000
chars; cents/day here). Keep CosyVoice v3.5-flash (¥80/1M) as the Chinese cost
fallback. Treat the 1.2–2.0 s budget as unproven until measured from this host.

## Sources

elevenlabs.io/docs/models; /docs/eleven-api/concepts/latency-methodology; /pricing/api ·
platform.openai.com/docs/guides/text-to-speech; /docs/deprecations; /docs/pricing ·
cloud.google.com/text-to-speech/docs/chirp3-hd; /chirp3-instant-custom-voice; /pricing ·
learn.microsoft.com/.../speech-synthesis-markup-voice; /how-to-lower-speech-synthesis-latency ·
docs.aws.amazon.com/polly/latest/dg/supportedtags.html; /generative-voices.html; aws.amazon.com/polly/pricing ·
docs.cartesia.ai/.../volume-speed-emotion; /tts-models/latest; /pricing; cartesia.ai/sonic ·
docs.play.ht/reference/models; cartesia.ai/migrate/playht · docs.lmnt.com ·
developers.deepgram.com/docs/tts-models; deepgram.com/pricing ·
docs.rime.ai/docs/models; /docs/latency; rime.ai/pricing ·
platform.minimax.io/docs/api-reference/speech-t2a-http; /docs/guides/pricing ·
volcengine.com/docs/DoubaoVoice/Parameterbasicdescription ·
help.aliyun.com/zh/model-studio/cosyvoice-tts-http-api; /model-pricing ·
xfyun.cn/doc/spark/super%20smart-tts.html
