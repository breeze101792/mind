# MOD-0011 `audio/`（P2）

**用途**：語音的輸入與輸出。擷取、AEC、VAD、ASR、TTS，並提供三種觸發模式。
**不得做**：不做對話邏輯；不決定播報內容（只播放 narration 給的句子）；不呼叫工具；不寫 session（由核心寫）。
**依賴方向**：與核心以 UDS + NDJSON 通訊，**不 import 任何 core 模組**。訂閱 `narration`、`speech.*`，發布 `asr.final`、`asr.partial`、`audio.state`、`speech.interrupted`。
**擁有的狀態**：音訊裝置、環形緩衝、模型常駐記憶體、播放佇列。生命週期 = 獨立行程。
**可見性**：行程邊界。

## 為什麼是獨立行程

AEC、VAD、ASR、TTS 都是 CPU 密集且需要穩定音框節奏的工作。放在 daemon 的事件迴圈會造成串流斷續，放在執行緒會與 LLM 串流搶 GIL。獨立行程也讓「語音層可整層停用」成為事實（REQ-VOICE-010）。

## 管線

```
麥克風 ──► 環形緩衝 ──► AEC3（扣除播放中的參考訊號）──► VAD
                                                          │
                        ┌─────────────────────────────────┤
                        ▼                                 ▼
                 串流 ASR（partials）            端點判定（hangover）
                        │                                 │
                  asr.partial（只顯示）          SenseVoice 定稿
                                                          │
                                                     asr.final ──► 核心
核心 ──► narration 句子 ──► 逐句切分 ──► Kokoro 串流合成 ──► 播放 ──► 環形緩衝（AEC 參考）
```

## 模型選型（依 `research/voice-agent-cpu-zh-en.md`）

| 用途 | 選型 | 理由 |
| --- | --- | --- |
| AEC | WebRTC AEC3（`pywebrtc-audio`） | 有 Linux x86_64 wheel、釋放 GIL、100 ms 音框 622 µs |
| VAD | Silero（ONNX，32 ms） | MIT；TEN VAD 有 Agora 競業條款 |
| 串流 ASR | sherpa-onnx streaming Zipformer（中英雙語） | 唯一在 CPU 可用成本下提供 partials |
| 定稿 ASR | SenseVoice-Small | 中英混說 MER 6.71%，四者最佳 |
| TTS | Kokoro-82M | Apache-2.0、CPU RTF < 1 |

## PROVIDES（協定事件）

| 事件 | 方向 | 觸發 |
| --- | --- | --- |
| `asr.partial` | audio → core | 每個解碼週期，`stability` 由最近兩次假設是否相同決定 |
| `asr.final` | audio → core | VAD 端點（hangover `endpoint_hangover_ms`，預設 400 ms）或按鍵放開 |
| `audio.state` | audio → core | `idle`/`listening`/`thinking`/`speaking` |
| `speech.interrupted` | audio → core | 播放中偵測到使用者語音且通過 AEC 判定 |
| `narration` | core → audio | 一句要播的文字（含 `speakable`） |
| `speech.finished` | audio → core | 一句播完，附 `utterance_id` |

## 三種觸發模式

| 模式 | 開回合條件 | 備註 |
| --- | --- | --- |
| 按鍵（PTT） | 按鍵按下開始擷取，放開即定稿 | 最可靠；不做 VAD 端點 |
| 喚醒詞 | 偵測到喚醒詞後進入 `listening`，下一次端點成回合 | 需額外模型；誤觸率最低 |
| 持續監聽 | VAD 端點即回合 | 使用者首要目標；需 AEC 與誤觸調校 |

模式可切換，核心看到的都是 `asr.final`（`source=voice`）。

## INVARIANTS

1. 播放中，AEC 的遠端參考必須與實際播放樣本時間對齊（`stream_delay_ms` 由實測校正）。
2. `asr.partial` 永不觸發回合、永不朗讀。
3. 插話判定到停止播放 ≤ 300 ms。
4. 朗讀只念 `spoken_text`；程式碼、表格、URL 以替代句（「我貼在畫面上」）處理。
5. `quiet_hours` 或 `speakable=false` 時不出聲，音訊行程不得自行決定發聲。
6. 音訊行程崩潰時，核心必須在 5 s 內偵測並降級為純文字，不阻塞回合。

## 資源與延遲預算（CPU 參考機）

| 階段 | 預算（p95） |
| --- | --- |
| VAD 端點判定 | 300–500 ms（最大單項） |
| ASR 定稿 | 150–400 ms |
| LLM 首字 | ≤ 1000 ms |
| TTS 首音 | 300–700 ms |
| **端到端** | **1.2–2.0 s**；實測 ≥2.0 s 不算失敗，但 2.0 s 是規格上限 |

常駐記憶體估算：ASR 串流＋定稿約 700 MB、TTS 約 500 MB、音訊緩衝 <50 MB。

## 使用者的狀態提示

半雙工是預設：回答播放期間麥克風是關的，使用者從畫面上看不出它何時重開。因此 `session` 只印三種固定行，全部在麥克風模式下（`--wav` 或 `--out` 不印）：

| 時機 | 文字 | 理由 |
| --- | --- | --- |
| 啟動，載入引擎與模型之前 | `starting voice engine...` | 這段可能數秒，沒有這行畫面是全空的 |
| 收到第一幀音訊（裝置已開） | `listening - talk now (Ctrl-C to quit)` | 使用者唯一能知道麥克風已開的信號；太早印會在裝置開啟失敗時說謊 |
| 播放結束且該回合已結束 | `listening - your turn` | 麥克風剛重開；錯過它，使用者只能猜 |

確認語（ack）的播放結束時回合仍在執行，那時**不得**出提示——答案還會再來，提示會誘發中途插話。判定條件寫成 `should_cue_turn(turn_active, pending_speech)`。

**開麥時間怎麼算**。`PlaybackGate` 只追一條時間軸：串流合成每收到一個 chunk，就以「樣本數 ÷ 取樣率」推進；非串流引擎用 `Spoken.duration_s`。開麥時刻 = 時間軸終點 + `playback_margin_ms`，沒有第二個常數。

這條時間軸之所以就是播放結束時刻，是因為播放路徑會反壓：管線與聲音伺服器填滿後 `write()` 就阻塞，所以寫入時間軸不會跑在聲音前面。實測（2026-11-19，本機）：5 s 音訊寫入耗時 3.17 s、緩衝 1.83 s，時間軸終點 5.00 s；2 s 音訊耗時 0.11 s、緩衝 1.89 s，終點 2.00 s。

因此**不要**再加「裝置落後量」這種常數：管線裡已經有約 1.85 s 的緩衝，再加一個就是純粹多等。真正會出錯的是把緩衝量放進 `mark()` —— 串流合成每個 chunk 都呼叫它，每框加 0.2 s 的話，43 個音框的答案會多關麥 8.6 s。

| 設定 | 預設 | 意義 |
| --- | --- | --- |
| `[audio] playback_margin_ms` | 200 | 時間軸終點之後多等多久才開麥；唯一的可調項 |

`mind-audio calibrate --yes` 會量緩衝量、印出來並寫進 `calibration.toml` 的 `playback_buffer_ms`（本機 1.86 s）。這個數字**每臺機器都不同**（音效卡、PipeWire／PulseAudio 設定都會改變它），所以它屬於校正而不是程式碼常數。開麥判定**不讀它**：時間軸已經吸收了它，讀進來只會重複計算。它的用途是讓人看見那條時間軸為什麼可信，以及換機器後差異有多大。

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
| `ERR-AUD-003` | 播放 underrun | 記錄，續播下一句，不重播 |
| `ERR-AUD-004` | 行程崩潰 | 核心 5 s 內偵測，降級 |

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 首音 ≤2.0 s | 實機（量測） | T-AUD-01 |
| 插話 300 ms 內停 | 實機 | T-AUD-02 |
| partial 不觸發回合 | 整合 | T-AUD-03 |
| 電視誤觸 ≤1/30 min | 實機（錄音重放） | T-AUD-04 |
| 自身回音零觸發 | 實機 | T-AUD-05 |
| 崩潰降級 | 整合 | T-AUD-06 |
| 純中文語句明確拒答 | 整合 | T-AUD-07 |
| 提示只在回合結束後出現 | 單元 | T-AUD-08 |
| 開麥時間不隨音框數膨脹 | 單元 | T-AUD-09 |
| 播放緩衝量可量測且寫入會反壓 | 實機 | T-AUD-10 |

## 實作狀態（2026-11-18）

已實作，可獨立測試：

| 元件 | 檔案 | 狀態 |
| --- | --- | --- |
| 音框與時間基準 | `audio/wavfile.py`、`audio/devices.py` | 完成：wav 讀寫、線性重取樣、`arecord`／`aplay` 子行程 |
| VAD | `audio/vad.py` | **能量式**，自適應噪聲底、hangover、最短語音長度 |
| 端點與觸發 | `audio/pipeline.py` | 完成：`continuous` 與 `ptt` 共用同一條管線 |
| AEC | `audio/aec.py` | WebRTC AEC3 包裝、遠端參考緩衝、double-talk 閘門；已接入 `session` |
| 串流 ASR | `audio/asr.py` | sherpa-onnx `OnlineRecognizer`；**英文優先**用 `streaming-zipformer-en-2023-06-26`，模型檔名以 glob 匹配 |
| TTS | `audio/tts.py` | sherpa-onnx `OfflineTts`（Kokoro） |
| 前端 | `audio/app.py` | `say`、`transcribe`、`listen`、`session`（麥克風→daemon→喇叭） |

**與設計的差異，以及原因**

1. **VAD 是能量式，不是 Silero**。先讓端點邏輯可測；Silero 需要 onnxruntime 與模型，等誤觸率實測不足再換。`REQ-VOICE-005` 目前視為未驗證。
2. **沒有 AEC**。`session` 在播放時仍在收音，自己會聽到自己。設計要求的 AEC3（`pywebrtc-audio`）尚未接入，因此 `REQ-VOICE-008` 未驗證，插話也不可靠。
3. **ASR 單趟，不是雙趟**。只用串流 Zipformer（partials＋定稿），SenseVoice 的第二趟定稿尚未接入；`REQ-VOICE-*` 的準確率數字因此以 Zipformer 為準。
4. **partials 只在本機顯示**，不送給 daemon。`asr.partial` 事件尚未實作；語音前端目前只有自己看得到中間結果。
5. **模型放在 `.mind/models/`**（gitignored），是可重新下載的資料，不在設計文件的持久資料清單內。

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

`pywebrtc_audio.EchoCanceller.process(capture, reference)`（第一個是近端，第二個是遠端；順序用「混音＋單一音」實驗確認過）。合成回音、宣告延遲 20 ms 時，尾部 ERLE 約 **3.4 dB**；換算成真實房間的抑制量仍未知，`REQ-VOICE-008` 維持未驗證。

**AEC 已接入 `session`**：播放時把送出的樣本推進參考緩衝，擷取端以 `apply_to_chunk()` 取消回音，長度保持不變；沒有播放時完全繞過。真實房間的 ERLE 仍未量測（`REQ-VOICE-008` 未驗證），需要實機喇叭與麥克風校準 `aec_delay_ms`。

**端點判定已改**：原本用能量 VAD 的 hangover，會在句中的低沉音節把句子切斷（實測切在「IN」）。現在 VAD 只負責開始，結束由「辨識文字停止變動 800 ms」決定，英文整句可以完整辨識。

**英文迴路實測**：問題音檔 → 辨識（首字 LIST 誤成 VIST）→ 模型用英文回答 → 合成 → 再辨識回來可讀：
`FIRST THREE ITEMS IN DIRECTORY FILE DIRECTORY THESE ARE THE FIRST THREE OF A LONGER LISTING SORT`

**還缺**：AEC 接線、Silero VAD（`REQ-VOICE-005`）、`asr.partial` 上報 daemon（目前只在本機顯示）。


## 調校決定（每一項都有失敗的測試在後面）

| 決定 | 值 | 為什麼不是別的 |
| --- | --- | --- |
| 開頭補靜音 | 300 ms | 辨識器的第一個 chunk 需要靜音才初始化；不補就整句空白或掉首字 |
| pre-roll | 300 ms | VAD 要 200 ms 才觸發；不補回這段，`LIST` 會變成 `IST`，實測首字直接消失 |
| 尾端補靜音 | 300 ms | 音訊突然結束時最後幾個字會被截掉（`DIRECTORY` → `DIREC`） |
| 結束判定 | 辨識文字停止變動 800 ms | 能量 VAD 會在句中低沉音節收話，實測切在 `IN`；改成看文字後整句完整 |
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
| 房間、合成音 ERLE | **18.1–21.4 dB**（延遲 700–740 ms，音量 35%） |
| 房間、語句 ERLE | **1.5–1.7 dB**，不合格：soundbar 的寬頻輸出未被建模；插話不可靠 |
| Loopback 抑制量 | **41.1 dB**（修正參數順序與 int16 之後） |
| 取樣格式 | int16 明顯優於 float32：同一段回音 23 dB 對 7 dB |

`REQ-VOICE-008` 因此維持未驗證。程序與判讀方式寫在 `operations/calibration.md`。


## ASR 模型的選擇（2026-11-18 實測）

| 模型 | `LIST THE FILES` | 英文在低訊噪比下 | 開頭 |
| --- | --- | --- | --- |
| 中英雙語 zipformer（2023-02-20，511 MB） | `THE FILES` | 會用中文字拼英文音（`操你是不是…`） | 正常 |
| 英文 20M（2023-02-17，128 MB） | `S DEFILES` | — | 連它自己的 `8k.wav` 也掉首字 |
| **英文 310 MB（2023-06-26）** | `LIST THE FILES` | 正常 | 正常 |

結論：英文優先的版本用 310 MB 的英文模型。它同時解決了「低訊噪比時雙語模型選錯語言」與「小模型掉首字」兩個問題。代價是模型大了 180 MB、只支援英文——與 ADR-0009 的範圍一致。

實機（喇叭 35%、麥克風約 1 公尺、訊噪比約 10 dB）目前的限制是開頭：`LIST THE FILES…` 會變成 `DEFILES…`。這是音量與距離造成的，不是模型選錯。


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
| `[audio] asr_engine` | `sherpa` | 辨識引擎 |

新增引擎 = 一個 adapter 模組 + 一行 `register_tts(...)`／`register_asr(...)`。要試新模型時，兩者可以並存：設定換過去、不滿意就換回來，核心與回合流程完全不動。

介面（協定）在 `engines.py`：TTS 需要 `synthesize(text, speaker, speed)`，ASR 需要 `start/accept/partial/is_endpoint/finish/reset`。新增引擎若形狀不符，就是介面需要調整的訊號，不要改呼叫端。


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


## 引擎 A/B（`mind-audio compare`）

```bash
uv run mind-audio compare --out /tmp/tts-ab            # 所有已註冊引擎
uv run mind-audio compare --engines kokoro --out /tmp/x
```

五句英文（陳述、問句、驚訝、清單、長句）用每個引擎各合成一份 `<engine>-<n>.wav`，並印出每句的合成時間與音長。引擎不可用時跳過並說明原因，不會中斷其他引擎。用途只有一個：用耳朵判斷，而不是用推測。


## 插話的三種情況

| 情況 | 判定 | 行為 |
| --- | --- | --- |
| 喇叭外放，回音大 | 校正 → `half-duplex` | 播放中不收音，不能插話 |
| 喇叭外放，AEC 足夠 | 校正 → `aec` | 播放中照常收音 |
| **戴耳機** | `--headphones` | 執行時覆寫：不跑 AEC、播放中照常收音 |

耳機不需要校正，因為根本沒有回音路徑。`--headphones` 只影響那一次執行，不寫入設定：

```bash
uv run mind-audio session --headphones
```

判定的實作：`headphones_mode()` 把 `barge_in` 設為 `aec`、`aec` 設為 `false`；對話中若播放時偵測到你連續說話 200 ms（`should_interrupt()`），就中止播放器、清空待播句子、送出 `turn.cancel`，再把你的話當新回合。

校正程式仍然會量回音路徑（`echo_path`），若量不到就自己判定成 `aec`——那是給「忘了加 `--headphones` 但確實戴著」的人一個自動後路。


## 引擎：Edge（`tts_engine = "edge"`）

免費、免註冊，聲音是 Azure 的神經語音。代價是它走微軟朗讀功能的**非官方**通道：只吃純文字、不支援 SSML 情緒樣式、隨時可能被關閉或改動。個人助理用途沒有條款問題，但不該當成生產依賴。

| 設定 | 預設 | 說明 |
| --- | --- | --- |
| `edge_voice` | `en-US-GuyNeural` | 男聲亦可用 `ChristopherNeural`、`EricNeural`、`RogerNeural`、`en-GB-RyanNeural` |
| `edge_voice_zh` | `zh-CN-YunxiNeural` | 文字含中文時自動改用；候選 `zh-CN-YunjianNeural`（較成熟）、`zh-CN-XiaoxiaoNeural`（女） |
| `edge_rate` | `+0%` | 語速 |
| `edge_pitch` | `+0Hz` | 音高 |

實測：一句 6 秒的英文，合成加解碼 **1.89 秒**（含網路往返）。解碼用 `ffmpeg` 轉 24 kHz 單聲道，再交給既有的樣本管線。

因為是純文字介面，`sanitize` 的清理仍然需要；但**不需要詞典**——任意專有名詞都會被念出來。

一個固定聲音讀不了兩種文字，所以 `synthesize()` 會看文字裡有沒有 CJK，自動在 `edge_voice` 與 `edge_voice_zh` 之間切換。
