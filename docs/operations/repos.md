# 依賴與授權

狀態：draft · 更新：2026-11-19 · 版本以 `uv.lock` 為準，本表記錄**選型理由與授權風險**

## P1（文字核心）

| 依賴 | 用途 | 授權 | 備註 |
| --- | --- | --- | --- |
| `mcp` ≥ 2.3.0 | MCP client／server | MIT | v2 API：`MCPServer`，`FastMCP` 已移除（`research/mcp-facts.md`） |
| `httpx` | LLM provider、遠端 MCP、網頁取用（MOD-0014） | BSD-3 | 串流以 `client.stream`；MOD-0014 只發 GET |
| `pydantic` | 設定與事件 schema 驗證 | MIT | 只用於邊界，不用於內部資料流 |
| `tomli-w` / `tomllib` | 設定讀寫 | MIT | 3.11 起讀取用標準庫 |
| `pytest`、`pytest-asyncio` | 測試 | MIT | 開發依賴 |

標準庫即足夠：`sqlite3`（FTS5）、`asyncio`、`json`、`argparse`、`unittest.mock`。

## P2（語音）

| 依賴 | 用途 | 授權 | 風險 |
| --- | --- | --- | --- |
| `sherpa-onnx` | 串流 ASR（partials） | Apache-2.0 | 中英混說無公開 CER，需自測 |
| SenseVoice-Small（onnx） | ASR 定稿 | 見 repo 授權檔 | 需確認權重授權可再散布 |
| `kokoro`（onnx） | TTS | Apache-2.0 | 中英同句品質無證據 |
| `pywebrtc-audio` | AEC3 | BSD-3 | 需正確 `stream_delay_ms` |
| `silero-vad`（onnx） | VAD | MIT | 對音框敏感，固定 32 ms |

## 明確排除

| 套件 | 原因 |
| --- | --- |
| TEN VAD | Apache-2.0 **外加 Agora 競業條款**，商用路徑有風險 |
| XTTS-v2 | CPML，非商用 |
| F5-TTS | CC-BY-NC-4.0 |
| Piper | 引擎改為 GPL-3.0；若需嵌入散布會傳染 |
| 任何向量資料庫 | 目前需求用 FTS5 即可；避免無謂依賴 |

## 更新政策

- 直接依賴固定確切版本（`==`），間接依賴靠 `uv.lock`。
- 升級一律附一次完整測試；MCP SDK 為 0.x/快速變動區，升級前先讀 changelog，尤其 `MCPServer` API。
- 新增依賴需在本表加一列，含授權與理由；無理由者不加。
