# MOD-0011 `audio/`（P2）

**用途**：語音的輸入與輸出。擷取、AEC、VAD、ASR、TTS，並提供三種觸發模式。
**不得做**：不做對話邏輯；不決定播報內容（只播放 narration 給的句子）；不呼叫工具；不寫 session（由核心寫）。
**依賴方向**：與核心以 UDS + NDJSON 通訊；只 import `core.config`（讀設定），不 import 其他 core 模組。收 `input.text`、`narration`、`job.report`、`assistant.delta`、`turn.start`、`turn.end`；送 `turn.cancel`、`speech.report`、`input.state`。
**擁有的狀態**：音訊裝置、環形緩衝、模型常駐記憶體、播放佇列。生命週期 = 獨立行程。
**可見性**：行程邊界。

## 為什麼是獨立行程

AEC、VAD、ASR、TTS 都是 CPU 密集且需要穩定音框節奏的工作。放在 daemon 的事件迴圈會造成串流斷續，放在執行緒會與 LLM 串流搶 GIL。獨立行程也讓「語音層可整層停用」成為事實（REQ-VOICE-010）。

## 管線

```
麥克風 ──► 音框（32 ms）──► [半雙工丟棄] ──► AEC3（扣除播放參考）──► 插話判定
                                                                        │
                                                    ┌───────────────────┤
                                                    ▼                   ▼
                                            串流 ASR（partials）   能量 VAD（只管開始）
                                                    │                   │
                                            文字停止變動 300 ms ──► 端點
                                                    │
                                             input.text(source=voice) ──► 核心

核心 ──► assistant.delta / narration ──► reader：逐句切分 ──► speech 佇列（句）
                                     ──► 合成階段：sanitize → TTS 串流 → 頭尾修剪
                                     ──► ready 佇列（clip，深度 1）
                                     ──► 播放階段：20 ms 切片經裝置埠寫入（可中斷）
                                     ──► 參考緩衝（重採樣到擷取率，AEC 用）
                                     ──► speech.report（已播完的字元數）
```

`reader`、`合成`、`播放` 是三條執行緒（ADR-0019）；`speech` 裝的是句子，`ready` 裝的是「標頭 + chunk 串流」的 clip。合成與播放重疊，所以某一句在響的時候，下一句已經在合成。

## 切句（`reader`）

| 規則 | 內容 |
| --- | --- |
| 切點 | `。！？!?` 與 `\n` |
| 句點 | 只有不屬於小數（`1.0`）、版本號或縮寫（`e.g.`）時才算句尾 |
| 條列 | `\n` 本身就是切點：三行 bullet 就是三句，不得等到 `assistant.end` 才出聲 |
| 段尾句點 | 只有前一個 token 是數字（`1.` 可能還是 `1.0`）或縮寫時才視為未定，等下一段 delta 或 `assistant.end`；其餘立即成立。最壞多等一個 delta 間隔 |
| 縮寫清單 | `src/mind/data/abbreviations.toml`；改清單不必改程式 |
| `cum_chars` | 在切句時算出並附在 `SpeechItem` 上；延後切句不改變它的語意（值仍是該段結尾在自己回合 `display_text` 的累計字元數） |

已修（2026-11-27）：原本 `_sentence_end` 把 `\n` 與每一個 `.` 都當句尾，所以「版本 1.0 已經安裝」被切成「版本 1.」與「0 已經安裝」。實作移到 `audio/split.py` 的 `sentence_end(text, *, final)`，`\n` 保留為切點。

## PROVIDES（協定訊息）

| 訊息 | 方向 | 觸發 |
| --- | --- | --- |
| `input.text` | audio → core | 端點定稿（`source=voice`） |
| `input.state` | audio → core | 擷取開始（`capturing=true`）與定稿、丟棄或中斷後（`false`）各一次；只送邊緣 |
| `turn.cancel` | audio → core | 插話成立且該回合仍在執行 |
| `speech.report` | audio → core | 播放被插話切斷、被佇列上限截斷，或正常播完（`complete` 可省略） |
| `narration` | core → audio | 一句要播的文字（含 `speakable`） |
| `assistant.delta` | core → audio | 顯示串流；前端自行切句後朗讀 |
| `job.report` | core → audio | 任務報告，整段朗讀 |
| `turn.start` / `turn.end` | core → audio | 回合邊界，前端用來判斷「現在播的是哪個回合」 |

未實作、不得假設存在的訊息：`audio.state`、`asr.partial`、`asr.final`。partials 只在本機 stderr 顯示（`--debug`）。`input.state` 是唯一實作的反向語音訊息，它只有一個布林值，不是完整的音訊狀態機。

`input.state` 由擷取執行緒送（唯一寫 socket 的執行緒），位置與 `_emit_reports()` 相鄰，而且必須在**任何會 `continue` 的分支之前**（半雙工丟棄、`door` 的低能量音框都會提早跳過本幀）：每一幀比對「語句是否進行中」與上次送出的值，不同才寫一行。離開迴圈時（`finally`，含 `pipeline.finish()` 之後與 Ctrl-C）再送一次 `false`。這保證 `input.text` 一定在 `capturing=false` 之前——`_send_input()` 在同一幀的更早位置，而語句在定稿當下已經結束（`pipeline.finish()`，`audio/pipeline.py:145`）。

「語句是否進行中」是一個獨立的格子（`utterance_active`），由觸發層填：`continuous` 是 VAD 起點到定稿／丟棄，`ptt` 是按下到放開。**不得化簡成 `pipeline.capturing`**：PTT 模式建構時它就是 `true`，定稿後又回到 `true`（`audio/pipeline.py:44,142`），照抄會讓閘門永遠關著。目前 `_session()` 只實作 `continuous`；接 PTT 時必須補按鍵的兩個邊緣。

## 模型選型（依 `research/voice-agent-cpu-zh-en.md`）

| 用途 | 選型 | 理由 |
| --- | --- | --- |
| AEC | WebRTC AEC3（`pywebrtc-audio`） | 有 Linux x86_64 與 macOS arm64 wheel（後者 2026-12-02 在本機建構並處理過音框）、釋放 GIL、100 ms 音框 622 µs |
| VAD | 能量式（`audio/vad.py`）；Silero 為後續升級 | 目前只判斷「開始」；Silero 需 onnxruntime 與模型 |
| 串流 ASR | sherpa-onnx streaming Zipformer（單趟，partials＋定稿） | 唯一在 CPU 可用成本下提供 partials |
| 離線 ASR | Qwen3-ASR 0.6B／1.7B（`asr_engine = "qwen3"`，sherpa-onnx 離線路徑） | 整句一次解碼，準確度用來對照；沒有 partials，不適合當即時路徑 |
| TTS | Kokoro-82M／Edge／GPT-SoVITS，經 registry 抽換 | Apache-2.0、CPU RTF < 1；Edge 免註冊 |

「定稿 ASR 用 SenseVoice 第二趟」是原始設計，**未實作且不再是必要條件**：端點改由「辨識文字停止變動」判定後，單趟 Zipformer 已能給出完整句子。要重新引入第二趟時，必須先證明它在同一台機器上的定稿延遲低於 400 ms，否則會直接吃掉端到端預算。

## 三種觸發模式

| 模式 | 開回合條件 | 備註 |
| --- | --- | --- |
| 按鍵（PTT） | 按鍵按下開始擷取，放開即定稿 | 最可靠；不做 VAD 端點 |
| 喚醒詞 | 偵測到喚醒詞後進入 `listening`，下一次端點成回合 | 需額外模型；誤觸率最低 |
| 持續監聽 | VAD 端點即回合 | 使用者首要目標；需 AEC 與誤觸調校 |

模式可切換，核心看到的都是 `asr.final`（`source=voice`）。

## INVARIANTS

1. AEC 的遠端參考與擷取**同一個取樣率**（`cfg.audio.sample_rate`），且時間軸上代表「麥克風接下來會聽到的內容」；延遲由 `aec_delay_ms` 校正。參考緩衝在播放排空或中斷時清空，不得跨答案累積。
2. `asr.partial` 永不觸發回合、永不朗讀；目前也不上報核心。
3. 插話成立到**喇叭實際靜音** ≤ 300 ms（在揚聲器端量測，不是寫入呼叫返回）。
4. 插話判定只看 AEC 之後的殘餘訊號；播放中不得用未經 AEC 的原始音框判定（否則助手會停在自己的聲音上）。
5. 朗讀只念核心給的文字；程式碼、表格、URL 以替代句（「我貼在畫面上」）處理。`sanitize_for_speech` 對任何輸入不得拋錯；單句失敗只丟棄該句並回報 `truncated`，不得終止 speak thread（REQ-VOICE-019）。
6. `quiet_hours` 或 `speakable=false` 時不出聲，音訊行程不得自行決定發聲。
7. 待播句子的佇列有上限；超過時丟棄**新**句子並回報截斷，不得無界堆積延遲。
8. 切點只以 `speech.report` 回報；前端不改寫 `spoken_text`，也不自行決定記什麼（ADR-0012）。
9. 音訊行程崩潰時，核心必須在 5 s 內偵測並降級為純文字，不阻塞回合（**未實作**，見實作狀態）。
10. 語句進行中不得開始播放任何一個新句子；已開始播放的句子不受此限，它屬於插話（ADR-0014、ADR-0015）。等待中的項目遇到 `cancel` 即丟棄，不得延後播出；等待有 120 s 的防呆上限。
11. `input.state` 只送邊緣值；對應的 `input.text`（若有）必先於 `capturing=false` 送出。順序由「擷取執行緒是唯一寫 socket 者」與「狀態在本幀所有 `continue` 之前比對」保證。
12. `door` 的門檻只管起音：`pause` 成立之後，計數與餵入都改用 `vad_threshold`，不再等任何尾巴；緩衝裡約 0.2 s 的助理聲音會一起被計入與辨識（ADR-0016）。
13. 插話成立後，已切回合的任何輸出不得再進待播佇列；記帳（`shown`、`ledger.resolve()`）不得因此停止，切點回報必須照送（ADR-0017、REQ-VOICE-002）。
14. **合成與播放不互相阻塞**：第 N 句在寫入播放器時，第 N+1 句可以在合成。`ready` 深度固定為 1（`READY_DEPTH`，程式常數）；`gate.mark`、`reference.push`、`ledger.record`、`players.open` 只在播放階段（ADR-0019、REQ-VOICE-022）。
15. **修剪在參考與時間軸之前**：播放階段看到的樣本一律是修剪過的；`trim → reference.push → gate.mark → write` 用的是同一份樣本序列。整段被判為靜音的 clip 不寫入、不記錄切點（ADR-0021、REQ-VOICE-021）。
16. **插話靠 epoch，不靠清佇列**：`_commit_barge_in()` 遞增 epoch；合成側 push 前、播放側 take 後各比對一次。清佇列擋不住「清空之後合成器才把手上那個 clip 推進去」。
17. **「播放排空」是三個條件同時成立**：`speech` 空、`ready` 空、合成器手上沒有 item。`truncated` 回報只在此時送出（REQ-VOICE-024）。今天的 `idle.set()` 只看 `speech.empty()`，拆成兩階段之後會提早為真。
18. **聲音是回合的屬性**，在該回合第一次合成前決定一次；引擎不得自行看文字換聲音（ADR-0020、REQ-VOICE-020）。
19. **每一次合成有截止時間**（`tts_timeout_ms`）；逾時或例外只丟該句、`mark_truncated()`、`ERR-AUD-008`，不得終止合成或播放執行緒（REQ-VOICE-023）。
20. **播放與收音只經裝置埠**（ADR-0023）。埠只擁有「把樣本送到裝置」；時間軸、參考緩衝、記帳、切點留在播放側。`write` 回報真正被接受的樣本數，短寫不得被解讀成裝置遺失（那是 `error`）；`pause` 不消耗佇列；`abort` 必須讓被阻塞的 `write` 返回；generator 內不得做重採樣、浮點轉整數或 sanitize。

## 資源與延遲預算（CPU 參考機）

| 階段 | 預算（p95） |
| --- | --- |
| VAD 端點判定 | 300–500 ms（最大單項） |
| ASR 定稿 | 150–400 ms |
| LLM 首字 | ≤ 1000 ms |
| TTS 首音 | 300–700 ms |
| 句界死寂（前一末字到下一首字） | ≤300 ms（ADR-0019／0021 之後；今天 0.9–1.5 s，REQ-VOICE-025） |
| **端到端** | **1.2–2.0 s**；實測 ≥2.0 s 不算失敗，但 2.0 s 是規格上限 |

常駐記憶體估算：ASR 串流＋定稿約 700 MB、TTS 約 500 MB、音訊緩衝 <50 MB。

## 合成與播放：兩個階段（ADR-0019）

播放執行緒原本同時做合成與寫入，兩者之間沒有緩衝。寫入是照裝置節奏阻塞的（`devices.py:130`），管線又只有約 0.17 s（4 KiB + 150 ms），所以每一次合成往返都落在句界上，聽起來就是 0.9–1.5 s 的死寂。

| 階段 | 執行緒 | 擁有 |
| --- | --- | --- |
| 切句 | `reader` | `assistant.delta` → `SpeechItem(turn_id, text, cum_chars)`；`cum_chars` 在切句時就算好（`app.py:1405`） |
| 合成 | `synth` | `speech.get()`、ADR-0015 的擷取閘門、`sanitize_for_speech()`、TTS 串流、頭尾修剪、逾時 |
| 播放 | `play` | `reference.push` → `gate.mark` → `players.open` → `Speaker.write` → `ledger.record` |

`ready` 的元素是 `Clip`：

| 欄位 | 內容 |
| --- | --- |
| `rate` | 引擎回報的取樣率；`_SpeakerSlot.open()` 會因率改變重開播放器（`app.py:1504`），所以率必須跟著 clip 走 |
| `item` | 產生它的 `SpeechItem`（`turn_id`、`text`、`cum_chars`） |
| `epoch` | 產生時的 epoch；與目前值不符即在 push 前／take 後丟棄 |
| `chunks` | `queue.Queue`（深度 2），元素是修剪過的樣本或 `None`（結束） |

為什麼是 chunk 串流而不是整段樣本：尾巴修剪要等串流結束才敢丟尾段靜音（ADR-0021），整段緩衝會把首音從第一個 chunk（Edge 約 0.74 s）推遲到整句合成完（0.9–1.4 s）。chunk 佇列滿了是反壓，不是 `truncated`：合成器等，播放器落後多少它就等多少。

**`idle` 換擁有者。** 它現在的意思是「待播佇列空」（`app.py` 的 `speech.empty()`），拆開之後會提早為真；`_emit_reports()` 用它當 `drained`，提前為真的代價是 `truncated` 報告在答案還沒播完時送出，而 `take_ready()` 一個回合只清一次 —— 該回合之後的插話就再也拿不到切點。因此 `_StageQueues` 這個物件同時擁有 `speech`、`ready`、`idle` 與 `epoch`，`idle` 的判斷是「三者皆空」，仍然只有一個鎖。

**合成器的兩條生存規則**：任何例外都不得逸出（今天的逸出會殺掉唯一的 speak thread，響亮地失敗；拆開之後會讓播放器無聲地等一個永遠不來的 clip）；每次合成都有截止時間（`tts_timeout_ms`，預設 15000）。`tts_edge.stream()` 目前完全沒有逾時 —— 只有 `synthesize()` 有（`tts_edge.py:48`）—— 卡住的 websocket 會讓播放無聲停住，同時違反 REQ-SYS-010。

## 裝置埠（平台後端，ADR-0023）

播放與收音各自是一個埠，平台只是實作。埠**只擁有「把樣本送到裝置」**：時間軸、參考緩衝、記帳、切點全部留在播放側，`trim → reference.push → gate.mark → write` 的順序不因為換後端而改變（INVARIANT 15）。

| 方法 | 契約 |
| --- | --- |
| `write(samples, cancel, pause) -> int` | 阻塞到被接受；回傳一次呼叫真正被接受的樣本數；短寫只回報較小的數，**不得**被解讀成裝置死亡；每 20 ms 切片檢查 `cancel`，`pause` 成立時停在切片邊界 |
| `pause` | 停止消耗佇列；樣本留在埠內，恢復時從同一個樣本繼續（不重播、不跳過） |
| `abort()` | 清空佇列並立即餵靜音；必須讓被阻塞的 `write` 返回，否則 `_handle_interrupt()` 永遠跑不到。**終止性**：呼叫之後這個播放器不再使用（呼叫端要 `close(drain=False)`） |
| `close(drain)` | `drain=True` 先播完手上已有的樣本（上限 `lag_ms + playback_margin_ms`），`False` 直接關。速率切換與 session 結束用 `drain=True`，插話走 `abort()` 再 `close(drain=False)` |
| `lag_ms` | 已接受但還沒被聽到的時間（佇列＋裝置緩衝），由後端的常數推得（macOS 3×20 ms ＋ 2×20 ms），`playback_buffer_ms` 是它的實測值；只給人看，**不進** `gate.mark()` |
| `error` | 裝置遺失時非 None（`MiniaudioError`、裝置停止、`STALL_TIMEOUT_S` 內沒有進展），下一句重開（`ERR-AUD-003`） |
| `take_underrun()` | 取走「上次檢查之後發生過欠載」的旗標（`ERR-AUD-009`）。單次欠載只記錄、不丟棄播放器；`alsa` 後端永遠回 False |

| 平台 | 播放 | 收音 | 狀態 |
| --- | --- | --- | --- |
| macOS | `miniaudio` 1.73：`PlaybackDevice` + generator（pull），period 20 ms、`callback_periods=2`、佇列 3 個 period | `miniaudio` `CaptureDevice`，period 32 ms（512 samples @ 16 kHz，等於一個 VAD 音框），佇列 4 個 period | 本次實作 |
| Linux | 現有 `aplay`：4 KiB 管線（`F_SETPIPE_SZ`）＋ 150 ms 緩衝，20 ms 切片 | 現有 `arecord`：阻塞讀固定音框 | 搬到埠後面，**行為不變；本次沒有 Linux 機器，未重驗** |

`miniaudio` 的 generator 由音訊執行緒呼叫，必須拿 GIL 才搬得動樣本。因此**埠內不做重採樣、浮點轉整數、sanitize、參考推入**：那些留在播放執行緒，generator 只做「從佇列取已編碼的 bytes、複製」。這條是硬性的（RISK-0005 的延伸）。

`[audio] player` 選後端：`auto`（預設，macOS → `miniaudio`、Linux → `alsa`）、`miniaudio`、`alsa`。指名一個本平台沒有的後端時拒絕啟動（`ERR-CFG-004`），不得靜默回退。

裝置選擇：`[audio] input_device`／`output_device` 的內容是**平台選擇子**，不是統一名稱。Linux 填 ALSA 裝置名（空 = 預設）；macOS 填 miniaudio 的 `device_id`（空 = 系統預設），用 `mind-audio devices` 列出（`contracts/cli.md` §7）。

檔案切法：`audio/player.py` 是埠（`Speaker` protocol、`write_slices`、`write_slice_samples`、`_encode`、`open_speaker()` 工廠）——名字維持 `Speaker`，避免 `app.py` 與既有測試的大規模改名；`audio/player_alsa.py` 是本來的 `aplay` 實作（含 `_cap_pipe`）；`audio/player_miniaudio.py` 是新增的；`audio/capture.py` 是收音埠與兩個實作（含 carry 橋接與 `discard()`）。`audio/devices.py` 只留音框工具（`wav_frames`、`microphone_frames`、`_decode`）；沒有人呼叫的 `play()` 刪除（它被埠取代）。

收音埠輸出固定長度的音框：橋接層持有 carry，把裝置週期切成 `frame_samples`，與 `arecord` 路徑的語意一致；`discard()` 清空佇列與 carry。誤判插話的恢復路徑必須呼叫它，否則暫停期間的音框會在播放結束後補完（見「恢復也要把那句話丟掉」）。佇列深度 4 個 period 只吸收抖動；滿了就丟最舊並計數（`session --debug` 印出），不得靜默丟棄。

## 播放：可搶佔的寫入

`Speaker.write()` 現在是一次阻塞寫入，寫完才返回；插話旗標只在**下一次取出佇列項目**時才被看到，所以合成中的那一句一定講完。要達到 INVARIANT 3，寫入本身必須可中斷，而且**必須有人在佇列空了的時候仍然處理插話**。

本節描述的是單執行緒的現況（`speak` 一個執行緒）。ADR-0019 之後「合成中的那一句」變成「`ready` 裡的 clip」，靜音、300 ms 預算、單一清除者都不變。

| 決定 | 內容 |
| --- | --- |
| 切片 | `Speaker.write(samples, *, cancel)` 以 `WRITE_SLICE_SAMPLES = rate × 20 ms` 為單位寫入，每片之前檢查 `cancel`；返回實際寫入的樣本數 |
| 停止 | 偵測到取消 → `speaker.abort()`。埠的 `abort()` 清佇列並餵靜音，被阻塞的 `write` 立刻返回；Linux 後端另殺掉 `aplay`，macOS 後端沒有行程可殺（ADR-0023） |
| 取佇列 | 逾時從 500 ms 降到 50 ms。逾時分支不是 `continue`，而是呼叫 `_handle_interrupt()`：最常見的插話發生在最後一句還在前述 0.17 s 緩衝裡播放、佇列已空的時候 |
| 單一處理點 | `_handle_interrupt()` 是唯一會 abort、`gate.release()`、清空佇列、`idle.set()`、清除 `interrupt`、送 `speech.report` 的地方。三個入口共用它：取到項目時、取佇列逾時時、`write()` 提前返回時 |
| 合成器 | 關閉 `tts.stream()` 產生器要包 `try/except`：`tts_edge.stream` 的 `finally` 會 `wait(timeout=10)`，打斷時可以拋 `TimeoutExpired` 並殺掉整個 speak thread |
| 不重播 | 被切斷的句子不重新排入佇列，也不重講；模型靠切點知道停在哪 |

順序固定為：`epoch += 1` → `speaker.abort()` → `gate.release()` → 清空參考緩衝 → 清空 `speech` 與 `ready` → `idle.set()` → 帳本 `request()`（凍結切點）→ 清除 `interrupt`。TTS 產生器由合成執行緒自己關閉（它擁有那個產生器；跨執行緒關閉會拋 `generator already executing`），被切斷的那一個改用另一個執行緒收尾，免得 12 秒的 teardown 擋住下一句。

`epoch` 放第一個：清佇列有競態（合成器手上那個 clip 在清空之後才 push），epoch 才是「這一刻之後合成的東西一律不算數」的判準（ADR-0019）。

關閉產生器一定要放最後：`tts_edge.stream` 的 `finally` 會 `wait(timeout=10)` 與 `join(timeout=2)`，最壞阻塞 12 秒。放在前面會讓麥克風、開麥提示與切點回報全部延後同樣的時間——聲音已經被看門狗靜音，但使用者這段時間說什麼都收不到。關閉動作丟到獨立執行緒，失敗只記 log。

**`interrupt` 只有一個清除者：`_handle_interrupt()`。** 沒有「閒置時順手清掉」的第二條路徑——那會把證據丟掉，回報就永遠不會發生。旗標在下一次 50 ms 週期被處理，因此「插話後沒有任何句子待播」也一定能回報。

**成立之後，該回合的其餘輸出全部靜音（ADR-0017）。** `_handle_interrupt()` 只清一次待播佇列；`turn.cancel` 之後 daemon 還要最多 1 秒才關掉舊串流，期間的 `assistant.delta`、`assistant.end` 的尾句與同回合的 `narration`（帶 `turn_id` 的 `ack`）會再被排入，然後在播放閘門放開時播出來。因此 `_commit_barge_in()` 要在 `interrupt.set()` 之前記下 `active_turn`（`turn.cancel` 送的 id）；`_read_events()` 對它只做記帳：不顯示、不進佇列，但 `shown`／`pending`／`consumed`／`first_delta` 照常更新與重設，`assistant.end` 的 prefix 檢查與 `ledger.resolve()` 照做，否則 `take_ready()` 會因為 `trusted is False` 把切點回報丟掉。該回合的 `turn.end` 到達時清除；若 `turn.end` 已經先到（切的是最後一句的音訊），這格留著無害，id 唯一，下一次插話會覆蓋。

300 ms 的預算分配：最多 50 ms 偵測 + 20 ms 切片 + 埠的殘量（Linux：`aplay` 終止實測 < 100 ms；macOS：佇列 60 ms + 裝置緩衝 40 ms，上界 100 ms）+ 排程抖動。超過就是 bug，不是調校問題。

## 頭尾靜音修剪（ADR-0021）

每一段合成音檔都自帶頭尾靜音，尾巴特別長。實測（2026-11-27，edge，`+20%`，解成 24 kHz 後逐格量 RMS）：

| 引擎／聲音 | 開頭靜音 | 尾巴靜音 |
| --- | --- | --- |
| `zh-CN-YunxiNeural` | 0.16–0.35 s | 0.74–0.86 s |
| `en-US-GuyNeural` | 0.16–0.20 s | 0.86–0.88 s |

尾巴是數位零（RMS = 0.0000），是服務墊的。一句 0.93 s 的話因此要 2.06 s 才播完；兩句分開請求的靜音總量（2.05 s）比語音（2.19 s）還多。

| 決定 | 內容 |
| --- | --- |
| 誰宣告 | 每個引擎的 `padding_ms = (lead_ms, tail_ms)`：宣告「這個引擎可能墊多少」，讓修剪器知道要等多久、要留多少尾巴 |
| 誰修剪 | `audio/trim.py` 一份，套在合成階段；三個引擎不各寫一份 |
| 剪多少 | 只移除低於 `TRIM_SILENCE_RMS`（0.001，約 −60 dBFS）的樣本；`lead_ms` 是等待語音的保留窗（不是移除上限），頭部靜音一律不播；前後各保留 `TRIM_GUARD_MS`（40 ms） |
| 串流 | 頭部：等到第一個非靜音樣本才推，等待時只留最後 `lead_ms` 的樣本（記憶體有界）；身體：語音立刻推出，只把尾段的連續靜音留在手上（最多 `tail_ms`），遇到下一個語音就一起推出（那是句內停頓，不是墊的空白）；串流結束時丟掉手上那段靜音、只留 `TRIM_GUARD_MS` |
| 整段靜音 | 視為合成失敗：不推 chunk、不 `ledger.record`、`mark_truncated()`、`ERR-AUD-008`。否則 `gate.mark(0.0)` 會讓切點立刻前進到使用者沒聽到的位置 |
| 參數來源 | `[audio] edge_pad_lead_ms`／`edge_pad_tail_ms`；`kokoro`／`gpt_sovits` 未量測前是 `(0, 0)`，不剪 |

`tts_silence_scale`（Kokoro 的句內停頓）是韻律，不是靜音；兩者不互相取代。

**為什麼不剪固定長度**：服務改一次行為，固定值就切字。用門檻找真正的靜音邊界，宣告值只決定「等多久」與「留多少尾巴」。

實測（2026-11-27，`zh-CN-YunxiNeural`，+20%，「我先查一下建置紀錄。」）：原始 2.06 s → 修剪後 1.15 s，一句省 0.91 s。

**副作用要量**：尾巴那 0.8 s 原本是吸收合成抖動的紅利，剪掉之後埠只剩約 0.17 s（Linux）／約 0.1 s（macOS）的餘裕。若句界出現斷音，先調大佇列深度再量，並回頭確認 T-AUD-02 的 300 ms。

## 說話中不開播（ADR-0015）

播放執行緒在**開始一個待播句子之前**檢查一個 `threading.Event`（由擷取執行緒在語句開始與結束時設定／清除，值來自觸發層的 `utterance_active`，不是 `pipeline.capturing`）。成立就等，不合成、不寫入。

| 決定 | 內容 |
| --- | --- |
| 位置 | `_speak_loop()` 取到項目、`idle.clear()` 之後，TTS 合成之前。放在 `speech.get()` 之前會讓 `idle` 一直為真，開麥提示會在還有句子待播時出現 |
| 等待方式 | `while speaking.is_set() and not stop.is_set()`：每 `WATCHDOG_TICK_S`（50 ms）檢查一次。若 `cancel` 成立：先 `stop_playback()`（唯一清除者不變），**再丟棄手上這一項**並回到取佇列。已經拿出來的那一項不在 `speech` 佇列裡，`_handle_interrupt()` 清不到它；不丟就會在插話後播出舊報告 |
| 不等的地方 | 已經在播放的句子不等。句子播到一半使用者開口是插話，走 ADR-0014 的暫停／確認／恢復 |
| 佇列 | 不動。等待期間照樣收句，超過 `speech_queue_max` 仍丟新句並回報 `truncated`；被扣住的回合 `heard_chars` 為 0，因為一句都沒寫進播放器 |
| 釋放延遲 | ≤100 ms（兩個 tick）**到開始合成**，不是到出聲；首音另有 TTS 預算（300–700 ms）。REQ-NARR-006 量的是前者 |
| 上限 | `CAPTURE_HOLD_MAX_S`（120 s，程式常數）：超過即視為擷取狀態卡住，放行、記一次警告；狀態恢復後重新計，下一次卡住會再記一次。前端的耐心比核心的合併上限（60 s）長，因為「沉默」比「打斷」更難察覺；這個上限只是防呆，不是產品旋鈕 |
| 為何不只靠核心 | `ack`／`progress` 由核心的 narration 佇列直接發出，核心若扣住它們就違反 `close_turn()` 的定稿順序。前端擋播放是唯一不破壞雙軌紀錄的位置 |

這道閘門同時修掉一個實際的資料損失：半雙工下播放中每個擷取音框都被丟棄（`app.py` 的 `far_active` 分支），所以「報告在說話中開播」不只是吵，它會把使用者講到一半的句子咬掉，VAD 於是在句中看到能量斷點。

## 插話是兩階段：先暫停，再確認或恢復

門檻第一次成立時**不**殺掉回合。那一聲可能是咳嗽、關門，或我們自己某個強調音節（`ADR-0013` 記過門檻是句子平均，判定是單一音框）。誤判的代價是整個答案消失，而暫停的代價只是一段停頓，所以順序改成：

| 階段 | 條件 | 動作 |
| --- | --- | --- |
| 暫停 | 超過門檻連續 200 ms | 播放器**停止寫入**；佇列、回合、切點全部留著；不送任何訊息 |
| 夠長 | 同一段話繼續到 500 ms | 只是「可以算數」：仍然暫停，等辨識結果 |
| 確認 | 辨識定稿**有文字**，且這段話（`burst_ms`）≥ 500 ms | 走原本的中斷：`abort()`、`turn.cancel`、`speech.report{reason:"barge_in"}`，並把那句話當新回合送出 |
| 恢復 | 最後一個超門檻音框之後安靜 1500 ms，或定稿沒有文字 | 清掉暫停與辨識狀態，從剛才停住的那個樣本繼續播 |

**確認的證據是文字，不是長度。** 500 ms 只是下限：它擋掉「一聲 224 ms 的雜音被辨識成『為』」這種情況，但不決定任何事。真正的判準是辨識有沒有吐出字——這也是為什麼 `door` 模式在暫停期間要**餵安靜**（`near_rms < vad_threshold`）：不餵，管線看不到句子結束，永遠不會定稿，確認也就永遠不會發生。介於 `vad_threshold` 與門檻之間的那一段，在 `pause` 成立之後就是你正常音量的語音，要餵進去（ADR-0016）；它同時也包含緩衝裡約 0.2 s 的助理回音，這是刻意接受的混合。

三個數字是程式常數（`BARGE_IN_SPEECH_MS`、`BARGE_IN_COMMIT_MS`、`BARGE_IN_GRACE_MS`），不是設定鍵：它們描述的是人的行為，不是機器的差異。

**為什麼暫停是「停止寫入」而不是殺掉播放器。** 殺掉就丟掉緩衝裡的音訊，恢復只能重播或從猜的位置接（重播聽起來像機器人，用猜的會從字中間開始）。停止寫入則完全不丟資料：管線裡的樣本留在玩家的緩衝裡，恢復時從下一個切片繼續，聽起來就是「停一下、接著講」。

**這只有在緩衝夠小時才成立。** 停止寫入到真的安靜，等於「埠裡積著的音訊」。Linux 的做法是把 OS 管線縮到 4 KiB 並把 `aplay` 的緩衝設成 150 ms，本機實測從 1.88 s 降到 **0.17 s**；macOS 沒有 `F_SETPIPE_SZ`（管線固定 64 KiB，見 ADR-0023），所以改用 miniaudio 的 pull 模型：佇列 3 個 20 ms period ＋ 裝置緩衝 40 ms，上界約 100 ms。兩者都由 `playback_buffer_ms` 量出來，不是假設。代價是句子之間只剩約 0.1–0.2 s 的餘裕吸收合成延遲；若實機聽到句子接縫有斷音，先調大佇列深度再量。

**播放時間軸要一起暫停。** `PlaybackGate.hold()` / `resume()` 把截止時間凍結再平移，否則暫停 1.5 s 之後麥克風會提早開，把答案的尾巴收進去。

**恢復不送任何訊息。** 沒有 `turn.cancel`，沒有 `speech.report`：對核心而言這一回合從來沒被打斷，模型也不需要知道自己停過。核心端因此不需要改。

**恢復也要把「那句話」丟掉。** 暫停期間超過門檻的音框照樣餵進辨識（真插話時那就是使用者的第一句），所以誤判會留下半句話在管線裡。`end_silence_ms`（1200）比恢復視窗（1500）短，代表在 `aec` 模式下它**可能先完成一個語句**；等播放結束、麥克風全開，那個殘字就變成一個使用者訊息（實測：一聲「為」變成一個回合）。兩道防線：

1. `pipeline.feed()` 在暫停期間回傳語句時**不送出**，只記一行 debug。那是誤判的碎片，不是使用者要說的話。
2. 恢復時呼叫 `pipeline.discard()`：清掉 VAD、部分稿、pre-roll 與辨識器裡的音訊。否則殘留的音訊會在播放結束後補完，變成一個沒人講過的回合。

確認（commit）時**不**做這兩件事：那時管線裡的音訊就是使用者真的要說的話。

**已知的代價。** 使用者若在插話中途停頓超過 1.5 s，播放會在他思考時續上——這是選出來的取捨：咳嗽誤判不再吃掉整個答案，代價是長時間的停頓會被當成誤判。


**取消時 stderr 要安靜。** 中斷時我們先關掉 ffmpeg 的輸出管線，它下一次送封包就失敗，並印一整串 `Error submitting a packet to the muxer: Broken pipe`。那是取消的正常路徑，不是故障，所以不分模式、永不印。真正的解碼失敗（整段讀完但 ffmpeg 非零退出）只在 `--debug` 印一行 `tts: ffmpeg failed (...)`：一般情況使用者只會聽到沒有聲音，解釋留給旗標。

`edge_tts` 的非同步產生器必須在自己的事件迴圈裡 `aclose()`；留給 `asyncio.run` 結束後才回收，aiohttp 會留下一個沒人關的 session，下一個迴圈收尾時印 `Unclosed client session` 與 `Task was destroyed but it is pending`。那兩則是**我們自己的洩漏**，所以修因（`aclose()`）之外還在一般模式把這兩個特定訊息濾掉（`_quiet_teardown_noise()`）：只濾這兩個字串，其他 asyncio 錯誤照常顯示，`--debug` 下則全部保留。

## 插話判定：三種模式，兩種門檻

`barge_in` 只有三個值（`config.BARGE_IN_MODES`）：`half-duplex`、`aec`、`door`。它回答的是「播放中要不要收音」，第二個問題「憑什麼判斷是使用者」由模式自己決定。

| 模式 | 播放中收音 | 判定依據 | 餵給辨識 | 成立條件 |
| --- | --- | --- | --- | --- |
| `half-duplex` | 不收音，整段丟棄 | 無 | 無 | 任何環境（預設） |
| `aec` | 收音 | AEC 後殘餘的比值：`EchoGate`（`residual_ratio=0.35`、`floor=0.01`） | 全部（殘餘已乾淨） | 沒有回音路徑，或校正 ERLE ≥ 30 dB |
| `door` | 收音 | AEC 殘餘 > `barge_in_door`（校正量到的「殘餘回音 × 2」，+6 dB） | **只有超過門檻的音框** | 有回音路徑但 ERLE < 30 dB |

**每一種狀態判哪條訊號、門檻是多少**（這張表是權威；前面的模式表只說「用哪個 gate」）：

| 狀態 | 判哪條訊號 | 門檻 | 低於門檻時 |
| --- | --- | --- | --- |
| 沒在播放（一般對話） | 原始 `near_rms` | `vad_threshold` | 不算語音；端點用低能量 1200 ms ＋ 文字穩定 300 ms |
| `half-duplex`，播放中 | 不判 | — | 整個音框丟棄，不進辨識 |
| `aec`，播放中、未暫停 | AEC 殘餘 | 殘餘 > `EchoGate.floor`（0.01）**且** > `near_rms × 0.35` | 丟棄；不進辨識 |
| `aec`，暫停後 | AEC 殘餘 | `vad_threshold` | 丟棄 |
| `door`，播放中、未暫停 | AEC 殘餘 | `barge_in_door` | **不進辨識**（ADR-0016 的「不餵」） |
| `door`，暫停後 | AEC 殘餘 | `vad_threshold` | 進辨識但不計數 |
| `--headphones`（`aec=false`） | 原始 `near_rms` | `vad_threshold` | 丟棄 |
| `--wav` 檔輸入 | 不判 | — | 全部進 |

兩個模式的**暫停後**都改用 `vad_threshold`（2026-12-03 起 `aec` 也比照）：暫停成立代表使用者已經在講，比值 gate 會把「比剛才的尾巴小聲」的正常語音判掉（`residual / near` 在雙講時偏低），絕對音量沒有這個問題。`door` 另外多一條：暫停前低於門檻的音框不得進辨識，`aec` 沒有這條（它把每一幀都餵給辨識）。

時間上的門檻：連續 200 ms 超門檻才暫停；累積 500 ms **且辨識有文字**才成立；最後一個超門檻音框後安靜 1500 ms 才恢復。這三個是程式常數，不是設定鍵。

兩點必須寫死的理由：

- **`aec` 的判定只能用殘餘。** AEC 對 soundbar 寬頻回音只有 1.5–1.7 dB（實測），原始音框會讓助手在第 2 個音框就自打斷（見 `operations/calibration.md` §9）。`aec = false` 時不得走 `EchoGate`：殘餘等於近端，比值幾乎恆真，門檻會退化成 `near_rms > floor=0.01`，比 `vad_threshold` 嚴格約 1.6 倍，靈敏度悄悄變成另一個值。`--headphones` 正是這條路徑，直接用 `near_rms > vad_threshold`。
- **`door` 的門檻套在殘餘上，而且門檻本身也是量出來的。** 校正第 2 步除了 ERLE，還量「AEC 之後自己的回音剩多少」（`echo_residual_rms`），`barge_in_door = 殘餘回音 × 2`（+6 dB）。這比舊版「原始回音 × 4」誠實：喇叭大聲時殘餘也大、門檻跟著高；喇叭小聲時殘餘小、門檻跟著低，不會因為播放音量換了就失準。2 倍的餘裕吸收的是「校正的兩條時間軸是對齊的、現場靠參考緩衝」那個差（實測約 4 dB）。門檻仍然綁在校正當時的播放音量與 AEC 品質上，兩者任一改變就要重跑第 2 步。

**`door` 的核心是「不餵」——但只在暫停之前。** 播放中、尚未暫停時，低於門檻的音框不得進入 `pipeline.feed()`：回音在這個房間只比使用者小 2 dB，餵進辨識等於叫助理把自己的句子寫成使用者的訊息。暫停成立（播放器在 20 ms 切片邊界停止寫入）之後，判定**立刻**切回 `vad_threshold`，計數與餵入都用它；緩衝裡剩下約 0.2 s 的助理聲音會一起進辨識（ADR-0016）。不切換的話，每一幀低於 door 的正常語音都會讓 `burst_ms` 歸零，短句永遠湊不滿 500 ms（實測：0.64 s 的「说中文」只累積到 256 ms）。`aec` 模式沒有「不餵」這條，它每一幀都餵；但暫停後同樣改用 `vad_threshold`，理由與 `door` 相同：比值 gate 在雙講時會被自己剛才的尾巴壓低，使用者的正常音量反而過不了。

`door` 模式下 AEC 一定要啟用：判定判的就是它的輸出，沒有殘餘就沒有門檻。`ERR-AUD-007`（消音器不可用）在這個模式的下場是降級 `half-duplex`，不是「改用原始音框」——`ReferenceBuffer` 不存在時，殘餘等於收音，門檻會退化成絕對音量。`--headphones` 走的是另一條路（`aec` 模式、`aec = false`、`near_rms > vad_threshold`），兩者不得混用。

判定順序：

| # | 步驟 | 條件 |
| --- | --- | --- |
| 1 | 丟棄 | `far_active && barge_in == half-duplex` → 丟棄，不判定 |
| 2 | AEC | `far_active && aec 可用` 時對每個 10 ms 幀做 `apply_to_chunk()` |
| 3 | 門檻 | `aec` 且 AEC 有實際作用 → `EchoGate`；`door` → `near_rms > barge_in_door`；其餘（含 `--headphones`）→ `near_rms > vad_threshold` |
| 4 | 持續時間 | 連續 `user_speech` 累積 ≥ `BARGE_IN_SPEECH_MS`（200 ms）才成立 |
| 5 | 餵入 | `door` 且 `user_speech` 為假 → 丟棄該音框、`speech_ms = 0`；暫停中且尾巴已過 → `user_speech` 改由 `vad_threshold` 決定，音框照常餵 |

降級：`barge_in = door` 但 `calibration.toml` 沒有正的 `barge_in_door`，或值不合法 → `half-duplex` 並記 warning（設定不該讓助理起不來）。AEC 在播放中失效（`ERR-AUD-007`）→ `half-duplex`。

`door` 的代價寫清楚：使用者在播放中開口，第一段（200 ms 的判定窗 + 取消延遲）不會進辨識，所以句子開頭會被切掉；尾巴過後的部分會完整餵入（ADR-0016）。切點由 `speech.report` 回報，不假裝完整。


## 切點回報：已播完，不是已寫入

`speech.report.heard_chars` 的定義是「使用者實際聽完的字元數」。前端要維護的東西：

| 狀態 | 內容 |
| --- | --- |
| `SpeechItem` | `(turn_id, text, cum_chars)`；`cum_chars` 是該句結束時，**本回合 `display_text`** 的累計字元數 |
| `narration` 項目 | `cum_chars = None`：播報句不屬於任何 `display_text`，永不推進計數 |
| `job.report` 項目 | `cum_chars = len(text)`：報告回合的文字只經這個事件一次送達，它就是該回合的 `display_text`。漏掉這條，報告的切點永遠是 0，模型會以為整份報告沒講出去而重講 |
| 預計播完時刻 | 由 `PlaybackGate` 的時間軸給：`mark()` 回傳該句的結束時刻。它已經吸收了聲卡緩衝與反壓（見下節），不需要第二個常數 |
| 已播完 | `end_monotonic <= now()`；正在播的那一句算 0，因為不確定使用者聽到多少 |
| `heard_chars` | 最後一個已播完句子的 `cum_chars`；沒有則 0 |
| 被丟棄的句子 | 記住它屬於哪個回合；該回合的播放排空後送一筆 `truncated` 回報 |
| 洞口 | 被丟棄那句話的**起點**（`cum_chars - len(text)`）。`heard_chars` 一律夾在洞口，不得越過它 |

洞口一定要夾在「起點」而不是「終點」：夾在終點等於告訴模型那句話使用者聽過了，而它正是唯一沒被聽見的一句。寧可讓模型重講一句，也不要它以為講過。

**narration 也要帶回合。** 播報句有自己的 `turn_id`（事件上有），插話落在 ack 上時切點要算在該回合，不能算到前一個回合，也不能什麼都不報。`cum_chars=None` 只表示它不推進 `display_text` 的計數。

**切點在插話當下凍結。** 從插話成立到報告送出之間，同一回合後面的句子可能還會被記錄；`request()` 一呼叫就把數值定住，之後只取最小值，切點不得往前跑。

**最後播完的回合要留一手。** 句子播完之後、裝置緩衝還在響的這段時間（約 1.8 s），插話仍屬該回合。若帳本在句子播完的下一幀就把它刪掉，`request()` 會重建一個空狀態並回報 `heard_chars=0`——模型於是以為自己什麼都沒講。因此**最近一個播完的回合**要保留到：下一個回合的第一句進到播放器、或它的報告送出、或追蹤上限把它擠掉。任何時刻最多只有一個「殘留回合」，帳本大小因此仍有界。

**帳本跨執行緒，因此要有一把鎖與單一寫者。** speak thread 寫入 `(cum_chars, end_monotonic)`、標記被丟棄的回合；capture thread 讀它來組 `speech.report`（它是唯一寫 socket 的執行緒）。讀寫都走同一個 `PlaybackLedger`，不得各自維護一份計數。

三個回報時機：

| 情況 | `reason` | 行為 |
| --- | --- | --- |
| 插話 | `barge_in` | 由 `_handle_interrupt()` 處理：先送 `turn.cancel`（若回合仍在執行），再送 `speech.report` |
| 佇列滿而丟棄新句 | `truncated` | capture thread 在該回合的**播放排空**後送；`heard_chars` 自然停在最後排入且已播完的句子 |
| 正常播完 | `complete` | 可省略；省略即代表 `heard_chars == len(display_text)` |

「播放排空」是三個條件同時成立：`speech` 空、`ready` 空、合成器手上沒有 item（REQ-VOICE-024）。只看 `speech.empty()` 在兩階段之後會提早為真：句子可能已經離開 `speech`，還在合成的路上。

關鍵差異：把「寫進播放器」當成「聽到了」會高估最多 1.9 秒（兩句），而這正是模型最會誤判的地方——它會以為自己講過一句使用者從沒聽到的話，於是永不重講。用預計播完時刻就沒有這個偏差。

**delta 掉了怎麼辦。** `assistant.delta` 是 bus 上唯一可丟棄的事件（訂閱佇列滿 256 筆時丟頭）。前端在收到 `assistant.end` 時比對：自己拼出的文字必須是 `display_text` 的前綴。不是前綴就代表位移不可信，該回合**不送** `speech.report`——回退到今天的行為（下一回合看到完整 `spoken_text`）。寧可沒有切點，也不要錯的切點。

**已知誤差。** `heard_chars` 是字元位移，不是「唸出來的字數」：`sanitize_for_speech` 整段省略的程式碼區塊仍會被算成聽到（上限一句，且那類內容本來就會用替代句說明）。**400 字截斷不算在內**：截斷時合成階段會 `mark_truncated()`，洞口夾在該句起點，因此那一段一律不算聽到（REQ-VOICE-019）。不夾在「截斷點」是因為 sanitize 不保值——數字會展開、連結與程式碼會替換——sanitized 字串裡的位移無法映回 `display_text`；夾在句首是唯一不會高估的方向。

## 待播佇列上限

`speech` 佇列目前無界。合成比播放快（Edge 首塊 0.74 s、整句 0.91 s），所以佇列只會在長回答時累積，而累積的代價是延遲：使用者聽到的內容離模型當下的答案越來越遠。

| 決定 | 內容 |
| --- | --- |
| 上限 | `[audio] speech_queue_max`，預設 8 句 |
| 滿了之後 | **丟棄新句子**，不丟最舊。丟最舊會在回答中間留下靜音洞，`display_text` 卻還有那句；丟新的等於回答在落後處自然結束——**只有佇列從此不再排空時才成立**。實務上佇列會在回合中途排空（一次工具呼叫就夠久），後面的句子照樣播，洞因此可能落在回答中間。所以丟棄時要記下洞口（見「切點回報」），回報一律夾在洞口 |
| 回報 | 播放排空時送 `speech.report{reason:"truncated"}`；警告一次，遵守 `\r` 提示行的輸出紀律 |
| 回報者 | capture thread（同一把帳本鎖），不是 speak thread——後者不持有 socket |
| 不受影響 | 正在播的那一句（已經取出佇列），以及 `narration` 的 ack（通常只有一句、且在回答之前） |

最容易被截斷的是報告回合：合併報告加來源子句是全系統最長的一段，而且只有一個 `job.report` 項目。因此佇列上限的判定必須對 `job.report` 也成立，且截斷回報的 `turn_id` 要是該報告回合。

`ready` 不是這條上限的一部分：它的深度固定 1（`READY_DEPTH`），滿了是反壓，不是截斷，不記洞、不警告。把兩個佇列混成一個上限，會讓每次播放器落後都產生一個假的 `truncated`。

## AEC 參考訊號

參考緩衝有四個缺陷，任何一個都足以讓 AEC 的判定失去意義。前三個是取樣率與生命週期，第四個是幀對齊：

| 缺陷 | 現況 | 修正 |
| --- | --- | --- |
| 取樣率不符 | 推入的是播放樣本（Edge／Kokoro 24 kHz），讀出的是 16 kHz 幀；參考時間軸跑得比擷取快 1.5 倍 | `ReferenceBuffer(rate)` 自帶目標率，`push(samples, src_rate)` 在推入時重採樣 |
| 無上限 | `deque` 無界，`clear()` 從未被呼叫；每則答案的尾巴會變成下一則的參考 | 上限 3 s（目標率），**從尾端**丟（頭端是麥克風正在聽的那一段）；播放排空與中斷時清空 |
| 無狀態重採樣 | 既有的 `wavfile._resample` 是整段線性重採樣，逐塊使用會在接縫處斷裂 | 保留跨塊相位與最後一個樣本的串流式線性內插；比例＝`src_rate / rate` |
| 幀對齊 | `apply_to_chunk()` 對 512 樣本音框跑 `range(0, 512, 160)`＝4 幀，每幀讀 160 個參考樣本，共消耗 **640** 個，卻只回傳 512 個；參考時間軸因此比擷取快 **1.25 倍** | 以跨音框的 carry 把擷取補齊成整數個 10 ms 幀；每處理一幀才讀 160 個參考樣本；輸出長度仍等於輸入長度 |

第四項是實質的 bug，不是設計取捨：即使把 24 kHz 重採樣修好，只要這個 1.25 倍還在，`aec_delay_ms = 1100` 的意義就被吃掉，ERLE 數字不可重現。**判準寫成不變量**：每處理 N 個擷取樣本，恰好消耗 N 個參考樣本。

**參考緩衝代表的是「已寫入、尚未被聽到」的那一段。** 推入發生在寫入播放器時，讀出發生在擷取時；只要兩者速率相同（上一段的不變量），緩衝長度就穩定在 `aec_delay_ms` 左右的量，FIFO 的頭端就是麥克風當下聽到的內容。串流路徑目前把整句寫完才 `push`，等於在合成期間餵給 AEC 一段全零的參考——必須改成**每寫一個 chunk 就推入該 chunk**，與非串流路徑（先推再寫）一致。

**所以 `aec_delay_ms` 是提示，不是硬校正。** 緩衝的長度本身就是寫入到聽見的延遲，配對時已經對齊；`aec_delay_ms` 交給 AEC3 當初始估計，剩下的由它的內部延遲估計吸收。校正現在也是這樣量：先把擷取位移到與刺激音對齊、提示給 0，再算 ERLE（`operations/calibration.md` §12）。把 1.2 s 的原始峰值當提示會讓同一段錄音在 0.7–18.4 dB 之間跳。

**跨音框 carry 也要收尾。** `process_chunk` 每次最多留 159 個擷取樣本與 159 個已清理樣本，串流結束時要 `flush()` 出剩下的已清理樣本，接到 `pipeline.finish()` 之前，否則最後 10–20 ms 從未進入辨識。另外 AEC 從「播放中」回到閒置時要 `mark_idle()` 把 carry 歸零，並在清空參考緩衝的同一條路徑上呼叫：殘留的上一句尾巴不得接在下一句前面。這兩個動作都在**播放側**（gate 關閉、插話）觸發，不在擷取側的旁路分支——那條分支在真實 session 中不會執行。

**不改播放取樣率。** 把 Edge 的 ffmpeg 直接轉成 16 kHz 看起來更簡單，但它同時決定裝置埠的率、`PlaybackGate` 的除數、`synthesize()` 的第二個 ffmpeg、以及 `Spoken.sample_rate` 選喇叭的邏輯——四個耦合點，換來的好處只是省一次重採樣。播放品質用 24 kHz，參考在邊界轉換。

**已知風險**：線性內插在 24k→16k 上不是理想的抗摺疊濾波器，8 kHz 以上的殘餘會摺進頻帶。驗證方式不是推論，是量測：修正後 loopback 抑制量不得低於既有的 82.2 dB，房間合成音不得低於 36.2 dB。低於就是重採樣要換成多相濾波。

## 使用者的狀態提示

半雙工是預設：回答播放期間麥克風是關的，使用者從畫面上看不出它何時重開。因此 `session` 只印三種固定行，全部在麥克風模式下（`--wav` 或 `--out` 不印）：

| 時機 | 文字 | 理由 |
| --- | --- | --- |
| 啟動，載入引擎與模型之前 | `starting voice engine...` | 這段可能數秒，沒有這行畫面是全空的 |
| 收到第一幀音訊（裝置已開） | `listening - talk now (Ctrl-C to quit)` | 使用者唯一能知道麥克風已開的信號；太早印會在裝置開啟失敗時說謊 |
| 播放結束且該回合已結束 | `listening - your turn` | 麥克風剛重開；錯過它，使用者只能猜 |

確認語（ack）的播放結束時回合仍在執行，那時**不得**出提示——答案還會再來，提示會誘發中途插話。判定條件寫成 `should_cue_turn(turn_active, pending_speech)`。

### 顯示層

`session` 與 `listen` 路徑的提示、partials、串流回答、`warning:`、`[HH:MM:SS.mmm]` 除錯行全部經過 `audio/display.py` 的 `terminal`（一個 `Display` 實例）。`_session()`、`_read_events()`、`_speak_loop()`、`pipeline.py`、`tts_edge.py` 都不得直接寫 `sys.stdout`／`sys.stderr`。`say`／`transcribe`／`compare`／`calibrate` 的一次性輸出仍直接 `print`：它們只印一次，沒有未結束的行。

原因有兩個，都不是整齊：

1. **partial 是累積字串**。每次更新都重印整段，一段十秒的話會在畫面上留下十幾條幾乎相同的行，把 `you ›` 推走。只印新增的部分，一句話就只佔一個段落。
2. **兩種未結束的行不能同時存在**。回答與 partial 都會停在半行；partial 在回答串流中到達時要讓位，不能接到回答後面。

| 方法 | 行為 |
| --- | --- |
| `line(text)` | 追加一整行；先收尾任何未結束的行 |
| `chunk(text)` | 串流回答的一段，不換行 |
| `end(text)` | 接上最後一段並換行 |
| `stream(text)` | 只寫 `text` 相對上一次新增的部分，不換行（partials） |
| `streaming_partial` | 目前是否有一條 partial 行未收尾 |
| `close()` | 收尾；由 `_session()` 的 `finally` 呼叫，避免 shell prompt 接在未結束的行尾 |

規則：

1. **partial 只印增量**。`stream(text)` 的參數是完整累積字串；記住上次全文，只寫後綴。前綴由呼叫端給（`you › `），顯示層不知道誰在說話。重複的更新寫零個字。
2. **辨識器改寫前綴時不重印**。`text` 不是上次全文的前綴（`VIST` → `LIST`）時，已印出的字保留，記錄對齊到新字串，下一次從新位置接。更正一個字母不值得重印一整段。
3. **partial 讓位給回答**。回答的串流行開著時，`stream()` 直接丟棄這次更新：不接在回答後面，也不把句子切斷。`aec`／`door`／`--headphones` 播放中仍在收音，這條路徑真的會走到。
4. **兩種行不能混**。`chunk()` 遇到開著的 partial 行先補 `\n` 收尾；`line()`、`end()` 同理。任何方法都不會把 partial 接進回答。
5. **定稿不重印**。`_send_input()` 若這一輪有 partial 行（`streaming_partial`），只補換行；沒有 partial（短句）才整行輸出 `you › …`。`listen` 的逐句輸出走 `_finish_or_line()`，規則相同。
6. **只有一把鎖**。所有方法共用；私有收尾不重入鎖。
7. **不做游標控制**。沒有 `\r`、`\033[K`、寬度計算、節流、`SIGWINCH`。終端自己折行；這一層只決定「這一段是不是新的」與「要先換行嗎」。

被取代的程式碼：`CLEAR_LINE`、`PARTIAL_LINE_OPEN` 與後來的寬度感知 `live()` 都刪除；partial 由 `stream()` 取代。`_partial`、`_send_input`、`_cue`、`_warn`、`_dbg` 改為呼叫 `terminal`；`pipeline.py` 的 `[start]`／`[finalize]` 與 `tts_edge.py` 的 `tts: ffmpeg failed` 也改走它——它們原本每句都會插進 partial 行。`frontends/cli.py` 的 `assistant.delta` 有同類缺陷，但不在本輪範圍。

**開麥時間怎麼算**。`PlaybackGate` 只追一條時間軸：串流合成每收到一個 chunk，就以「樣本數 ÷ 取樣率」推進；非串流引擎用 `Spoken.duration_s`。開麥時刻 = 時間軸終點 + `playback_margin_ms`，沒有第二個常數。

這條時間軸之所以就是播放結束時刻，是因為播放路徑會反壓：埠的佇列與裝置填滿後 `write()` 就阻塞，所以寫入時間軸不會跑在聲音前面。實測（2026-11-19，本機）：5 s 音訊寫入耗時 3.17 s、緩衝 1.83 s，時間軸終點 5.00 s；2 s 音訊耗時 0.11 s、緩衝 1.89 s，終點 2.00 s。2026-11-25 起 Linux 後端把 OS 管線縮到 4 KiB、`aplay` 的緩衝設為 150 ms，同一個量測變成 0.17 s；macOS 後端（miniaudio，ADR-0023）以「佇列 3 個 period ＋ 裝置緩衝 40 ms」得到同一條反壓性質，數字待量。

因此**不要**再加「裝置落後量」這種常數：管線裡已經有緩衝（舊值約 1.85 s，現值約 0.17 s），再加一個就是純粹多等。真正會出錯的是把緩衝量放進 `mark()` —— 串流合成每個 chunk 都呼叫它，每框加 0.2 s 的話，43 個音框的答案會多關麥 8.6 s。

| 設定 | 預設 | 意義 |
| --- | --- | --- |
| `[audio] playback_margin_ms` | 200 | 時間軸終點之後多等多久才開麥；播放相關的唯一時間可調項 |
| `[audio] speech_queue_max` | 8 | 待播句子上限（句）；超過丟棄新句並回報 `truncated` |
| `[audio] voice_policy` | `zh` | `zh`（全部用 `edge_voice_zh`）或 `auto_turn`（每回合依第一段非空白顯示文字判斷，ADR-0020） |
| `[audio] tts_timeout_ms` | 15000 | 單次合成的截止時間；逾時丟棄該句、`ERR-AUD-008`（REQ-VOICE-023） |
| `[audio] edge_pad_lead_ms` | 200 | `zh-CN-YunxiNeural` 實測開頭靜音 0.16–0.35 s；換聲音或語速後必須重新量測（ADR-0021） |
| `[audio] edge_pad_tail_ms` | 900 | 同上，尾巴 0.74–0.86 s。宣告值是搜尋預算，不是固定剪掉量 |
| `barge_in`（寫在 `.mind/calibration.toml`，不是 `mind.toml`） | `half-duplex` | `half-duplex` / `aec` / `door`；未知值回退 `half-duplex` 並記 warning |
| `barge_in_door`（同上，`barge_in = door` 才有作用） | 無 | 播放中要壓過的能量門檻；由第 2 步寫入。缺值或非正數 → 回退 `half-duplex` 並記 warning |

`barge_in` 與 `barge_in_door` 是唯一不受「未知鍵即拒絕啟動」約束的值：它們由 `mind-audio calibrate` 機器寫入，換機器或手改後不該讓助理起不來。曾存在的 `transcript` 已移除（它沒有行為，只是名字）；舊檔案若含該值，回退 `half-duplex` 並記 warning。

新增的四個鍵（`voice_policy`、`tts_timeout_ms`、`edge_pad_lead_ms`、`edge_pad_tail_ms`）必須同步 `mind.toml.example`：未知鍵會被拒絕啟動（REQ-SYS-008），而 `.example` 是使用者複製的來源。

`mind-audio calibrate --yes` 會量緩衝量、印出來並寫進 `calibration.toml` 的 `playback_buffer_ms`（本機現值 0.17 s；2026-11-19 縮管線之前是 1.86 s）。這個數字**每臺機器都不同**（音效卡、PipeWire／PulseAudio 設定都會改變它），所以它屬於校正而不是程式碼常數。開麥判定**不讀它**：時間軸已經吸收了它，讀進來只會重複計算。它的用途是讓人看見那條時間軸為什麼可信，以及換機器後差異有多大。

校正分成三個可獨立執行的步驟（`mind-audio calibrate [1-3|名稱]`，見 `operations/calibration.md` 第 10 節）：

| # | 步驟 | 對應設定 |
| --- | --- | --- |
| 1 | `noise` | `vad_threshold` 的下限 |
| 2 | `echo` | `aec_delay_ms`、`speech_level_rms`、`echo_residual_rms`、`echo_erle_db` → `barge_in`、`barge_in_door` |
| 3 | `buffer` | `playback_buffer_ms` |

每個步驟只覆蓋它量到的欄位；`echo_path`、`vad_threshold`、`barge_in`、`barge_in_door` 只在相關量測這次跑過時重算，否則保留檔案裡的值。第 2 步另外印出 `barge-in door`（殘餘回音 + 6 dB），也就是使用者要壓過才能插話的音量；這個數字只用原始回音，不經 AEC，避免把不穩定的 ERLE 帶進門檻。

`mark()` 必須在 `speaker.write()` **之前**呼叫。

**除錯模式**。`mind-audio session --debug`（或 `MIND_AUDIO_DEBUG=1`）把每一行加上 `[HH:MM:SS.mmm]` 時間戳，輸出：載入的 `barge_in`／`vad_threshold`／`aec_delay_ms`／`playback_margin_ms`、引擎啟動、socket 連上、第一幀、**語音起點**（`speech started`，附當下的 `playback_active`）、每個定稿語句（從起點到定稿的秒數，含 `end_silence_ms` 的 hangover、字數、partials、`playback_active`）、送給 daemon、`turn.start`／`turn.end`、首字、TTS 合成與音訊長度、播放結束開麥。

判讀方式：若某個 utterance 的 `playback_active=True`，那就是它聽到了自己 —— 這是判斷「該不該開 barge-in」的唯一可靠證據，不要用 ERLE 推論（見 OPEN-8）。

提示是前端行為，不新增協定事件：`audio.state` 仍未實作，提示不依賴它。

提示文字一律英文：程式碼內的字串（含 UI 文字、log、錯誤）不用中文，只有模型輸出與 `sanitize_for_speech` 的替代詞是中文，因為那些是講給使用者的內容。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-AUD-001` | 裝置無法開啟 | 回報核心，降級純文字 |
| `ERR-AUD-002` | 模型載入失敗 | 同上，指出缺哪個檔 |
| `ERR-AUD-003` | 裝置遺失（macOS 後端拋 `MiniaudioError`、裝置被關閉，或 generator 連續拿不到樣本；Linux 後端是播放器行程結束） | 丟棄播放器（`_SpeakerSlot.discard`）、下一句重開、記一次 warning；不重播被切的那句 |
| `ERR-AUD-004` | 行程崩潰 | 核心 5 s 內偵測，降級（**未實作**） |
| `ERR-AUD-005` | 待播佇列達 `speech_queue_max` | 丟棄新句、警告一次，排空時回報 `truncated`；不中斷播放 |
| `ERR-AUD-006` | `speech.report` 的 `turn_id` 不存在或非 assistant 回合 | 忽略並記 warning；不得因此產生記錄或事件 |
| `ERR-AUD-007` | 參考緩衝的來源率未知或為 0，或 AEC 在播放中失效 | 停止推入參考，記 warning，本 session 降級為 `half-duplex`（丟棄播放中的收音），並**清除任何暫停中的插話並重設仲裁器**（否則 watchdog 會一直 hold，播放器不續播、麥克風不開）；下次啟動提示重新校正；不得用「沒有 AEC 的殘餘」繼續判定 |
| `ERR-AUD-008` | 單次合成失敗、逾時（`tts_timeout_ms`），或整段音檔只剩靜音 | 丟棄該句、`mark_truncated()`、記一次 warning；合成執行緒存活，下一句照常合成。`unverified` 的部分：逾時在真實網路卡死下的行為（`tts_edge.stream()` 的 ffmpeg 子行程要一併終止） |
| `ERR-AUD-009` | 單次欠載：generator 要的樣本比佇列多（裝置還在，只是播放落後） | 補靜音、記一次 debug 或 warning（同一 session 只警告一次）、不重播、**不**丟棄播放器；與 `ERR-AUD-003` 的差別是裝置還活著 |

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 首音 ≤2.0 s | 實機（量測） | T-AUD-01 |
| 插話 300 ms 內喇叭靜音 | 實機 | T-AUD-02 |
| partial 不觸發回合 | 整合 | T-AUD-03 |
| 電視誤觸 ≤1/30 min | 實機（錄音重放） | T-AUD-04 |
| 播放中自身回音觸發 0 次 | 實機 | T-AUD-05 |
| 崩潰降級 | 整合 | T-AUD-06 |
| 純中文語句明確拒答 | 整合 | T-AUD-07 |
| 提示只在回合結束後出現 | 單元 | T-AUD-08 |
| 開麥時間不隨音框數膨脹 | 單元 | T-AUD-09 |
| 播放緩衝量可量測且寫入會反壓 | 實機 | T-AUD-10 |
| 寫入在一個切片內回應取消 | 單元（假 sink） | T-AUD-11 |
| 取消後 `interrupt` 只有一個清除者、閒置期不殘留 | 單元 | T-AUD-12 |
| 串流產生器關閉不殺掉 speak thread | 單元（假產生器拋 `TimeoutExpired`） | T-AUD-13 |
| 插話判定使用 AEC 後殘餘訊號 | 單元（合成近端＋回音） | T-AUD-14 |
| `heard_chars` 只計已播完的句子 | 單元（假時鐘） | T-AUD-15 |
| 佇列滿時丟新句並回報 `truncated` | 單元 | T-AUD-16 |
| 參考緩衝重採樣後時間軸與擷取一致 | 單元 | T-AUD-17 |
| 參考緩衝上限與排空清除 | 單元 | T-AUD-18 |
| AEC 修正後 ERLE 不低於基線 | 實機 | T-AUD-19 |
| 每消耗 N 個擷取樣本恰好讀 N 個參考樣本（含 512 樣本音框） | 單元 | T-AUD-20 |
| 佇列已空時插話仍會停播並回報 | 單元（假 sink＋假時鐘） | T-AUD-21 |
| 報告回合的切點不是 0（`job.report` 推進計數） | 單元 | T-AUD-22 |
| delta 遺失時不送 `speech.report` | 單元（`assistant.end` 與本地字串不符） | T-AUD-23 |
| 串流路徑每寫一個 chunk 就推入參考 | 單元 | T-AUD-24 |
| AEC 失效時本 session 降級半雙工 | 單元 | T-AUD-25 |
| 未知 `turn_id` 的回報被忽略 | 單元 | T-AUD-26 |
| partial 只印新增的字 | 單元 | T-AUD-38 |
| 重複的 partial 寫零個字 | 單元 | T-AUD-39 |
| 辨識器改寫前綴時不重印，下一次從新位置接 | 單元 | T-AUD-40 |
| partial 在回答串流中讓位 | 單元 | T-AUD-41 |
| 回答開始前先收尾開著的 partial 行 | 單元 | T-AUD-42 |
| 並發寫入不交錯 | 單元（兩執行緒） | T-AUD-43 |
| 一句話在畫面上只佔一個段落 | 實機 | T-AUD-44 |
| 四位數小數、前導零、超長數字都能念且不拋錯 | 單元 | T-AUD-72 |
| 單句 sanitize 失敗不終止 speak thread | 單元 | T-AUD-73 |
| `close()` 收尾 partial 行，`streaming_partial` 隨之清除 | 單元 | T-AUD-45 |
| 擷取期間不開播；釋放後 100 ms 內開始合成 | 單元（假 sink＋即時假 TTS） | T-AUD-55 |
| 說話中到達的報告在半雙工下不開播，輸入不被吃掉 | 整合 | T-AUD-56 |
| `input.state` 只送邊緣，順序為 `input.text` → `capturing=false`；三條「沒有 `input.text`」的結束路徑（插話被拒、`discard()`、串流結束）都送 `false` | 單元 | T-AUD-57 |
| pause 之後正常音量立刻計入並餵進辨識 | 單元（假 sink＋替身 ASR） | T-AUD-60 |
| 224 ms 咳嗽 ＋ 約 200 ms 緩衝回音仍低於 500 ms | 單元 | T-AUD-61 |
| 有字但 burst 384 ms：不成立、文字丟棄（維持的規則） | 單元 | T-AUD-62 |
| 成立後遲到的 delta 不顯示、不排 | 單元 | T-AUD-63 |
| 成立後 `assistant.end` 尾句不播，切點仍回報 | 單元 | T-AUD-64 |
| 已切回合 `turn.end` 後新回合照播，舊的一句都不播 | 單元 | T-AUD-65 |
| 連續兩次插話互不污染 | 單元 | T-AUD-66 |
| 暫停時答案已播完（≤50 ms 競態）：不丟棄片段 | 單元 | T-AUD-67 |
| `half-duplex` 播放中說話：不暫停、不取消、不進辨識 | 單元 | T-AUD-68 |
| 成立後第二句以新答案重新判定 | 單元 | T-AUD-69 |
| 暫停落在答案最後 0.3 s（`PlaybackGate` 注入時鐘） | 單元 | T-AUD-70 |
| 已切回合的 `narration` 不播；其他回合的進度句不受影響 | 單元 | T-AUD-71 |
| 等待中的項目遇到 `cancel` 即丟棄，不排到插話後播出 | 單元 | T-AUD-58 |
| 擷取狀態卡住超過 `CAPTURE_HOLD_MAX_S` → 放行並記一次警告 | 單元（假時鐘） | T-AUD-59 |
| 同一回合的 `ack`、答案與 `job.report` 用同一個聲音；引擎不看文字換聲音 | 單元（假引擎記錄 voice） | T-AUD-91 |
| `voice_policy=auto_turn`：以該回合第一段非空白顯示文字決定；`progress` 用 session 預設 | 單元 | T-AUD-92 |
| 頭尾修剪只剪低於門檻的樣本、不超過宣告上限、前後保留 guard | 單元（合成訊號） | T-AUD-93 |
| 整段靜音的 clip 不寫入、不記錄切點、回報 `truncated` | 單元（假引擎回靜音） | T-AUD-94 |
| 第 N 句播放時第 N+1 句已在合成；首音不因加入階段而變慢 | 單元（假引擎＋假 sink） | T-AUD-95 |
| 插話時 `ready` 未播的 clip 丟棄；遲到的 push 被 epoch 擋掉 | 單元（假 sink＋注入時序） | T-AUD-96 |
| 合成逾時或拋錯：只丟該句、執行緒存活、下一句照播 | 單元（假引擎拋錯／卡住） | T-AUD-97 |
| 答案仍欠一句（句子在合成器手上）時不送 `truncated` | 單元（假時鐘） | T-AUD-98 |
| 句界死寂 ≤300 ms（假引擎，量第一個與最後一個非靜音樣本） | 單元＋實機 | T-AUD-99 |
| 超過 400 字的句子截斷時回報 `truncated`，`heard_chars` 不越過截斷點 | 單元 | T-AUD-100 |
| `1.0`／`e.g.` 不切；`\n` 立即切；段尾句點延後到下一段 delta 或 `assistant.end` | 單元（分段餵 delta） | T-AUD-101 |
| 埠的 `write` 回報被接受的樣本；短寫不觸發裝置遺失（兩個後端各跑一次契約） | 單元（假 sink） | T-AUD-102 |
| `pause` 不消耗佇列；恢復從同一個樣本接，不重播、不跳過 | 單元（假時鐘） | T-AUD-103 |
| `abort()` 讓被阻塞的 `write` 返回，`_handle_interrupt()` 在 200 ms 內跑完 | 單元（阻塞假 sink＋假時鐘） | T-AUD-104 |
| 裝置遺失 → `ERR-AUD-003` 丟棄、下一句重開；欠載 → `ERR-AUD-009` 不丟棄 | 單元（假後端注入） | T-AUD-105 |
| 收音橋接輸出固定 512 樣本音框；`discard()` 清空佇列與 carry | 單元 | T-AUD-106 |
| `[audio] player` 指名本平台沒有的後端 → 拒絕啟動 `ERR-CFG-004` | 單元 | T-AUD-107 |
| `mind-audio devices` 列出目前後端的輸入與輸出裝置；空清單給明確訊息 | 單元（假後端） | T-AUD-108 |

## 實作狀態（2026-12-02）

已實作，可獨立測試：

| 元件 | 檔案 | 狀態 |
| --- | --- | --- |
| 音框與時間基準 | `audio/wavfile.py`、`audio/devices.py`、`audio/capture.py`、`audio/player_alsa.py` | 完成：wav 讀寫、線性重取樣；`arecord` 在 `capture.py`、`aplay` 在 `player_alsa.py`；`Speaker.write` 是 20 ms 切片、可取消 |
| 裝置埠（ADR-0023） | `audio/player.py`、`audio/player_alsa.py`、`audio/player_miniaudio.py`、`audio/capture.py` | **已實作（主機測試）**：播放埠與收音埠、miniaudio 後端（macOS）、`alsa` 後端搬到埠後面（行為不變）。實機未驗：`lag_ms`／`playback_buffer_ms`、插話的 300 ms、TCC、熱插拔 |
| VAD | `audio/vad.py` | **能量式**，自適應噪聲底、最短語音長度；只判斷開始 |
| 端點與觸發 | `audio/pipeline.py` | 完成：`continuous` 與 `ptt` 共用同一條管線；結束＝低能量 1200 ms 且轉錄文字 300 ms 未變 |
| AEC | `audio/aec.py` | WebRTC AEC3、跨音框 carry（每 N 個擷取樣本恰好讀 N 個參考樣本）、參考重採樣與上限；`EchoGate` 已接線 |
| 串流 ASR | `audio/asr.py` | sherpa-onnx `OnlineRecognizer`；中英雙語模型，檔名以 glob 匹配 |
| TTS | `audio/tts.py`、`tts_edge.py`、`tts_gpt_sovits.py` | Kokoro／Edge／GPT-SoVITS，經 registry 抽換 |
| 前端 | `audio/app.py` | `say`、`transcribe`、`listen`、`session`（麥克風→daemon→喇叭）、`PlaybackLedger`、`_handle_interrupt()`、插話看門狗 |
| 顯示層 | `audio/display.py` | 唯一的終端輸出入口：寬度感知、單一可刷新行、非 tty 退化、一把鎖 |

本節的四項設計（播放可搶佔、插話判定在 AEC 之後、切點回報、參考重採樣）**已實作**。仍待實機驗證：喇叭實際靜音延遲（T-AUD-02）、修正後的 ERLE（T-AUD-19）、`aec` 模式下 10 分鐘不自觸發（REQ-VOICE-011）。

**ADR-0019／0020／0021 已實作**（2026-11-27）。起因是使用者回報的兩件事：「中英文句子輪流換聲音」與「句子之間的停頓很長」。三個決策：合成與播放拆成兩個階段（ADR-0019）、聲音在回合層級決定（ADR-0020）、頭尾靜音由 provider 宣告並在播放側修剪（ADR-0021）。切句的兩個缺陷（`1.0` 與縮寫被切、段尾句點的判定）由 REQ-VOICE-026 一併修，`\n` 維持是切點。

| 目標 | 實測 |
| --- | --- |
| 每段音檔的尾巴靜音 | 0.74–0.86 s → 只留 `TRIM_GUARD_MS`（40 ms） |
| 每段音檔的開頭靜音 | 0.16–0.35 s → 只留 40 ms |
| 單句音檔長度 | 2.06 s → 1.15 s（`zh-CN-YunxiNeural`，+20%，「我先查一下建置紀錄。」） |
| 合成與播放 | 第 N 句在播時，第 N+1 句已在合成（T-AUD-95） |
| 句界死寂 | 主機以假引擎量到 ≤300 ms（T-AUD-99）；實機尚未量（REQ-VOICE-025） |

合併相鄰句子的方案（原計畫的 B）**撤案**：有了階段重疊之後它買不到東西，卻把切點粒度變粗、讓 400 字截斷一次賠掉整批；只有實機量測後句界仍不達標時，才以「只合併非第一句」的形式重新評估。

**ADR-0017 已實作**：已切回合的輸出抑制（T-AUD-63～66、71）。T-AUD-67（`far_active` 在暫停中自己清掉）是防禦性分支，實務上不可達，標為 `unverified`。**ADR-0016 已實作**：`pause` 成立即切回 `vad_threshold`，計數與餵入同步（T-AUD-60／61）。**ADR-0015 已實作（`continuous`）**：`input.state` 的邊緣上報（含三條無文字結束路徑與 `finally`）、播放執行緒的擷取閘門（含插話丟棄與 120 s 防呆上限）、單元測試 T-AUD-55～59 主機通過。**未接**：PTT 的按鍵邊緣——`_session()` 沒有按鍵處理，所以 `ptt` 模式不送 `input.state`，閘門不會關。接 PTT 時補兩個邊緣即可，不得改用 `pipeline.capturing`。

**與早期設計的差異，以及原因**

1. **VAD 是能量式，不是 Silero**。先讓端點邏輯可測；Silero 需要 onnxruntime 與模型，等誤觸率實測不足再換。`REQ-VOICE-005` 目前視為未驗證。
2. **ASR 單趟，不是雙趟**。只用串流 Zipformer（partials＋定稿），SenseVoice 第二趟未接入且不再是必要條件（見「模型選型」）。
3. **partials 只在本機顯示**，不送給 daemon。`asr.partial` 事件尚未實作。
4. **模型放在 `.mind/models/`**（gitignored），是可重新下載的資料，不在設計文件的持久資料清單內。
5. **端點判定是「文字停止變動 300 ms」**，不是本文件早期寫的 800 ms。800 ms 只在 `audio-pipeline.md` 的舊版與 `pipeline.py` 的註解裡出現過；程式是 300 ms，理由是英文整句在 300 ms 已穩定，800 ms 讓每次對話多等半秒。

**可自行驗證的部分**（不需麥克風）：`pytest -m model` 會用 Kokoro 合成中文、寫成 wav、再交給串流 ASR 辨識；也會用 `espeak-ng` 產生另一組語音做交叉驗證。這是目前唯一不靠人耳的端到端證明。

**實測（2026-11-18，本機 CPU）**

| 項目 | 結果 |
| --- | --- |
| Kokoro 中文合成 | 3.59 s 音訊，載入＋合成 2.85 s |
| 串流 ASR | 3.59 s 音訊 1.10 s 解完（約 3.3× 實時） |
| TTS→ASR 往返 | 「今天天氣很好，我們開始吧」→「今天天气很好我们开」，句尾截斷 |
| 完整 daemon 迴路（wav 進、wav 出） | 11 s，包含模型、工具、合成 |
| Kokoro 中文長句 | **可懂度不足**：含路徑、清單、英數混排的長回答，回譯幾乎不可讀。短句可懂 |

品質問題與設計預期一致（`research/voice-agent-cpu-zh-en.md` §2 找不到 Kokoro 中文的可引用數字）。改善方向：換中文 TTS、或先把回答改寫成短句（`audio/sanitize.py` 已做第一層）。

**AEC 的實測**

`pywebrtc_audio.EchoCanceller.process(capture, reference)`（第一個是近端，第二個是遠端；順序用「混音＋單一音」實驗確認過）。合成回音、宣告延遲 20 ms 時，尾部 ERLE 約 **6.8 dB**；換算成真實房間的抑制量仍未知，`REQ-VOICE-008` 維持未驗證。

**AEC 已接入 `session`**：播放時把送出的樣本推進參考緩衝，擷取端以 `apply_to_chunk()` 取消回音，長度保持不變；沒有播放時完全繞過。真實房間的 ERLE 仍未量測（`REQ-VOICE-008` 未驗證），需要實機喇叭與麥克風校準 `aec_delay_ms`。

**端點判定已改**：原本用能量 VAD 的 hangover，會在句中的低沉音節把句子切斷（實測切在「IN」）。現在 VAD 只負責開始，結束由「辨識文字停止變動 300 ms」同時滿足「低能量 1200 ms」決定，英文整句可以完整辨識。

**英文迴路實測**：問題音檔 → 辨識（首字 LIST 誤成 VIST）→ 模型用英文回答 → 合成 → 再辨識回來可讀：
`FIRST THREE ITEMS IN DIRECTORY FILE DIRECTORY THESE ARE THE FIRST THREE OF A LONGER LISTING SORT`

**還缺**：Silero VAD（`REQ-VOICE-005`）、`asr.partial` 上報 daemon；以及只有實機能驗的三項（喇叭實際靜音延遲、修正後 ERLE、`aec` 模式 10 分鐘不自觸發）。


## 調校決定（每一項都有失敗的測試在後面）

| 決定 | 值 | 為什麼不是別的 |
| --- | --- | --- |
| 開頭補靜音 | 300 ms | 辨識器的第一個 chunk 需要靜音才初始化；不補就整句空白或掉首字 |
| pre-roll | 300 ms | VAD 要 200 ms 才觸發；不補回這段，`LIST` 會變成 `IST`，實測首字直接消失 |
| 尾端補靜音 | 300 ms | 音訊突然結束時最後幾個字會被截掉（`DIRECTORY` → `DIREC`） |
| 結束判定 | 低能量 1200 ms ＋ 文字停止變動 300 ms | 能量 VAD 會在句中低沉音節收話，實測切在 `IN`；只看文字則要多等半秒才確定講完 |
| VAD 的角色 | 只決定開始 | 它便宜、可靠地判斷「有人在講話」，但不該判斷「講完了」 |
| AEC 啟用條件 | 只在播放時 | 沒有遠端參考時跑 AEC 只會破壞擷取；閒置時整個繞過 |
| AEC 呼叫順序 | `(capture, reference)` | 用「混音 vs 單一成分」實驗確認；順序反了會把使用者聲音消掉 |
| AEC 音框 | 10 ms（160 samples） | 套件要求；`apply_to_chunk()` 負責切與併，保持呼叫端的音框長度 |
| 延遲估計 | 起始點差值 | 互相關在週期性測試訊號上會挑到鏡像峰（實測 2264 ms） |
| 模型目錄 | `.mind/models/` | 可重新下載；不進版控，也不要放進系統目錄 |

## 硬體驗證結果（2026-11-18）

| 項目 | 結果 |
| --- | --- |
| 播放路徑 | 通過：monitor source 錄到完整刺激訊號（rms 0.28） |
| 延遲估計 | 通過：loopback 估到 632 ms（實際 LEAD 600 ms + 播放延遲） |
| AEC 接線 | 通過：參考緩衝、`apply_to_chunk()`、閒置繞過都有單元測試 |
| 房間、合成音 ERLE | **36.2–42.8 dB**（延遲 700–740 ms，音量 35%；2026-12-03 起用 20·log10） |
| 房間、語句 ERLE | **3.0–3.4 dB**，不合格：soundbar 的寬頻輸出未被建模；插話不可靠 |
| Loopback 抑制量 | **82.2 dB**（修正參數順序與 int16 之後） |
| 取樣格式 | int16 明顯優於 float32：同一段回音 46 dB 對 14 dB |

`REQ-VOICE-008` 因此維持未驗證。程序與判讀方式寫在 `operations/calibration.md`。


## ASR 模型的選擇（2026-11-18 實測）

| 模型 | `LIST THE FILES` | 英文在低訊噪比下 | 開頭 |
| --- | --- | --- | --- |
| 中英雙語 zipformer（2023-02-20，511 MB） | `THE FILES` | 會用中文字拼英文音（`操你是不是…`） | 正常 |
| 英文 20M（2023-02-17，128 MB） | `S DEFILES` | — | 連它自己的 `8k.wav` 也掉首字 |
| **英文 310 MB（2023-06-26）** | `LIST THE FILES` | 正常 | 正常 |

結論（2026-11-18）：當時 ADR-0009 把範圍限在英文，所以選 310 MB 的英文模型；它同時解決了「低訊噪比時雙語模型選錯語言」與「小模型掉首字」。

**2026-12-03 改回中英雙語（2023-02-20，511 MB）**：ADR-0020 之後聲音以中文為預設、使用者用中文對話，英文模型等於聽不懂一半的輸入。實測：說「今天天氣很好…」得到 `HALLO HALLO THAT YAMAH`。同一句用 Edge 合成後以雙語模型辨識是 `今天天气很好我们来测试语音辨识`（簡體）。接受的代價是低訊噪比時會用中文字拼英文音，以及模型大 201 MB。

英文模型留下的開頭問題（`LIST THE FILES…` 變成 `DEFILES…`）與模型無關，是音量與距離造成的，調整 `speech_level_rms` 的餘裕才是解法。


## 為什麼聽起來機械（2026-11-18 查證）

三件事同時造成，來源見 `research/kokoro-naturalness-2026.md`：

1. **音色**：預設改成 `sid=14`（使用者聽選；兩份文件的 sid 對應表不一致，所以以聽感為準，不以標籤為準）。
2. **停頓被吃掉**：`silence_scale` 預設 0.2，同一段文字從 9.50 秒縮到 7.12 秒——等於砍掉 2.4 秒的停頓。現在預設 1.0。
3. **數字被靜音丟棄**：sherpa-onnx 2.0.1 的英文前端改成純詞典制，不認得的詞直接跳過（issue #4139）。實測「The budget is 1969 dollars」與「The budget is dollars」長度一樣。現在合成前把數字念成英文詞（`sanitize.numbers_to_words`）。

另外，逗號切塊是錯的：Kokoro 文件說短於 10–20 個 token 的片段品質明顯較差，而且每次 `generate()` 都是完整語句，會有句尾語調下墜與重新起音。切塊維持在句子層級。

生產級系統怎麼做：Pipecat 預設句子聚合、LiveKit 用 `StreamAdapter` 逐句合成、ElevenLabs 用 `previous_text` 維持連續性。真正的 token 級串流在 CPU 上沒有可用選項。


## 引擎抽換（`audio/engines.py`）

TTS 與 ASR 都透過註冊表取得，核心程式不指名任何模型：

```python
from mind.audio.engines import create_tts, create_asr
tts = create_tts(cfg)     # cfg.audio.tts_engine
asr = create_asr(cfg)     # cfg.audio.asr_engine
```

| 設定 | 預設 | 說明 |
| --- | --- | --- |
| `[audio] tts_engine` | `kokoro` | 合成引擎 |
| `[audio] asr_engine` | `sherpa` | 辨識引擎（`sherpa` 串流／`qwen3` 離線） |

新增引擎 = 一個 adapter 模組 + 一行 `register_tts(...)`／`register_asr(...)`。要試新模型時，兩者可以並存：設定換過去、不滿意就換回來，核心與回合流程完全不動。

介面（協定）在 `engines.py`：TTS 需要 `synthesize(text, speaker, speed)`，ASR 需要 `start/accept/partial/is_endpoint/finish/reset`。新增引擎若形狀不符，就是介面需要調整的訊號，不要改呼叫端。


## 離線引擎：Qwen3-ASR（`asr_engine = "qwen3"`）

`audio/asr_qwen3.py` 用 sherpa-onnx 2.0.1 的 `from_qwen3_asr()` 包住一個離線模型；`asr_model_dir` 指向該匯出（`conv_frontend.onnx`、`encoder*.onnx`、`decoder*.onnx`、`tokenizer/`）。

- **沒有 partials**：`partial()` 永遠回空字串，`is_endpoint()` 永遠 false。端點因此只剩靜音條件（`end_silence_ms`），「辨識文字停止變動」那一半形同不存在。
- **插話確認延後**：REQ-VOICE-018 要的「已辨識文字」只在定稿時出現，所以暫停後的確認落在整句解完，不是 burst 當下。
- **解碼阻塞擷取**：`finish()` 一次解完整句，期間不讀麥克風音框。0.6B int8 約 1.0 GB、1.7B int8 約 2.4 GB；執行緒數沿用 `asr_threads`，單句上限 `asr_max_utterance_s`（預設 30 s，超過丟最舊的音，每次丟棄都會在 stderr 印出一行毫秒數）。
- **權重來源**：Qwen3-ASR 是 Apache-2.0，但 sherpa-onnx 匯出沒有官方釋出；現有鏡像（`csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25`）轉自第三方 ModelScope 匯出，出貨前必須自行重新匯出並驗證。
- 用途：離線轉錄與「第二趟定稿」的評估；不是即時路徑的替換。

實測（2026-12-19，8 核 Zen 3、4 執行緒、sherpa-onnx 2.0.1 CPU wheel；單次量測，同條件重跑約 ±30%；CER 以字元為單位，去標點與空白）：

| 音檔 | 長度 | sherpa 串流 | qwen3 0.6B int8 |
| --- | --- | --- | --- |
| `fast1.wav`（中文） | 11.4 s | 470 ms、CER 0.26 | 3700 ms、CER 0.17 |
| `raokouling.wav`（中文繞口令） | 20.8 s | 875 ms、CER 0.19 | 5900 ms、CER 0.14 |
| 中英混說（Edge 合成） | 4.8 s | 200 ms、CER 0.14（`TEXAS的`） | 980 ms、CER **0.00** |

RTF：qwen3 0.20–0.33（4 執行緒，短句偏高）、0.20（8 執行緒，4.8 s 句）、0.33（16 執行緒，超訂閱反而更慢）。3 s 語句在 8 執行緒約 0.6 s，超出 150–400 ms 的定稿預算。

解碼在擷取執行緒上，代價不只是「這段時間不讀麥克風」：`FrameBridge` 佇列只有 4 × 32 ms（`capture.py:24`），所以解碼結束後接著說的話，開頭會整段落在佇列之外；插話暫停中的答案也會多等一個解碼時間（4 執行緒下 3 s 語句約 1 s）。要放進即時路徑，必須把解碼移到 worker thread 並改寫 `finish()` 的同步契約——那是設計問題，不是這個 adapter 能順手解決的。

模型不在 `setup.sh` 的預設下載裡（1.0 GB，只有要用這個引擎才需要）：

```bash
D=.mind/models/qwen3-asr-0.6B-int8
B=https://huggingface.co/csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/resolve/main
mkdir -p "$D/tokenizer"
for f in conv_frontend.onnx encoder.int8.onnx decoder.int8.onnx; do
  curl -fL -o "$D/$f" "$B/$f"
done
for f in vocab.json merges.txt tokenizer_config.json; do
  curl -fL -o "$D/tokenizer/$f" "$B/tokenizer/$f"
done
```


## 第二個引擎：GPT-SoVITS（`tts_engine = "gpt_sovits"`）

以 HTTP 呼叫一個跑著的 GPT-SoVITS `api_v2.py`，所以它的 PyTorch 與數 GB 權重不進本專案的行程。

**一次性設定**（不在 repo 內）：

```bash
git clone https://github.com/RVC-Boss/GPT-SoVITS
cd GPT-SoVITS && bash install.sh          # 下載權重與依賴
python api_v2.py -a 127.0.0.1 -p 9880 -c GPT_SoVITS/configs/tts_infer.yaml
```

**設定**（`mind.toml`）：

```toml
[audio]
tts_engine = "gpt_sovits"
gpt_sovits_ref_audio = "/path/to/reference.wav"   # 3–10 秒，語氣就是你聽到的語氣
gpt_sovits_prompt_text = "reference.wav 的逐字稿"
gpt_sovits_prompt_lang = "en"
gpt_sovits_text_lang = "en"
gpt_sovits_streaming = 0                          # 0 品質最好，3 最快
```

**由 daemon 監管啟動**（`audio/supervisor.py`）：設 `gpt_sovits_autostart = true` 與 `gpt_sovits_repo` 之後，`mind-audio session` 會自己用 `api_v2.py` 拉起引擎，等它開始回應才繼續，結束時關掉。啟動失敗會把最後 20 行輸出一起報出來，不會留下半死的行程。

**已驗證**：請求欄位、回傳 wav 解碼、缺少參考音檔時提早報錯、子行程起停與健康檢查失敗時的回滾（`tests/test_tts_gpt_sovits.py`、`tests/test_audio_supervisor.py`）。

**未驗證**：模型實際音質與延遲，因為權重不在這台機器上。這是唯一需要你跑一次才知道的部分。


## 引擎：Qwen3-TTS（`tts_engine = "qwen3_tts"`）

本機跑 Qwen3-TTS，經 `speech.cpp`（MIT，v0.20.0）的 ggml/Vulkan 執行時，用 OpenAI `/v1/audio/speech` 子集對外。權重與執行時都不進本專案的行程。

**一次性設定**（不在 repo 內）：

```bash
./setup.sh --with-qwen3-tts        # 安裝執行時與權重，等於下面三行
curl -fsSL https://raw.githubusercontent.com/nyosegawa/speech.cpp/main/install.sh | sh -s -- --no-modify-path
speech devices                            # 找到要用的 GPU，例如 Vulkan1
SPEECH_MODEL_DIR=$PWD/.mind/models/speech-cpp speech pull qwen3-tts-1.7b
```

**設定**（`mind.toml`）：

```toml
[audio]
tts_engine = "qwen3_tts"
qwen3_tts_url = "http://127.0.0.1:8080"
qwen3_tts_voice = "ryan"          # 英文
qwen3_tts_voice_zh = "dylan"      # 中文
qwen3_tts_max_seconds = 30.0
qwen3_tts_model_dir = "/abs/path/to/.mind/models/speech-cpp"   # 空 = speech.cpp 自己的快取
```

`qwen3_tts_autostart = true` 時，`mind-audio session` 會自己用 `qwen3_tts_binary` 拉起 `speech serve`（`audio/app.py` 的 `_supervise`），等埠開啟才繼續。

**實測**（2026-12-19，RTX 2070 8 GB，Vulkan，Q8_0，20 句中文／英文／中英混說）：

| | 0.6B | 1.7B |
| --- | --- | --- |
| 首塊 | 26–29 ms | 40–43 ms |
| 前導靜音 | **383–839 ms** | **81–96 ms** |
| 尾端靜音 | 224–677 ms | 13–84 ms |
| RTF | 0.19 | 0.24 |
| 顯存 | 1.33 GB | 約 2.4 GB |

- **只用 1.7B**：0.6B 的前導靜音 0.4–0.8 s 直接吃掉 REQ-VOICE-001 的預算，換不到任何東西。
- `padding_ms = (200, 150)` 由上面的量測決定（前導必須大於 96 ms，尾端大於 84 ms），修剪走 ADR-0021 的同一條路。
- **沒有 `speed`**：Qwen3-TTS 不提供這個選項，而 speech.cpp 對模型沒有的成員是拒絕而不是忽略，所以 adapter 收下 `tts_speed` 但不送出。`tts_speed` 對這個引擎無效。
- **`max_seconds` 是必要護欄**：二十次取樣中出現一次跑飛（2 s 的句子合成 12.5 s），同句換 seed 重跑全部正常。
- **句內中英混說沒有改善**：`language` 是每請求一個標記，混說句仍以單一語言音系念完。以 Qwen3-ASR 回聽，混說句的可懂度與 Edge 中文聲音同級、部分句子更差（`model`→`mode`、`commit`→`Call Me It`）。所以 `voice_policy` 仍然決定整回合用哪個音色：`zh` 全部用 `qwen3_tts_voice_zh`，`auto_turn` 依回合決定。純英文回合用 `ryan` 是母語音色，這是相對 Edge 的實際收益。

**已知風險**：`speech.cpp` 目前只有 Vulkan 預編譯包（CUDA 建置存在但未驗證）；模型檔是社群量化（`sakasegawa/...-GGUF`，Apache-2.0，未重新訓練，官方有逐層張量比對）。若哪天要用 CUDA 或 Python 路徑，那是另一條決策（ADR-0024 的否決理由）。


## 引擎 A/B（`mind-audio compare`）

```bash
uv run mind-audio compare --out /tmp/tts-ab            # 所有已註冊引擎
uv run mind-audio compare --engines kokoro --out /tmp/x
```

五句英文（陳述、問句、驚訝、清單、長句）用每個引擎各合成一份 `<engine>-<n>.wav`，並印出每句的合成時間與音長。引擎不可用時跳過並說明原因，不會中斷其他引擎。用途只有一個：用耳朵判斷，而不是用推測。


## 插話的三種情況

| 情況 | 判定 | 行為 |
| --- | --- | --- |
| 喇叭外放，回音大（本機） | 校正 → `door` | 播放中收音，但只收超過「我的回音 × 4」的音框；要大聲才插得斷 |
| 喇叭外放，AEC 足夠（ERLE ≥ 30 dB） | 校正 → `aec` | 播放中照常收音，殘餘判定 |
| **戴耳機** | `--headphones` | 執行時覆寫：不跑 AEC、播放中照常收音 |

耳機不需要校正，因為根本沒有回音路徑。`--headphones` 只影響那一次執行，不寫入設定：

```bash
uv run mind-audio session --headphones
```

判定的實作：`headphones_mode()` 把 `barge_in` 設為 `aec`、`aec` 設為 `false`；`door` 同理只把 `aec` 設為 `false`，判定改用 `barge_in_door`；對話中若播放時偵測到你連續說話 200 ms（`should_interrupt()`），就中止播放器、清空待播句子、送出 `turn.cancel` 與 `speech.report{reason:"barge_in"}`，再把你的話當新回合。

耳機模式下 `aec = false`，插話判定用原始音框的能量，因為沒有回音要扣。`aec` 模式（`aec = true`）必須用殘餘訊號，`door` 模式必須用原始音框——兩種門檻不能互換，理由見「插話判定：三種模式，兩種門檻」。

校正程式仍然會量回音路徑（`echo_path`），若量不到就自己判定成 `aec`——那是給「忘了加 `--headphones` 但確實戴著」的人一個自動後路。


## 引擎：Edge（`tts_engine = "edge"`）

免費、免註冊，聲音是 Azure 的神經語音。代價是它走微軟朗讀功能的**非官方**通道：只吃純文字、不支援 SSML 情緒樣式、隨時可能被關閉或改動。個人助理用途沒有條款問題，但不該當成生產依賴。

| 設定 | 預設 | 說明 |
| --- | --- | --- |
| `edge_voice` | `en-US-GuyNeural` | 男聲亦可用 `ChristopherNeural`、`EricNeural`、`RogerNeural`、`en-GB-RyanNeural` |
| `edge_voice_zh` | `zh-CN-YunxiNeural` | `voice_policy=zh`（預設）時全部使用；候選 `zh-CN-YunjianNeural`（較成熟）、`zh-CN-XiaoxiaoNeural`（女） |
| `edge_rate` | `+0%` | 語速 |
| `edge_pitch` | `+0Hz` | 音高 |

實測：一句 6 秒的英文，合成加解碼 **1.89 秒**（含網路往返）。解碼用 `ffmpeg` 轉 24 kHz 單聲道，再交給既有的樣本管線。

因為是純文字介面，`sanitize` 的清理仍然需要；但**不需要詞典**——任意專有名詞都會被念出來。

**聲音由回合決定，不是由文字決定（ADR-0020）。** 原本 `synthesize()`／`stream()` 會看文字裡有沒有 CJK，逐句在 `edge_voice` 與 `edge_voice_zh` 之間切換；一段中文回答只要出現一句純英文，喇叭就換人，語速的計算基準也一起換 —— 使用者聽到的是兩個人輪流講同一段答案。現在回合開始時解析一次，整個回合（含 `ack`）用同一個聲音；引擎只收到「用哪個聲音」。

服務端沒有 `zh-*` 的 multilingual 聲音（2026-11-27 以 `edge_tts.list_voices()` 核對：`MultilingualNeural` 只有 en-US／en-AU／fr-FR／it-IT／ko-KR／pt-BR），所以「一個聲音念兩種語言」在 Edge 上只能靠中文聲音念英文；`en-US-*MultilingualNeural` 實測首音 1.7–3.4 s，是候選而不是預設。
