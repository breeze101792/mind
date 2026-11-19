# 建置

狀態：draft · 更新：2026-11-18 · 設計階段文件，實作後由 `toolchain-engineer` 接手

## 工具鏈

| 項目 | 版本 | 說明 |
| --- | --- | --- |
| Python | ≥ 3.11 | MCP SDK 宣稱 ≥3.10，README 寫 3.11+；以 wheel 實測為準（`research/mcp-facts.md`） |
| 套件管理 | `uv` | 鎖檔 `uv.lock` 入版控 |
| 測試 | `pytest` + `pytest-asyncio` | |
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
uv sync                          # 安裝依賴
uv run mind daemon               # 前景跑 daemon（唯一模式）
uv run mind                      # 另開終端跑 CLI
uv run pytest -q                 # 全部測試
uv run pytest -q -m "not slow"   # 略過慢測試
uv run pytest -m model -q        # 真模型：串流、工具對話覆蓋（tests/test_live_tools.py）
uv run pytest -m model -q tests/test_live_tools.py -k fs_find   # 只跑一個工具
uv run ruff check src tests
uv run mypy src/mind/core
```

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
