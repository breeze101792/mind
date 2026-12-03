# ADR-0023：裝置埠（播放與收音）與 miniaudio 後端

狀態：accepted（已實作 2026-12-02；主機 604 通過，macOS 實機未驗）· 2026-12-02 · 修改 MOD-0011 的播放、收音與校正章節；新增 `[audio] player` 設定鍵；改寫 `ERR-AUD-003`、新增 `ERR-AUD-009`；取代 ADR-0014 中「用 `F_SETPIPE_SZ` 縮管線」的實作手段（語意不變）

## 問題

使用者要求 macOS 與 Linux **能力相同**：收音、播放、暫停後續播、三種插話模式、三步校正。今天 `audio/devices.py` 只有一套實作，直接綁死 `arecord`／`aplay`；`audio/calibrate.py` 另外綁死 `parec`／`paplay`。macOS 上四個指令都不存在，語音層完全不能啟動。

實測（2026-12-02，MacBook M2／8 核／16 GB，macOS 26，ffmpeg 9.0.2）：

| 事實 | 數字 |
| --- | --- |
| macOS 管線容量 | 65536 bytes，且**沒有** `fcntl.F_SETPIPE_SZ`（`hasattr` 為假） → 24 kHz 下 1.37 s，不可能像 Linux 一樣縮到 4 KiB |
| ffmpeg `audiotoolbox` 播放 | 開始前先吞 **116 KB**（24 kHz 約 **2.2 s**），之後才照實際速率反壓；`-h muxer=audiotoolbox` 只有 `list_devices` 與 `audio_device_index`，沒有緩衝旋鈕 |
| 既有 Linux 值 | 管線 4 KiB + `aplay` 150 ms → `playback_buffer_ms` 0.17 s |
| ADR-0016 的前提 | 暫停後的回音尾巴必須 < 約 276 ms |
| `pywebrtc-audio` 0.2.0 | 有 macOS arm64 wheel；`EchoCanceller` 在本機建得起來、`process()` 回傳 160 個樣本 |
| `sherpa-onnx` 2.0.1 | 有 macOS arm64 wheel，ASR／Kokoro 不受影響 |

也就是說：用「叫一個外部程序播」的方式，**在 macOS 上不可能達到 300 ms 靜音與 AEC 對齊**。ffmpeg 的 2.2 s 超前會同時造成三件事——暫停變慢、參考訊號跑在麥克風前面約 2.2 s（超出 `estimate_delay` 的 0.3–2.0 s 搜尋窗）、`door` 模式把我們自己的尾巴當成使用者。

## 決策

### 1. 播放與收音抽成一個**裝置埠**，平台只是它的實作

埠的契約（細節在 `modules/audio-pipeline.md`「裝置埠」一節）：

```
write(samples, cancel, pause) -> int     # 阻塞到被接受；回傳被接受的樣本數，all-or-raise
abort()                                  # 立即靜音，不 drain
close(drain: bool)                       # drain=true 先播完手上已有的樣本
rate                                     # 播放取樣率
lag_ms                                   # 已接受、尚未被聽到的時間，由校正量測後宣告
error                                    # 裝置遺失時非 None
```

`pause` 的語意是**不消耗**：佇列不動，恢復時從同一個樣本繼續。`abort` 的語意是**清掉佇列**再餵靜音——不能只是「停止消耗」，否則生產者會卡在阻塞寫入裡，`_handle_interrupt()` 永遠跑不到，整個 session 靜音。

### 2. macOS 用 miniaudio，Linux 保留現有實作

| 平台 | 播放 | 收音 | 狀態 |
| --- | --- | --- | --- |
| macOS | `miniaudio` 1.73（C 庫 0.11.26，MIT） | 同上 | 本次實作 |
| Linux | `aplay`（4 KiB 管線＋150 ms 緩衝） | `arecord` | **搬到埠後面，行為不變；本次沒有 Linux 機器，標記未重驗** |

`miniaudio` 的實測依據：

- wheel：cp311–cp314，macOS arm64/x86_64、manylinux x86_64/aarch64、musllinux、Windows → **不需要任何系統音訊庫**（PortAudio 在 Linux 需要 `libportaudio2`）。
- `PlaybackDevice(output_format, nchannels, sample_rate, buffersize_msec, callback_periods, device_id)`：`buffersize_msec` 設的是 **period**，不是總緩衝。
- `device.start(generator)` 是 **pull**：裝置每次送 `required_frames`，generator 必須回剛好的量（綁定層只搬回傳的位元組，不會補靜音）。這正好是「暫停＝不消耗、恢復＝同一個讀指標」需要的模型。
- 它**沒有**可靠的裝置狀態 API（README 自列 TODO：reroute 還在用已棄用的 stop callback）。

參數（程式常數，不是設定鍵）：

| 常數 | 值 | 理由 |
| --- | --- | --- |
| 播放 period | 20 ms | 與既有的 20 ms 切片同粒度；暫停的量化點從「切片」變成「period」，量級不變 |
| `callback_periods` | 2 | 總裝置緩衝 40 ms |
| 佇列深度 | 3 個 period（60 ms） | 一個 period 在播、一個在裝置裡、一個在手上；暫停延遲上界 ≈ 60 + 40 = 100 ms，仍低於 276 ms |
| 收音 period | 32 ms（512 samples @ 16 kHz） | 等於一個 VAD 音框，橋接層不需要再切 |
| 收音佇列深度 | 4 個 period（128 ms） | 只用來吸收排程抖動。滿了就丟最舊並計數，`session --debug` 印出次數；**丟棄是症狀，不是策略**（表示擷取執行緒跟不上，ASR 會缺字） |

### 3. `ERR-AUD-003` 只表示「裝置遺失」，欠載另立 `ERR-AUD-009`

舊文件寫 `ERR-AUD-003` 是 underrun，程式卻用它表示「播放器死掉」。兩種失敗的處置相反，必須分開：

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-AUD-003` | 裝置遺失（`MiniaudioError`、裝置關閉、`error` 非 None） | 丟棄播放器（`_SpeakerSlot.discard`）、下一句重開、記 warning |
| `ERR-AUD-009` | 單次欠載（generator 要的比佇列多） | 補靜音、記錄、**不**丟棄播放器、不重播 |

### 4. 校正走同一條埠

`mind-audio calibrate` 的三步必須量**執行期實際用的那個裝置與那條路徑**：刺激音也用埠播放（macOS 不再另用 `afplay`），收音也用埠。Linux 的 `parec`／`paplay` 不動——`operations/calibration.md:189` 記錄過：`parec` 少了 `--latency-msec=50` 會讓 ERLE 失真，換成 `arecord` 會把那個缺陷帶回來。

`playback_buffer_ms` 由第 3 步量測並寫進 `calibration.toml`；`lag_ms` 是埠回報的執行期值，兩者都只描述「已寫入、還沒被聽到」這一段，開麥判定仍然只讀時間軸（不重複計算）。

`estimate_delay` 的搜尋窗下界從 0.3 s 改成 `DELAY_SEARCH_MIN_MS = 20`（上界維持 2.0 s）。理由：延遲＝埠的 `lag_ms` ＋聲學路徑，Linux 是 0.17 s＋房間、macOS 約 0.1 s＋筆電的近距離，0.3 s 會讓後者落在窗外，校正回傳錯的峰值、ERLE 失效。兩個平台一起改，Linux 的房間峰值不變。

### 5. GPT-SoVITS 不在 macOS 範圍

上游 `install.sh --device MPS` 實際是 `USE_CPU=true`（`install.sh:131-133`），`tts_infer.yaml` 只列 `cuda`／`cpu`，真 MPS 推論要第三方 fork。上游 README 自己給的數字是 v2ProPlus 在 **M4 CPU 的 RTF 0.526**；本機是 M2，會更慢，接近 1 倍實時，而語音預算是端到端 1.2–2.0 s。預設引擎是 `edge`，Kokoro 有 arm64 wheel，兩者不受影響。`setup.sh` 在 macOS 上直接拒絕 `--with-gpt-sovits`，並說明原因。

## 否決的替代方案

| 方案 | 否決原因 |
| --- | --- |
| ffmpeg `avfoundation` + `audiotoolbox` | 實測 2.2 s 超前（上表）。暫停、AEC 對齊、`door` 模式全都不成立；沒有緩衝旋鈕 |
| 縮 macOS 的管線（`F_SETPIPE_SZ`） | macOS 沒有這個介面；管線固定 64 KiB |
| PortAudio（`sounddevice`） | 能力足夠，但 Linux 需要系統的 `libportaudio2`，而 `sounddevice` 的模型是「回呼直接給緩衝」，要自己再包一層才對得上 `required_frames` 的 pull 語意；miniaudio 的 generator 就是那個模型 |
| SoX `rec`／`play` | 多一個 brew 依賴，緩衝不可控，跟 ffmpeg 同一個問題 |
| mpv IPC | 多一個外部行程與 JSON IPC，暫停語意要重寫，`written` 記帳對不上 |
| CoreAudio 走 ctypes／PyObjC | 自己維護一層 AudioQueue 的生命週期，成本遠大於一個 wheel |
| 只在 macOS 上降級 `half-duplex` | 使用者要求能力對等；降級等於拒絕需求 |

## 後果

- **Linux 這次不重驗。** `aplay` 路徑只是搬到埠後面，行為不變；沒有 Linux 機器就沒有數字，文件與 `mind.toml.example` 要明講這一點。等有機器時才決定要不要也換 miniaudio。
- **暫停的量化點變粗**：從 20 ms 切片變成一個 period（20 ms）＋佇列殘量，上界約 100 ms。ADR-0014 的「不重播、從停住的樣本繼續」不變。
- **`close()` 有兩種**：`drain`（速率切換、session 結束要播完）與 `abort`（插話要立刻安靜）。`aplay` 的 drain 是行程自己收尾；miniaudio 要在埠裡等佇列排空，上限 `lag_ms + playback_margin_ms`。
- **GIL 是新的風險點**：generator 跑在 miniaudio 的音訊執行緒上，要拿 GIL 才搬得動樣本。埠的實作**不得**在 generator 裡做重採樣、浮點轉整數或 sanitize；那些留在播放執行緒（RISK-0005 的延伸）。
- **熱插拔不可靠**：拔耳機、切換輸出沒有可靠的通知。`ERR-AUD-003` 的偵測因此包含「generator 連續 N 次拿不到樣本」這個條件；實機要量的是「換裝置後下一個回合還能不能出聲」。
- **麥克風權限**：macOS 第一次收音會跳 TCC 授權。拒絕時 CoreAudio 回傳全零，不會報錯，所以要靠第 1 步校正的噪音底判定（`noise floor` 貼近 0 且 `speech_level_rms` 也貼近 0 = 沒有真的收到音）。
- **兩份後端要各自驗**：埠的契約測試對兩個實作都要跑；Linux 那份在沒有機器時標 `unverified`，不得當成已驗證寫進 `trace.md`。

## 實作清單

| 檔案 | 變更 |
| --- | --- |
| `src/mind/audio/player.py`（新） | `Speaker` protocol、`write_slices`（20 ms 切片、`cancel`／`pause`）、`_encode`、`open_speaker(cfg, rate, device)` 工廠 |
| `src/mind/audio/player_alsa.py`（新） | 今天 `devices.py` 的 `aplay` 實作搬過來（含 `_cap_pipe`、`SPEAKER_PIPE_BYTES`、`SPEAKER_BUFFER_US`），行為不變 |
| `src/mind/audio/player_miniaudio.py`（新） | `PlaybackDevice` + generator；period 20 ms、`callback_periods=2`、佇列 3 個 period；`abort` 清佇列；`close(drain)`；`error` 由 `MiniaudioError`／裝置停止／連續欠載判定 |
| `src/mind/audio/capture.py`（新） | 收音埠：`arecord` 與 miniaudio 兩個實作、carry 切成 `frame_samples`、`discard()` |
| `src/mind/audio/devices.py` | 只留 `wav_frames`、`microphone_frames`、`_decode`；刪掉沒有人呼叫的 `play()` |
| `src/mind/audio/app.py` | 改從 `player`／`capture` import；`_SpeakerSlot.open()` 的速率切換用 `close(drain=True)`；`discard()` 依 `error` 而非短寫；`_session()` 啟動時做一次後端可用性檢查，失敗回 `ERR-AUD-001` |
| `src/mind/audio/calibrate.py` | 收音與刺激音改走埠（Linux 保留 `parec`／`paplay` 分支）；`estimate_delay` 下界改 `DELAY_SEARCH_MIN_MS = 20` |
| `src/mind/core/config.py` | `audio.player`（`auto`／`miniaudio`／`alsa`）與驗證；名稱不在清單或本平台沒有 → `ERR-CFG-004` |
| `src/mind/daemon/main.py` | `_is_daemon_process()` 依平台（`/proc` 或 `ps -p <pid> -o command=`）；取不到名稱時回「無法確認」，`stop()` 不送訊號 |
| `src/mind/audio/app.py`（CLI） | 新增 `devices` 子命令（唯讀列舉） |
| `pyproject.toml` | 加 `miniaudio>=1.73`（兩平台都有 wheel；Linux 仍用 `alsa` 後端，套件只是契約測試與未來切換用） |
| `start.sh` | 空陣列展開改成 bash 3.2 可用的寫法 |
| `setup.sh`（專案根目錄） | macOS 拒絕 `--with-gpt-sovits`（結束碼 2，附原因） |
| `mind.toml.example` | 新增 `player`，改兩個裝置的註解，`tts_engine` 旁註明 macOS 不安裝 GPT-SoVITS |

## 驗證

| 條款 | 方法 |
| --- | --- |
| 埠契約（write／pause／abort／drain／short write） | 單元，對兩個實作各跑一次 |
| 插話到喇叭真正安靜 ≤300 ms | 實機（loopback 或錄音），macOS 必須重量，不得沿用 Linux 的 0.17 s |
| 實際 period 與總裝置緩衝 | 實機：量 generator 每次被呼叫的 frame 數與牆鐘時間 |
| `playback_buffer_ms` | 實機：`calibrate` 第 3 步 |
| AEC 延遲與 ERLE | 實機：`calibrate` 第 2 步；`estimate_delay` 的 0.3 s 下界要按新延遲重定 |
| ASR＋TTS 同時跑時的音訊執行緒欠載 | 實機：合成與辨識同時進行 10 分鐘，計 `ERR-AUD-009` 次數 |
| 裝置遺失後下一句重開 | 實機：播放中拔耳機／切輸出 |
| 麥克風 TCC 被拒絕 | 實機：第一次收音拒絕授權，第 1 步校正給出明確訊息 |

### 實機結果（2026-12-03，MacBook M2，內建麥克風與喇叭）

| 項目 | 量到的 |
| --- | --- |
| 播放緩衝 | `playback_buffer_ms` 60–63 ms；5 s 音寫了 5.06 s（反壓成立） |
| 麥克風 | TCC 已授權；noise floor 0.00078、speech level 0.0305 |
| 延遲 | 198–199 ms（已扣掉量測的 1 s 前置） |
| ERLE | 14.58–14.96 dB（連跑四次），落在 `door`，門檻 0.061 |
| 未量 | 插話到喇叭真正安靜的 300 ms、熱插拔、10 分鐘觀察 |

驗證過程修掉兩個量測本身的缺陷（都寫進 `operations/calibration.md` §12）：

1. **`delay_ms` 含量測前置**：`play_and_capture` 先收音 1 s 才播刺激音，峰值因此多 1 s；舊版把整個峰值寫進檔案（Linux 的 1203 ms 同理）。現在只寫扣掉前置的值。
2. **ERLE 不重現**：把 1.2 s 的峰值當 AEC3 的 `stream_delay_ms` 提示，同一段錄音會在 0.7–18.4 dB 之間跳（五次），`barge_in` 跟著在 `aec`／`door` 之間翻。改成先把擷取位移到與刺激音對齊、提示給 0 之後，四次量到 14.58–14.96 dB。**校正的判定因此變成可重現**；這比原本的「靠 AEC3 自己猜」可靠。
