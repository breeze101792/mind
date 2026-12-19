# mind

本機的個人助理：中文對話、英文程式；文字介面與語音介面共用同一個常駐 daemon。設計文件在 `docs/README.md`，這份只放怎麼用。

## 前置

> 下載不設時限。慢就慢，讓它跑完；要中止由你決定，不是計時器決定。中斷後重跑會續傳。


```bash
./setup.sh                    # 第一次：依賴、兩個語音模型、mind.toml（可重跑，會續傳）
./setup.sh --with-qwen3-tts   # 選用：本機 Qwen3-TTS 引擎（speech.cpp + 2.29 GB 權重）
```

`setup.sh` 只做一次性的準備；之後所有命令都走 `./start.sh`。`start.sh` 第一次執行也會自己建立這臺機器的 venv（`.venv_<host>`）。

模型放在 `.mind/models/`，不進版控：

```
.mind/models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20   語音辨識（中英雙語，511 MB）
.mind/models/kokoro-multi-lang-v1_0                         語音合成
.mind/models/speech-cpp/                                    選用：Qwen3-TTS 的 GGUF（--with-qwen3-tts）
```

## 兩個終端

```bash
# 終端 A：daemon（前景執行，Ctrl-C 停止）
uv run mind daemon

# 終端 B：文字對話
uv run mind

# 終端 B（另一種）：語音對話
uv run mind-audio session
```

daemon 沒開時，CLI 會以結束碼 3 結束並提示要跑哪一行。**不做自動啟動**。

改了程式或設定要換掉跑著的 daemon：`uv run mind daemon --restart`（先停舊的，再由同一個指令接手）。只想停：`uv run mind daemon --stop`。

## 常用指令

| 指令 | 用途 |
| --- | --- |
| `uv run mind` | 文字對話 |
| `uv run mind daemon` | 前景執行 daemon（等於 `daemon --start`） |
| `uv run mind daemon --restart` | 停掉舊的、原地接手（改完程式或設定後用） |
| `uv run mind daemon --stop` | 送 SIGTERM，等它關完 |
| `uv run mind status` | 設定、資料目錄、socket、模型、server 數 |
| `uv run mind sessions` | 最近的 session 與首句 |
| `uv run mind tools` | 已設定的 MCP server 與工具權限 |
| `uv run mind version` | 版本 |
| `uv run mind --json` | 事件以 JSON 逐行輸出（測試、腳本用） |
| `uv run mind-audio session` | 語音對話（麥克風 ↔ 喇叭） |
| `uv run mind-audio session --headphones` | 戴耳機時用：可以在助理說話時插話 |
| `uv run mind-audio calibrate --yes` | 量測房間並寫 `.mind/calibration.toml`（會播放約 6 秒） |
| `uv run mind-audio say "text" --out x.wav` | 只做語音合成 |
| `uv run mind-audio transcribe x.wav` | 只做語音辨識 |
| `uv run mind-audio listen x.wav` | 辨識並用 VAD 切成一句一句 |
| `uv run mind-audio compare --out DIR` | 同一批句子用各引擎合成，供盲聽比較 |
| `uv run mind-audio compare --engines kokoro,edge --out DIR` | 本機 Kokoro 與雲端 Edge 對照 |
| `uv run mind-audio compare --engines qwen3_tts --out DIR` | 本機 Qwen3-TTS（要先起 `speech serve`，或設 `qwen3_tts_autostart`） |

### 選項

`mind` 的旗標：

| 旗標 | 作用 |
| --- | --- |
| `--config PATH` | 指定設定檔（預設 `./mind.toml`） |
| `--json` | 輸出原始事件，一行一個 JSON（給腳本與測試） |
| `--session ID` | 接續指定 session |
| `--new` | 開新 session |

`mind-audio` 的旗標：

| 指令與旗標 | 作用 |
| --- | --- |
| `session` | 麥克風 ↔ 喇叭對話 |
| `session --headphones` | 戴耳機：播放中仍收音，可插話 |
| `session --wav FILE --out PREFIX` | 檔案進、`PREFIX-N.wav` 出，不需要麥克風 |
| `calibrate --yes` | 量測房間並寫設定（會播放約 6 秒） |
| `calibrate --yes --dry-run` | 只量測、不寫檔 |
| `compare --out DIR` | 同一批句子用各引擎合成，供盲聽 |
| `say "text" --out FILE` | 只合成，`--speed` 調整語速 |
| `transcribe FILE` | 只辨識 |
| `listen FILE [--realtime]` | 辨識並用 VAD 切成一句一句 |

每個指令都可以 `-h`，說明含範例：

```bash
uv run mind -h
uv run mind-audio -h
uv run mind-audio session -h
```

對話中的指令：`/exit`、`/new`、`/jobs`、`/help`；`Ctrl-C` 取消目前回合。

## 語音引擎

`[audio] tts_engine` 選一個，核心程式不變：

| 值 | 在哪跑 | 用什麼 | 適合 |
| --- | --- | --- | --- |
| `edge`（預設） | 雲端，免金鑰 | 微軟朗讀通道的 Azure 神經語音 | 什麼都不用裝；中文表現好，英文帶腔 |
| `kokoro` | 本機 CPU | `.mind/models/kokoro-multi-lang-v1_0` | 完全離線；每個語言一個引擎，換語言就是換聲音 |
| `gpt_sovits` | 本機 GPU + HTTP | 你自己 clone 的 GPT-SoVITS | 想複製特定音色 |
| `qwen3_tts` | 本機 GPU + HTTP | speech.cpp 跑 Qwen3-TTS-1.7B | 一個模型同時有中英母語音色；首音最快 |

### 本機 Qwen3-TTS（`tts_engine = "qwen3_tts"`）

決策與實測見 `docs/architecture/decisions/ADR-0024-local-qwen3-tts.md`；模組細節見 `docs/architecture/modules/audio-pipeline.md`。

**安裝**（一次）：

```bash
./setup.sh --with-qwen3-tts
```

它做三件事：把 speech.cpp 預編譯包裝到 `~/.local/share/speech.cpp/`、連到 `~/.local/bin/speech`（不改你的 shell PATH）、把 `qwen3-tts-1.7b` 的 Q8_0 GGUF（2.29 GB）下載到 `.mind/models/speech-cpp/`。Linux 需要 Vulkan：`vulkan-icd-loader` + `nvidia-utils`（或對應廠商的 ICD），缺了會直接報錯而不是在 ggml 裡失敗。

**手動安裝**（想自己控制版本或路徑時）：

```bash
curl -fsSL https://raw.githubusercontent.com/nyosegawa/speech.cpp/main/install.sh | sh -s -- --no-modify-path
speech devices                                   # 確認 GPU 名稱，例如 Vulkan1
SPEECH_MODEL_DIR=$PWD/.mind/models/speech-cpp speech pull qwen3-tts-1.7b
```

**設定**：

```toml
[audio]
tts_engine = "qwen3_tts"
voice_policy = "auto_turn"          # 純英文回合用 ryan，其餘 dylan
qwen3_tts_url = "http://127.0.0.1:8080"
qwen3_tts_voice = "ryan"            # 英文聲音（aiden | ryan）
qwen3_tts_voice_zh = "dylan"        # 中文聲音（dylan | eric | serena | uncle_fu | vivian）
qwen3_tts_max_seconds = 30.0
qwen3_tts_autostart = true          # frontend 自己拉起 speech serve
qwen3_tts_binary = "/home/<you>/.local/bin/speech"
qwen3_tts_model = "qwen3-tts-1.7b"
qwen3_tts_device = "Vulkan1"        # speech devices 印出的名字
qwen3_tts_model_dir = "/abs/path/to/.mind/models/speech-cpp"
```

`qwen3_tts_autostart = false` 時要自己開：`speech serve qwen3-tts-1.7b --device Vulkan1`。

**驗證**（不需要麥克風）：

```bash
uv run mind-audio compare --engines qwen3_tts --out /tmp/ab   # 看檔案與合成時間
uv run mind-audio say "把 model 換成 v2 再跑一次" --out /tmp/a.wav
```

**實測**（RTX 2070 8 GB，Vulkan，Q8_0，2026-12-19）：首塊 40–100 ms、前導靜音 81–96 ms、RTF 0.24、約 2.4 GB 顯存。對照 Edge：首塊 500–670 ms、前導 160–350 ms。

**已知限制**：

- **只用 1.7B**。0.6B 的前導靜音 383–839 ms，吃掉延遲預算。
- **`tts_speed` 無效**：這個模型沒有語速選項，speech.cpp 會拒絕它沒有的成員，所以 adapter 不送。
- **句內中英混說沒有改善**：`language` 是每請求一個標記。混說句的可懂度與 Edge 中文聲音同級，量測見 ADR-0024。
- **一次跑飛**：二十次取樣出現一次（2 s 的句子合成 12.5 s）。`qwen3_tts_max_seconds` 是護欄；卡住時該句會被丟棄（REQ-VOICE-023）。
- **GPU 會一直被佔用**：`autostart` 起的伺服器在 frontend 結束時才關。

**切回 Edge**：`tts_engine = "edge"`，其餘鍵留著無害。

## 測試

| 指令 | 內容 | 會出聲 |
| --- | --- | --- |
| `uv run pytest` | 單元與整合，92 個 | 否 |
| `uv run pytest -m model` | 真的語音模型與 LLM，8 個 | 否 |
| `uv run pytest -m hardware -s` | 房間回音與 AEC 量測 | **是**（約 6 秒） |

**每一輪交付前必跑**：`uv run pytest -m model tests/test_conversation.py -s`。它跑三輪真實對話（記住偏好、追問、再追問），確認回合同時具備「有回答、上下文延續」；這是唯一能代表「它還像在對話」的檢查。

## 檔案位置

| 內容 | 路徑 |
| --- | --- |
| 設定 | `./mind.toml`（`--config` 或 `$MIND_CONFIG` 可覆寫） |
| 資料（session、記憶、筆記、索引、log） | `./.mind/` |
| 校正結果 | `./.mind/calibration.toml`（覆蓋 `[audio]`，刪掉即恢復手寫值） |
| 語音引擎 | `[audio] tts_engine`（`edge` 預設／`kokoro`／`gpt_sovits`／`qwen3_tts`）、`asr_engine`（`sherpa` 預設／`qwen3`） |
| 本機 Qwen3-TTS 的執行時 | `~/.local/bin/speech`（speech.cpp，`install.sh --no-modify-path`），模型在 `.mind/models/speech-cpp/` |
| 語言 | ASR 用中英雙語模型；`voice_policy` 決定 TTS 用哪個音色（見下節） |
| socket、pid | `$XDG_RUNTIME_DIR/mind-<hash>.sock` |

刪掉 `.mind/` 就等於完全移除；沒有其他殘留。

## 校正

喇叭、麥克風、房間都會影響判定，所以不要手調：

```bash
uv run mind-audio calibrate --yes
```

它會量噪音底、語句音量、回音延遲、語句 ERLE，然後決定：

| 語句 ERLE | 插話模式 |
| --- | --- |
| ≥ 30 dB | `aec`：播放中照常收音，殘餘比值判定 |
| 12–30 dB | `door`：只收超過「AEC 殘餘 × 2」的音框，要大聲才插得斷 |
| < 12 dB | `door` 或 `half-duplex`：殘餘太吵，門檻會高到幾乎插不進 |

## 疑難排解

| 症狀 | 原因與處理 |
| --- | --- |
| `mind` 結束碼 3 | daemon 沒開；先跑 `uv run mind daemon` |
| `another daemon is already listening` | 已經有一個在跑；`uv run mind status` 看 pid，或用 `uv run mind daemon --restart` 換掉它 |
| 改了程式但行為沒變 | daemon 還是舊行程；`uv run mind status` 看 pid，再 `uv run mind daemon --restart` |
| daemon 完全沒輸出 | 檢查 `.mind/logs/mind.log`；啟動第一行 log 會立刻寫出 |
| 沒有聲音 | `pactl get-default-sink`；確認音量與裝置 |
| 開頭掉字 | 麥克風收到的語音太小；`calibrate` 的 `speech_level_rms` 低於 0.02 就是餘裕不足 |
| 它自己插話 | 依校正結果決定；`half-duplex` 時不會。戴耳機時用 `--headphones` |
| 中文回答聽不懂 | 已知限制：中文 TTS 可懂度不足，目前以英文為主 |

## 目前的限制

- ASR 是中英雙語模型（511 MB），輸出簡體；低訊噪比時仍會選錯語言。
- 插話依校正結果決定，這台機器判定為 `half-duplex`，因此**播放時不能插話**。
- 句內中英混說對每個 TTS 引擎都是未解問題：`voice_policy` 只能決定整個回合用哪個音色（ADR-0020／ADR-0024）。
- 尚未實作：Silero VAD、`asr.partial` 上報 daemon、ruff／mypy。

## 開發

```bash
uv run python scripts/prompt_eval.py   # 用真實模型替候選提示詞評分
```

```bash
uv run pytest -q              # 92 個
uv run pytest -m model        # 需要本機 Ollama 與模型
```

設計與契約：`docs/README.md`。改行為前先讀它，程式與文件不一致時以文件為規格。
