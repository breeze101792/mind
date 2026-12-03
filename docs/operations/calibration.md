# 音訊校正

狀態：draft · 更新：2026-12-02（ADR-0023：macOS 走同一條裝置埠）

`[audio]` 的數值不是猜的，但有些只能在實際房間決定。這份文件寫清楚哪些要量、怎麼量、量到之後填哪裡。

## 1. 先確認有回音路徑

```bash
uv run pytest -m hardware tests/test_audio_hardware.py -s -rs
```

兩個測試：

| 測試 | 證明 | 前提 |
| --- | --- | --- |
| `test_loopback_reference_alignment` | 播放→monitor source 的延遲估計正確（實測 632 ms） | 有預設 sink |
| `test_measure_room_erle` | 真實房間的 ERLE | 麥克風聽得到喇叭 |

`test_measure_room_erle` 會先印出每 0.5 秒的音量區塊。若 `echo` 小於 0.005，測試會 skip 並說明「沒有回音路徑」。2026-11-18 的實測是這個情況：麥克風只錄到噪聲底（0.00027），即使把 sink 開到 100% 也一樣。可能原因是喇叭（螢幕）沒有開，或麥克風沒有實際收音。**這不是程式問題，先確認硬體。**

## 2. 量測延遲並填入 `aec_delay_ms`

當回音路徑存在時：

1. 跑上面那個測試，看 `delay=NNN ms`。
2. 把 `NNN` 填進 `mind.toml`：

```toml
[audio]
aec_delay_ms = 120     # 以實測值為準
```

3. 再跑一次，`ERLE` 應該明顯上升。低於 6 dB 表示延遲估計或喇叭/麥克風距離仍有問題。

延遲的估計方式：刺激訊號前面有靜音，取兩段錄音「第一次持續超過門檻」的位置差。不用互相關，因為週期性測試訊號會產生假的峰值（實測會挑到 2264 ms 的鏡像峰）。

## 3. 端點判定

| 參數 | 預設 | 依據 |
| --- | --- | --- |
| `pre_roll_ms` | 300 | VAD 要 200 ms 才觸發，這段緩衝把被吃掉的開頭補回來 |
| `tail_pad_ms` | 300 | 辨識器在音訊突然結束時會掉最後幾個字（實測 `DIREC`） |
| `end_silence_ms` | 500 | **只用於 VAD 起點**；結束改用「低能量 1200 ms ＋ 辨識文字停止變動 300 ms」 |
| `min_speech_ms` | 200 | 太短會把關門聲當成一句話 |
| `vad_threshold` | 0.02 | 能量式 VAD；環境噪音大時提高 |

**為什麼結束不看能量**：能量 VAD 會在句子中間的低沉音節收話，實測把 `…ITEMS IN THE TEMPORARY DIRECTORY` 切在 `IN`。改成追蹤辨識文字是否還在變動，句子就完整了。代價是安靜的長停頓要 300 ms ＋ 低能量 1200 ms 才結束一句。

## 4. 播放與收音

| 參數 | 預設 | 依據 |
| --- | --- | --- |
| `aec` | `true` | 播放中才啟用；沒有遠端參考時完全繞過，避免破壞乾淨的擷取 |
| `input_device` / `output_device` | 空 = 系統預設 | 平台選擇子：Linux 是 ALSA 裝置名，macOS 是 miniaudio `device_id`（ADR-0023） |
| `sample_rate` | 16000 | 兩個模型都吃 16 kHz |

AEC 的呼叫順序是 `process(capture, reference)`。這個順序是實驗確定的：把「混音」當第一參數、「其中一個成分」當第二，另一個成分會被保留。

## 5. 文字轉語音

| 參數 | 值 | 依據 |
| --- | --- | --- |
| 引擎 | Kokoro multi-lang（sherpa-onnx） | 唯一有 CPU 實測的可行選項 |
| 中文 lexicon | `lexicon-zh.txt` + `*-zh.fst` | 少了會回傳 0 個樣本，且不報錯 |
| 英文 lexicon | `lexicon-us-en.txt` | 同上 |
| 念出前處理 | `audio/sanitize.py` | 程式碼、表格、URL、絕對路徑不逐字念；長回答在句號截斷 |

英文實測可懂；中文長句可懂度不足（見 `audio-pipeline.md`）。回答語言由每回合偵測使用者訊息決定，不靠模型的猜測。


## 6. 實測矩陣（2026-11-18，soundbar 音量 35%）

同一次錄音、多組設定：

| 設定 | ERLE |
| --- | --- |
| int16 輸入、不位移參考、delay 0／707／747 ms | **45.2–45.8 dB** |
| float32 輸入、不位移參考 | 13.8–15.6 dB |
| 手動位移參考（再補一次延遲） | 24–34 dB，比不位移差 |
| 位移＋宣告延遲（重複補償） | 最差 |

兩個結論寫進程式：

1. **AEC 必須吃 int16**。同一個回音，float32 只有 14 dB，int16 有 46 dB。包裝層現在在邊界轉 `int16`。
2. **參考訊號不要手動位移**。`stream_delay_ms` 已經告訴 canceller 延遲；再位移一次等於補兩次。

## 7. 三種 case 的結果

| Case | 回音量 | ERLE | 判定 |
| --- | --- | --- | --- |
| Loopback（sink monitor） | 0.28 | **82.2 dB** | 通過；證明參考對齊與管線 |
| 房間、合成音 | 0.011–0.013 | **36.2–42.8 dB** | 通過（門檻 30 dB） |
| 房間、真人語句（Kokoro 英文） | 0.0022–0.0033 | **3.0–3.4 dB** | **不合格**：soundbar 的寬頻輸出沒有被建模 |

延遲掃描（±40、±80 ms）對語句沒有幫助，最好也只有 3.4 dB。合成音與語句的差別在頻寬：soundbar 對語句做了等化與限制，回音不再是線性濾波。

## 8. 已知限制與下一步

`REQ-VOICE-008`（播放中不得自己被自己的聲音觸發）目前**不成立**：語句回音只衰減 1.7 dB，麥克風仍會聽到助理講話。可行方向：

1. 用 PipeWire 的 `module-echo-cancel aec_method=webrtc`，讓音訊伺服器在裝置層處理；它有自己的延遲估計。
2. 在 `session` 加「播放中預設不開新回合」的閘門，只在 double-talk 偵測到足夠殘餘時才允許插話；目前 `EchoGate` 已實作但未接上 VAD 起點。
3. 換線性度較好的輸出裝置（soundbar 的 DSP 是問題來源之一）。

不管走哪條，判斷「插話可不可行」的最小數字是 `barge-in door`：第 2 步會印出「我自己的回音 + 12 dB」，也就是你的聲音要壓過它才算插話。它直接用原始回音計算，不經過 AEC，所以不會被量測不穩的 ERLE 帶歪；代價是 AEC 有效時你會比實際需要的更費力——保守的方向。這個數字就是 `door` 模式的門檻（`barge_in_door`），會一起寫進 `calibration.toml`。

在 1 或 2 完成前，插話功能不可靠，`REQ-VOICE-002` 也不該宣稱達成。


## 9. 實機對話測試（2026-11-18）

用喇叭播放合成語音、麥克風收音，跑完整 `mind-audio session`。

第一輪就抓到兩個問題：

1. **自我觸發**：助理的中文回答被麥克風收回去，開了一個新回合。實測語句回音的衰減只有約 2 dB，AEC 不足以讓 VAD 忽略它。
2. **斷句**：同一個句子在實機上被切成兩次，因為聲學路徑讓停頓比檔案播放更長。

修正：

| 改動 | 值 | 效果 |
| --- | --- | --- |
| 播放中直接丟棄收音 | `far_active` 時 `continue` | 不再自我觸發；代價是**播放期間不能插話** |
| 結束靜音門檻 | 800 → **1200 ms** | 同一句在實機上只產生一個回合 |

實測結果：一個完整句子 → 一個回合，使用者訊息為
`I NEED YOU TO CHECK THE BUILD LOGS THEN TELL ME WHICH TEST BROKE IN SUMMARIZE THE CAUSE`，回答為英文，沒有第二個自我觸發的回合。

代價寫清楚：**插話目前不可用**。要恢復插話，得先讓 AEC 對語句有效（OPEN-8），或用 double-talk 偵測當閘門。


## 10. 自動校正（`mind-audio calibrate`）

手動量測已包成一個子命令，因為這些值全部依設備而變。量測分成三個步驟，可以一次跑完，也可以只跑其中一步：換了喇叭只重跑第 2 步，不必重聽噪音底。

```bash
uv run mind-audio calibrate --yes              # 1→3，約 12 秒
uv run mind-audio calibrate 2 --yes            # 只跑第 2 步；數字或名字都可以
uv run mind-audio calibrate noise echo --yes
uv run mind-audio calibrate --yes --dry-run    # 只量測，不寫檔
```

| # | 步驟 | 方法 | 寫入 |
| --- | --- | --- | --- |
| 1 | `noise` | 靜音 1.5 s | `noise_floor_rms` |
| 2 | `echo` | 播放一句，量延遲、語句音量、殘餘回音、ERLE | `delay_ms`、`speech_level_rms`、`echo_residual_rms`、`echo_erle_db`、`barge_in`、`barge_in_door` |
| 3 | `buffer` | 播放 5 s 音調 | `playback_buffer_ms` |

結果寫進 `.mind/calibration.toml`，**不覆寫 `mind.toml`**（保留註解），載入設定時覆蓋 `[audio]` 的 `vad_threshold`、`aec_delay_ms`，以及 `barge_in` 與 `barge_in_door`。

每個步驟只覆蓋它量到的欄位，其餘保留。`echo_path`、`vad_threshold`、`barge_in`、`barge_in_door` 是衍生值，從檔案裡合併後的值重算——但**只有相關的量測這次跑過才重算**。否則一份過期的 ERLE（合成刺激量到的 42 dB）會在只跑第 1 步時，把人工判斷過的 `half-duplex` 悄悄改回 `aec`。報表會標明每個衍生值是 `updated` 還是 `kept from calibration.toml`。手改 `calibration.toml` 的 `barge_in` 只在下一次第 2 步之前有效；第 2 步一旦跑過，模式就重新由量到的 ERLE 決定。

一個刻意留下的不一致：只跑第 1 步可能把 `echo_path` 算成 `false`，而 `barge_in` 因為 ERLE 不是這次量的而維持 `half-duplex`。檔案會同時說「沒有回音路徑」和「播放中不收音」；兩行都在報表裡，看得到就不會誤讀。

插話模式的判定：

| 量到什麼 | 模式 | 行為 |
| --- | --- | --- |
| 沒有回音路徑（`echo_path = false`） | `aec` | 播放中照常收音；判定用 `near_rms > vad_threshold`，等於耳機 |
| ERLE ≥ 30 dB | `aec` | 播放中照常收音，靠 AEC 與殘餘雙講判定 |
| 有回音路徑、ERLE < 30 dB | `door` | 播放中只收超過 `barge_in_door` 的音框；要大聲才插得斷 |

`barge_in_door` = `echo_residual_rms × 2`，也就是「AEC 之後我的回音 + 6 dB」——判定用的是殘餘，門檻也是殘餘量出來的，兩者是同一條訊號。舊版用「原始回音 × 2／×4」：那是拿 AEC 之前的音量去比 AEC 之後的訊號，而且同一音量下換一句內容回音就有 6 dB 的落差，×4 只勉強蓋住。新的算法會隨這台機器的 AEC 品質自動縮放：消得乾淨，門檻就低（容易插話）；消不乾淨，門檻就高（要更大聲）。2 倍的餘裕吸收「校正的兩條時間軸是對齊的、現場靠參考緩衝」那個約 4 dB 的差。它仍然綁在校正當時的播放音量上，音量改變就必須重跑第 2 步。

12–30 dB 這一帶曾經對應 `transcript`（文字比對閘門）。那個值已刪除：它一直沒有行為，等於 `half-duplex`。文字閘門仍是想做的事，但沒有實作前不該留一個名字假裝有。現在這一帶落到 `door`。

**這個數字是上界，不是承諾。** 校正用合成刺激音量到的 ERLE（本機 36–42 dB）比真人語句在同一間房間的量測（3.0–3.4 dB）高一個量級，因為 soundbar 的等化讓回音在語音頻段上非線性。因此：

- `barge_in = aec` 只是「允許嘗試」，不是「插話可用」；`door` 也一樣，它保證的是「不會把自己的話錄成你的」，不是「你一定能插斷」。
- 真正的判準是 `session --debug` 的 `playback_active=True` 出現率：某個 utterance 在播放中被定稿，就是聽到了自己。這個觀測為 0，才表示 `aec` 模式在這間房間成立。
- 校正**不能**證明插話可用；它只能把明顯不可能的設備先排除。

本機 2026-11-18 的實測：

```
noise floor : 0.00050
speech level: 0.04908
echo delay  : 1203 ms
echo ERLE   : 5.8 dB
vad threshold: 0.008
barge-in mode: half-duplex
```

2026-11-19 起多印一行 `playback buffer`，並寫入 `calibration.toml` 的 `playback_buffer_ms`。它量的是「寫 5 s 音訊，實際阻塞多久」的差值 —— 也就是播放路徑（管線＋聲音伺服器）能提前吃掉多少音訊。本機 2026-11-19 量到 1.86 s，2026-11-25 把播放管線縮到 4 KiB 之後是 **0.17 s**。

這是**每臺機器都不同**的量：換音效卡、換 PipeWire 設定、改用 PulseAudio，數字都會變。所以它屬於校正，不屬於程式碼常數。它不需要手動填，也不是 `mind-audio` 的設定值 —— 開麥時刻由音訊時間軸決定，這個數字只是讓人看得見那條時間軸為什麼可信（見 MOD-0011「開麥時間怎麼算」）。

2026-11-19 修正了一個會讓上面這張表失真的缺陷：`parec` 少了 `--latency-msec=50`，PipeWire 會把整段擷取留在自己的緩衝裡，行程被終止時一個樣本都讀不到，於是雜訊底退回常數 0.005、ERLE 變成無意義的 1.8–5.8 dB，設備永遠被判定成半雙工。補上之後同一間房間量到 `noise floor 0.0010`、`echo ERLE 42.6 dB`，判定改為 `aec`。

也就是說：這一組設備的判定要**以觀測為準**。歷史上同一個房間量到過 5.8 dB（`parec` 缺陷未修）、42.6 dB（修正後、合成刺激）、以及 3.0–3.4 dB（真人語句）。三個數字都對，指向的是不同的訊號；決定插話可用性的是最後一個，而它落在 `half-duplex`。換耳機或換線性度更好的喇叭再跑一次，模式會跟著變——這就是校正程式存在的理由。

`barge_in` 的實作順序（殘餘訊號判定、可搶佔播放）在 MOD-0011；兩者都不改變這張表，只是把「允許插話」變成「插話真的會停」。

## 11. 英文模型與實機現況（2026-11-18）

`[audio] asr_model_dir` 指向 `sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20`（511 MB）。選型理由與三個模型的比較在 `architecture/modules/audio-pipeline.md`。

實測（喇叭 35%，麥克風約 1 公尺）：

| 輸入 | 結果 |
| --- | --- |
| `transcribe` 乾淨音檔 | `LIST THE FILES`、整句完整 |
| `listen`（VAD） | 同一句一個 utterance |
| 實機（喇叭→麥克風） | `DEFILES AND THE CURRENT DIRECTORY …`：開頭掉了 `LIST THE FILES IN`，其餘完整 |

開頭損失的原因是麥克風收到的語音只有 0.017（噪音 0.005，約 10 dB 餘裕）。要改善只有三條：提高音量、麥克風靠近、或換線性度更好的輸出。校正程式會把這個差距量化成 `speech_level_rms`，低於 0.02 就表示餘裕不足。

## 12. macOS（ADR-0023）

三個步驟都走執行期同一條裝置埠：刺激音用埠播放（不再另用 `afplay`），收音用埠。Linux 的 `parec`／`paplay` 不動，原因見 §10 與上面的 `--latency-msec=50` 缺陷。

執行順序很重要：**先跑第 3 步**（量埠的緩衝），再跑第 2 步（量延遲與 ERLE）。

`estimate_delay` 的搜尋窗下界是 **`DELAY_SEARCH_MIN_MS = 20`**（上界 2.0 s）。原本的 0.3 s 是為 Linux 的 0.17 s 管線與 1 公尺的房間設的；延遲的組成是「埠的 `lag_ms` + 聲學路徑」，兩者都可能小於 0.3 s。macOS 的埠只有約 0.1 s、筆電的喇叭離麥克風又近，舊的下界會讓峰值落在窗外、回傳錯的延遲，ERLE 跟著失效。20 ms 只排除不可能的負延遲；Linux 的房間延遲是 1.2 s，峰值不變。

| 要量 | 怎麼看 | 本機實測（2026-12-03，M2，內建麥克風與喇叭） |
| --- | --- | --- |
| 實際 period 與總裝置緩衝 | `session --debug` 的播放行；`calibrate` 第 3 步 | 請求 20 ms × 2；`playback_buffer_ms` 量到 **60–63 ms**（Linux 是 170 ms），5 s 的音寫了 5.06 s，反壓成立 |
| 插話到喇叭真正安靜 | loopback 或錄音，`REQ-VOICE-002` | **未量**（需要 loopback 或錄音）；緩衝在 276 ms 預算內，但「寫入停止到真的安靜」還沒有人量過 |
| 麥克風權限 | 第 1 步的 `noise floor` 與 `speech_level_rms` | 已授權：`noise floor 0.00078`、`speech level 0.0305`，是正常的房間數字（不是 0） |
| `echo delay` | 第 2 步 | **198–199 ms**（含埠與聲學路徑，已扣掉量測的 1 s 前置） |
| ERLE | 第 2 步（連跑四次） | **29.2–30.0 dB**，穩定；`30.14 dB` 剛好跨過 30 dB 門檻，選 `aec` —— 這個數字就在邊界上，換一次量測可能翻成 `door` |

內建喇叭與麥克風在同一個機身上，回音路徑比外接喇叭更強、更非線性。2026-12-03 量到 **30.1–30.4 dB**（門檻是 30 dB），所以校正選 `aec`；這個數字就在邊界上，換一次量測可能就翻成 `door`。`aec` 只是「允許嘗試」，真正要確認的是 `session --debug` 的 `playback_active=True` 出現率——那個觀測是 0，才表示這間房間成立。要用插話又不想賭，就戴耳機（`--headphones`）。

**兩個量測本身的缺陷，已修**：

1. `play_and_capture` 會先收音 `LEAD_SECONDS`（1 s）才播放刺激音，所以相關性峰值是「1 s ＋ 真實延遲」。舊版把整個峰值寫進 `delay_ms`，Linux 的 1203 ms 就是同一個原因。現在只寫扣掉前置的值（198 ms），ERLE 與語音窗口仍用原始峰值（那段擷取確實含前置）。
2. 舊版把那個 1.2 s 峰值當成 AEC3 的 `stream_delay_ms` 提示，同一段錄音一次消 36.9 dB、下一次只剩 1.5 dB（連跑五次：36.9／1.5／2.2／1.8／28.0 dB）。原因是指示與真實延遲差 1 s，AEC3 的內部延遲估計在兩者之間來回鎖定。現在改成先把擷取位移到與刺激音對齊、提示給 0；同一台機器連跑四次變成 29.2／29.4／29.6／29.9 dB。**這一項會讓 `barge_in` 的判定從亂跳變成可重現**。


