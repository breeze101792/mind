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
./start.sh init                  # 第一次：建立 .venv_<host> 並安裝依賴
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

`scripts/setup.sh` 也會設好 `UV_PROJECT_ENVIRONMENT`，所以它的 `uv sync` 不會再建立共用的 `.venv`。如果 `.venv` 又被別臺機器建回來，代表那臺機器還沒設這個變數。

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
