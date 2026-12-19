# 建置

狀態：draft · 更新：2026-11-18 · 設計階段文件，實作後由 `toolchain-engineer` 接手

## 工具鏈

| 項目 | 版本 | 說明 |
| --- | --- | --- |
| Python | ≥ 3.11 | MCP SDK 宣稱 ≥3.10，README 寫 3.11+；以 wheel 實測為準（`research/mcp-facts.md`） |
| 套件管理 | `uv` | 鎖檔 `uv.lock` 入版控 |
| 測試 | `pytest` + `pytest-asyncio` + `pytest-cov` | |
| 執行 | `uv run` | 不安裝到系統；無 console script |
| 型別 | `ruff` + `mypy --strict`（新程式碼） | 不追求全專案 strict，先守住 `core/` |
| 格式化 | `ruff format` | 與 lint 同工具，減少設定 |

不引入：容器作為開發前提、Celery／Redis、FastAPI。daemon 只需 asyncio 與 socket。

## 平台

兩個平台都要能跑，能力對等（ADR-0023）。Python 依賴完全相同，差別只在系統工具與音訊裝置。

| 項目 | Linux（參考機，x86_64） | macOS（arm64） |
| --- | --- | --- |
| Python | 3.11+（實測 3.12） | 3.11+（實測 3.12.13，uv 管理的 CPython） |
| 音訊 I/O | `arecord`／`aplay`（ALSA） | `miniaudio` 1.73 wheel，**不需要** brew 的音訊庫 |
| 校正收音／播放 | `parec`／`paplay`（PulseAudio；`--latency-msec=50` 不可省） | 與執行期同一條裝置埠 |
| MP3 解碼（Edge） | `ffmpeg` | `ffmpeg`（brew：`brew install ffmpeg`） |
| Shell | bash 4+ | **bash 3.2**（系統內建）；`start.sh`／`scripts/*.sh` 必須在 3.2 下可跑 |
| 麥克風權限 | 無 | 第一次收音會跳 TCC；必須在終端機（或啟動它的 App）允許「麥克風」 |
| GPT-SoVITS | `./setup.sh --with-gpt-sovits`（CUDA） | **不支援安裝**；`./setup.sh` 直接拒絕並說明（ADR-0023）。引擎本身仍可指向另一台機器的 `gpt_sovits_url` |
| Qwen3-TTS | `./setup.sh --with-qwen3-tts`（speech.cpp，Vulkan 預建包） | `./setup.sh --with-qwen3-tts`（Metal 預建包；安裝路徑相同，實機未驗）。需要 `~/.local/bin/speech` 與 2.29 GB 權重（ADR-0024） |

`miniaudio` 的 wheel 有 macOS arm64／x86_64 與 manylinux x86_64／aarch64，不需要 `libportaudio`；Linux 也**不需要**新增系統函式庫。

macOS 上第一次 `mind-audio session` 之前先確認裝置看得到：

```bash
./start.sh audio devices      # mind-audio devices：列出目前後端的輸入與輸出
```

`ffmpeg` 在 macOS 是 Edge TTS 的唯一外部依賴（`tts_edge.py` 用 `pipe:0` 解 mp3）。沒有它，Edge 引擎每一句都會失敗；Kokoro 不需要。

`start.sh` 有三處只能在 bash 4 成立：`mind`、`mind_chat`、`mind_audio` 三個函式裡的 `"${CONFIG_ARGS[@]}"`（空陣列＋`set -u` 在 bash 3.2 直接 `unbound variable`）。改成 `${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"}` 即可，其他部分不需要改。驗證方式就是 macOS 內建的 `/bin/bash`：`/bin/bash ./start.sh version`。

`./setup.sh` 在 macOS 上遇到 `--with-gpt-sovits` 必須**拒絕**（結束碼 2）並印出原因：上游只有 CUDA 與 CPU 建置，CPU 版在 M2 上接近 1 倍實時，達不到語音預算；要用的話把 `gpt_sovits_url` 指向另一台機器。其餘步驟（`uv sync`、兩個模型下載、`mind.toml`）在 macOS 上照常。

`mind.toml.example` 要同步三個地方：新增 `[audio] player = "auto"`，把 `input_device`／`output_device` 的註解從「empty = ALSA default」改成平台選擇子，並在 `tts_engine` 旁註明 macOS 不安裝 `gpt_sovits`（引擎仍可指向遠端）。

## 目錄

```
mind/
├── pyproject.toml
├── src/mind/
│   ├── __main__.py          # 入口：mind / mind daemon
│   ├── config.py            # TOML 載入與驗證
│   ├── daemon/              # socket server、連線管理
│   ├── core/                # turn、jobs、speech、memory、llm、tools、mcp、subagents
│   ├── toolshell/           # 自家 MCP server（唯讀 shell）
│   ├── websearch/           # 自家 MCP server（搜尋與抓頁，MOD-0014）
│   ├── audio/               # P2
│   └── frontends/cli.py
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── fixtures/            # 錄製的工具回應、golden 檔
│   └── conftest.py
└── docs/                    # 本文件集
```

## 常用命令

```bash
./setup.sh                       # 第一次：uv sync、兩個模型、mind.toml（可重跑）
./setup.sh --with-qwen3-tts      # 加上本機 Qwen3-TTS 引擎（speech.cpp + 2.29 GB 權重）
./start.sh daemon                # 前景跑 daemon（唯一模式），終端 A
./start.sh chat                  # 另一個終端跑 CLI
./start.sh voice --debug         # 語音 session（等同 mind-audio session）
./start.sh calibrate --yes       # 量測房間並寫 .mind/calibration.toml（1→3，約 12 秒）
./start.sh audio compare --out D # 其餘 mind-audio 子命令
./start.sh status                # mind status；sessions／tools／version 同理
./start.sh test -q               # pytest；參數原樣接在後面
```

`start.sh` 會用這臺機器的 `.venv_<host>`，第一次執行自動建立。`--config PATH` 放在目標前面即可（`./start.sh --config x.toml daemon`）。

有 `uv` 的機器仍可直接用（`scripts/venv.sh` 內部也是走同一條路）：

```bash
export UV_PROJECT_ENVIRONMENT=".venv_$(hostname)"
uv sync
uv run pytest -m model -q        # 真模型：串流、工具對話覆蓋（tests/test_live_tools.py）
uv run ruff check src tests
uv run mypy src/mind/core
```

**每個 host 一份環境。** 開發機與執行機不同，`uv` 預設的 `.venv` 會把一臺機器的絕對路徑帶到另一臺，症狀是 `python` symlink 指向不存在的 interpreter。一律用 `UV_PROJECT_ENVIRONMENT=.venv_$(hostname)`；`.venv/` 與 `.venv_*/` 都不進版控。沒有 `uv` 時等價做法是 `python -m venv .venv_$(hostname)` 後在裡面 `pip install -e . pytest pytest-asyncio`。

`scripts/venv.sh` 把這件事包成一個指令，兩種機器都能用：

```bash
scripts/venv.sh init                # 建立 .venv_<host> 並安裝依賴（有 uv 用 uv sync）
scripts/venv.sh run python -m pytest -q
scripts/venv.sh run python -m pytest -q --cov=mind.core.compression --cov-branch  # 覆蓋率
scripts/venv.sh run mind daemon
scripts/venv.sh python -c "import sys; print(sys.prefix)"
scripts/venv.sh path                # 印出這臺機器的環境目錄
```

`./setup.sh` 也會設好 `UV_PROJECT_ENVIRONMENT`，所以它的 `uv sync` 不會再建立共用的 `.venv`。如果 `.venv` 又被別臺機器建回來，代表那臺機器還沒設這個變數。

`-m model` 需要真的 Ollama 端點；web 相關案例另需 SearXNG。端點來源：`MIND_LIVE_BASE_URL`、`MIND_LIVE_MODEL`、`MIND_LIVE_SEARXNG_URL`；沒設 `MIND_LIVE_SEARXNG_URL` 時讀本機未進版控的 `mind.toml` 的 `[mcp.servers.web]`，兩者都沒有就 skip 那一組。

## 環境變數

| 變數 | 用途 | 預設 |
| --- | --- | --- |
| `MIND_CONFIG` | 設定檔路徑 | `./mind.toml` |
| `MIND_DATA_DIR` | 資料目錄 | `./.mind`（相對設定檔所在目錄） |
| `MIND_LOG_LEVEL` | 覆寫 log 等級 | 取自設定 |
| `OLLAMA_HOST` | Ollama 端點 | 取自設定 |

## 測試替身

| 替身 | 用途 | 位置 |
| --- | --- | --- |
| `MockProvider` | 依腳本產生串流與工具呼叫，不連網 | `tests/fixtures/mock_provider.py` |
| `RecordedMCP` | 以錄製的 `tools/list` 與 `tools/call` 回應重放 | `tests/fixtures/recorded_mcp.py` |
| `FakeClock` | 控制 `ack_threshold_ms` 等門檻，不靠真實等待 | `tests/fixtures/clock.py` |

門檻測試一律用 `FakeClock`，避免 CI 上以 sleep 造成的 flaky。

## 建置產物

不打包、不安裝。一律以 `uv run` 從 repo 執行，理由見 `deploy.md` §9（不落地到系統）。若之後真的需要單檔，那是另一個決定，屆時另立 ADR。
