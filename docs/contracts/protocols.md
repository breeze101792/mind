# 傳輸與協議

狀態：draft · 更新：2026-11-18 · 介面編號見 `schemas.md`

## 1. 前端 ↔ daemon

| 項目 | 決定 |
| --- | --- |
| 傳輸 | Unix domain socket，預設 `$XDG_RUNTIME_DIR/mind-<hash8>.sock`（未設則 `/tmp/mind-<uid>-<hash8>.sock`）；可用 `socket_path` 覆寫。執行期檔案，不放在 `.mind/` |
| 方向 | 前端發起連線；daemon 從不主動連前端 |
| 框架 | newline-delimited JSON（NDJSON），UTF-8，一行一則訊息 |
| 行長上限 | 1 MiB；超過即斷線並記 log |
| 順序 | 同一連線內保證順序；不同任務的事件可交錯，但每個事件都帶可歸屬的 id |
| 心跳 | 前端每 30 s 送 `ping`；daemon 60 s 未收到即視為離線，釋放該連線 |
| 版本 | 連線第一則必須是 `hello`；daemon 回 `hello.ok` 或 `hello.reject` |
| 並發 | 允許同時多條連線，但同一 session 只允許一條主控連線；其他連線一律拒絕（P1 不提供觀察者） |

訊息語意：

- 前端→daemon 的訊息帶 `type` 與可選 `id`；daemon 對需要回應者以相同 `id` 回 `ack` 或 `error`。
- daemon→前端的事件**不保證**對應到某一則請求（任務完成、權限詢問、啟動通知都是非請求觸發）。前端必須以事件為準，不得假設「送一則、收一則」。
- 事件可帶 `session_id`；帶 `session_id` 者只送給綁定該 session 的連線，其餘廣播。`permission.*` 一律帶 `session_id`，因此重連不影響權限詢問。
- 斷線即取消該連線上的權限詢問，視為 deny（`gateway` 記錄了發起連線，因此可精確取消）。
- 任何一則無法解析的訊息回 `error` 並繼續，不中斷連線。
- **同一連線內的因果順序也是語意的一部分。** 語音前端在同一個執行緒送 `turn.cancel`／`input.text`／`input.state`，因此「使用者講完」這件事一定是 `input.text`（若有）先到、`input.state{capturing:false}` 後到（ADR-0015）。核心可以依賴這個順序，但不得依賴它以外的訊息順序。
- `input.state` 是控制訊息：不帶 `id`、不回 `ack`、不產生匯流排事件。連線斷開即視為 `capturing=false`。

## 2. daemon ↔ MCP server

| 項目 | 決定 |
| --- | --- |
| 協議版本 | MCP 2026-07-28（無 `initialize`、無 session、無伺服器發起請求） |
| 本地 server | stdio，由 daemon 以子行程啟動 |
| 遠端 server | Streamable HTTP；不使用已棄用的 HTTP+SSE |
| 工具命名 | `<server_name>.<tool_name>`；`server_name` 取自設定鍵，衝突即拒絕啟動 |
| 分頁 | 依 `nextCursor` 逐頁取完；不假設頁大小 |
| 逾時 | `tools/list` 10 s、`tools/call` 預設 30 s，可依 server 覆寫 |
| 健康檢查 | 啟動時 `server/discover` + `tools/list`；執行中失敗即標記 server 不可用，30 s 後重試 |
| 工具定義完整性 | 每次重連快取 `tools/list` 的雜湊；變動則比對 schema，變動的工具在下次呼叫前強制 `ask` |

客戶端職責（協議本身不提供，必須自己做）：

1. 跨 server 命名空間與衝突處理。
2. 工具描述與 schema 的快取、差異比對（防 rug pull）。
3. 呼叫前的權限決策（見 `modules/tool-gateway.md`）。
4. 結果驗證、截斷、稽核。
5. 逾時與重試；重試只針對連線錯誤，不針對工具回報的業務錯誤。
6. 不得假設伺服器會發起任何請求；elicitation 以 `InputRequiredResult` 形式出現在 `tools/call` 回應中，本專案一律回 `decline`（v1 不支援）。

## 3. daemon ↔ LLM provider

| 項目 | 決定 |
| --- | --- |
| 形式 | HTTP，OpenAI 相容 `/v1/chat/completions` 串流（Ollama 原生 API 作為第二 adapter） |
| 串流 | SSE，逐塊解析；首字時間自請求送出起算 |
| 工具呼叫 | `tools` 參數帶 JSON Schema；回應中的 `tool_calls` 逐個完整組裝後才執行 |
| 逾時 | 連線 1500 ms；首字 `llm.first_token_budget_ms`（預設 1000）；單次請求 `llm.request_timeout_ms`（預設 120000），與回合總時長無關 |
| 重試 | 連線失敗或 5xx 重試一次，退避 300 ms；首字逾時不重試，直接降級告知 |
| 取消 | 取消即關閉串流連線；已產生但未送出的內容丟棄 |

## 4. 時間、單位與識別字

- 所有時間戳為 ISO 8601 含時區偏移，精度到毫秒。
- 所有門檻以毫秒為單位、以 `_ms` 結尾；位元組以 `_bytes`；token 數以 `_tokens`。
- 所有 id 為 ULID（26 字元，字典序即時間序），除 `session_id` 亦為 ULID。
- 事件 `type` 為 `domain.action` 小寫點分格式；新增事件不得改變既有 `type` 的語意。
