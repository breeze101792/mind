# 打斷（barge-in）：產線系統的實作事實

狀態：draft · 查證日 2026-11-18 · 適用於 pywebrtc-audio 0.2.0（`uv.lock:840`）

## 0. 本地基線（observation）

- 播放時整段丟棄擷取音訊：`src/mind/audio/app.py:203-208`。
- AEC3 已接上，`aec_delay_ms = 1100`（`mind.toml:45`），能量 VAD 門檻 0.02（`mind.toml:39`）。
- binding 只暴露 `process` / `reset` / `stream_delay_ms`（實測 `dir()`）；AEC3 內部的 double-talk 判定與殘餘回音抑制**沒有**對外介面。另有 `NoiseSuppressor`、`GainController`、`VoiceDetector`（能量式，無遠端參考）。

## Q1 各系統的機制（documented）

| 系統 | 機制 | 來源 |
| --- | --- | --- |
| OpenAI Realtime | 伺服器端 VAD：`server_vad`（`threshold` 0–1，預設 0.5、`prefix_padding_ms`、`silence_duration_ms`）或 `semantic_vad`；`interrupt_response` 預設開。客戶端收到 `speech_started` 就停止播放。**未提 AEC、耳機或半雙工限制。** | developers.openai.com/api/docs/guides/realtime-vad |
| Gemini Live | 伺服器端自動 VAD（`start/end_of_speech_sensitivity`、`prefix_padding_ms`、`silence_duration_ms`）；偵測到打斷即取消生成並送 `serverContent.interrupted`，客戶端負責清空播放佇列。另有手動 VAD（`activityStart/End`）與 hybrid VAD。**未提 AEC。** | ai.google.dev/gemini-api/docs/live-api/capabilities |
| LiveKit Agents | 打斷訊號 = VAD（Silero）或 STT 中間稿；`adaptive` 模式（模型，Cloud 預設）過濾 backchannel；`min_duration`／`min_words`；假打斷可復原。AEC **明確只在客戶端**：「WebRTC cancellation runs in the client only… For agents and telephony (where there is no browser frontend), use the LiveKit Cloud models」。 | docs.livekit.io/agents/logic/turns/、docs.livekit.io/transport/media/noise-cancellation/ |
| Pipecat | 預設開啟；`InterruptionFrame`（SystemFrame）廣播後取消 LLM、清 TTS、抽乾播放佇列。起點策略：VAD／轉稿／最少字數／Krisp VIVA 打斷預測；`AlwaysUserMuteStrategy` 就是官方的半雙工閘門。管線有 VAD 與 turn 策略，**沒有 AEC 階段**。 | docs.pipecat.ai/pipecat/fundamentals/interruptions、/pipecat/learn/speech-input |
| Vocode | 文件只寫「conversation abstractions（streaming, turn-based）」與 endpointing；**查無**打斷或 AEC 架構說明。 | docs.vocode.dev |
| Alexa | Amazon 自己的 JASA 摘要：播放時使用者必須「cut through acoustic echo」，此類 barge-in 事件 false-reject rate 偏高，論文主題就是為 barge-in 做的 AEC。另有 neural 隱式 AEC（用參考麥克風通道）供 KWS／device-directed detection（arXiv:2111.10639）。 | pubs.aip.org/asa/jasa/article/150/4_Supplement/A171/563887（403，僅讀到摘要片段）、arxiv.org/abs/2111.10639 |
| Siri | 只有使用者文件：「interrupt Siri while Siri is speaking」，以及輔助使用設定「Require "Siri" for Interruptions」。**無工程文件。** | support.apple.com/guide/iphone/iphaff1d606/ios |
| Home Assistant Voice | AEC 在硬體：VPE 規格列出 XMOS XU316「Echo cancellation / stationary noise removal / AGC」。HA 軟體端沒有打斷架構說明。 | home-assistant.io/voice-pe/ |

## Q2 可以照抄的架構

Pipecat 與 LiveKit 都把形狀寫清楚了：`[mic] → VAD → turn-start 策略 → 打斷判定 → 取消 LLM／清 TTS／抽乾輸出佇列`。
兩者都**不提供**伺服器端 AEC：LiveKit 說 WebRTC AEC 只在客戶端，代理與電話改用 Cloud 的 noise-cancellation 模型；Pipecat 建議在 VAD 之前先用 input filter（Krisp VIVA／ai-coustics／RNNoise）。兩份文件都沒有要求耳機，但都預設「進 VAD 的音訊已經被處理過」。
可抄的是狀態機；不可抄的是 AEC。

## Q3 公認門檻（numbers）

- **3GPP TS 26.131 §5.7.2／§7.7.2（desktop hands-free）**：TCLw ≥ 40 dB（任何音量）、≥ 46 dB（標稱音量、free-field）、建議目標 55 dB。TCLw 是從數位輸入到麥克風輸出的**總耦合損失**，即 ERL + ERLE。
- **ITU-T G.168**（網路回音消除器）：單講 ERLE 最低約 20 dB（二手來源，標準 PDF 需登入；見 intechopen.com/chapters/82115、link.springer.com/article/10.1186/s13636-023-00305-7）。
- 產業文章常引用 35–45 dB（單講、調校良好）；可信度較低。

結論：門檻是「總耦合損失約 40 dB」，不是 ERLE 單項。1.5–1.7 dB 離免持終端規範還差 25–38 dB。

## Q4 AEC 很弱時可用的手法

已文件化、CPU／Python 可行：

- **連續確認**：最少字數（Pipecat `MinWordsUserTurnStartStrategy`；Deepgram 建議 ≥2 字）、最短時長（LiveKit `min_duration`）。
- **轉稿比對**：Deepgram 明文建議把 STT 輸出與剛講出的 TTS 文字比對，相同就丟棄；或用 keyterm 映射為空字串。純 Python。
- **模型級打斷判定**取代 VAD：Deepgram Flux `StartOfTurn`、LiveKit adaptive、Krisp VIVA。
- **神經 AEC**：Microsoft MAS V2 以深度學習模型取代 DSP AEC，明說「better handling of nonlinear distortions introduced by loudspeaker playback」，需參考通道，僅 Windows x64/ARM64。開源 CPU 方案（LocalVQE）存在，即時性我未驗證。

查無文件：播放時 ducking／降增益、以參考訊號做 spectral flux、「扣掉遠端包絡的 echo-aware VAD」。AEC3 內部有 double-talk 偵測，但 pywebrtc-audio 0.2.0 不暴露。

## Q5 soundbar 是不是已知的壞回音路徑

- 已文件化：揚聲器非線性是 ERLE 上限的主因，小箱體喇叭「prone to non-linear distortions」（Interspeech 2020, Pfeifenberger）。Qualcomm：「sound bars require multi-channel echo cancellers to compensate each playback channel independently. Downmixing…」。
- 推論（非文件）：soundbar 自己的 DSP／limiter／延遲使回音路徑非線性且時變，AEC3 的線性自適應濾波器無法辨識；1.5 dB 與此一致。我沒有找到任何廠商文件用「soundbar 是壞回音路徑」這樣的字句。
- 實務做法（已文件化）：用最靠近麥克風與喇叭的平台原生 AEC（Deepgram 建議）；有雙通道參考才做伺服器端 AEC。繞過 soundbar DSP／改用耳機是合理推論，但**沒有**公開指引，需自行量測。

## 未確立

- Siri、Vocode 的打斷機制：無工程文件。
- 神經 AEC 在此工作站 CPU 上的即時性：未量測。
- 何種 ERLE 才足以讓能量 VAD 可靠分辨：無公開數字；規範只給總耦合損失。
