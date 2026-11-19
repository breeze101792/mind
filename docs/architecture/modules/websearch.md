# MOD-0014 `websearch/`

**用途**：本專案自己擁有的第二個 MCP server，提供對外取用網頁的兩個工具：呼叫使用者自己設定的搜尋服務、抓取指定 URL 的正文。它是 daemon 的子行程，與 `toolshell` 及其他外部 MCP server 地位相同。

**不得做**：不使用 POST／PUT／DELETE；不送出 cookie、不接受 URL 內嵌憑證；不寫入任何檔案；不解析 XML／JSON 的內容（只當文字轉交）；不驗證、不封鎖目標位址（見「刻意不做」）。

**依賴方向**：只依賴標準庫、`httpx`、`mcp`。不被任何核心模組 import（獨立行程，經 stdio 通訊）。

**擁有的狀態**：搜尋端點、逾時、大小上限（皆為啟動參數）。生命週期 = 子行程。不保留跨呼叫狀態，不快取。

**可見性**：行程邊界（MCP server）。

## 啟動

```bash
python -m mind.websearch --searxng-url <endpoint> \
    [--timeout-ms 10000] [--max-bytes 1048576] [--max-redirects 5]
```

`--searxng-url` 必填，缺少即 `SystemExit` 並印出用法。程式碼內**沒有**任何預設端點，也沒有任何個人服務位址。

端點驗證（任一不符即拒絕啟動）：scheme 為 `http`／`https`；不含 userinfo（`user:pass@`）；不含 query 與 fragment；path 結尾的 `/` 去掉。理由：內含 userinfo 會被 httpx 當成 Basic auth 送出，內含 query 會讓 `<endpoint>/search?q=…` 拼接出畸形請求。

### 設定（`mind.toml`，不進版控）

```toml
[permissions.rules]
"web.search" = "allow"
"web.fetch" = "allow"

[tools]
inline = []                     # web tools must stay out of inline: a lookup suspends the turn
inline_timeout_ms = 25000

[subagent]
timeout_ms = 25000              # below the MCP call timeout, so the child can still answer

[mcp.servers.web]
transport = "stdio"
command = "${MIND_PYTHON}"
args = ["-m", "mind.websearch", "--searxng-url", "<endpoint>"]
```

`inline` 留空是刻意的，理由見「與回合的關係」。

`mind.toml.example` 只放同一區塊，端點寫 `<endpoint>` 佔位；該檔案進版控，因此不得出現真實位址或內網 IP。

## PROVIDES（MCP 工具）

兩個工具都回傳 dict，SDK 序列化為 `content` 的**文字**（縮排 2 的空格 JSON）。`structuredContent` 在目前 SDK 不隨 dict 回傳自動產生，因此**模型可見的契約是 `content` 文字**，實作不得依賴 `structured_content`。

### `search`

```json
{"query": "string", "max_results": "integer"}
```

| 參數 | 規則 |
| --- | --- |
| `query` | 必填；去頭尾空白後不得為空；超過 512 字元即截到 512 |
| `max_results` | 預設 8；超出 `1..15` 即夾到端點，不報錯 |

`GET <endpoint>/search?q=<query>&format=json`，回應以串流讀取，解壓後位元組上限 `--max-bytes`。

回傳：

```json
{
  "items": [{"title": "string", "url": "string", "snippet": "string", "engine": "string"}],
  "answers": ["string"],
  "truncated": false
}
```

- `items` 由後端 `results` 逐筆取出；每欄強制轉為字串，缺欄位即空字串；上限 `title` 200、`url` 2000、`snippet` 300、`engine` 40 字元（以字元數計，不是位元組）。
- `snippet` 取後端 `content`。`answers` 取後端 `answers`，最多 3 條，每條 300 字元；非字串元素丟棄。
- 後端缺 `results` 視為空結果，不是錯誤。
- `truncated` 為真代表：結果筆數超過 `max_results`，或下述的自我上限生效。回應本文超過 `--max-bytes` 時無法解析，回 `ERR-WS-002`。

### `fetch`

```json
{"url": "string", "max_chars": "integer"}
```

| 參數 | 規則 |
| --- | --- |
| `url` | 必填；scheme 必須是 `http`／`https`；不得含 userinfo；不得為空 |
| `max_chars` | 預設 4000；超出 `1..6000` 即夾到端點，不報錯 |

`GET`，跟隨重寫最多 `--max-redirects`（預設 5，即最多 6 個請求）。回應以串流讀取**解壓後**的位元組（`aiter_bytes`），上限 `--max-bytes`。

回傳：

```json
{"url": "最終 url", "content_type": "string", "text": "string", "truncated": false, "bytes": 0}
```

- `bytes` = 收到的解壓後位元組數（截斷前）。
- `truncated` 為真代表：位元組被 `--max-bytes` 截斷、或文字被 `max_chars` 截斷。
- `text` 首行固定為 `[web page <scheme>://<host><path>]`，末行固定為 `[end of page]`；中間是內容。這是給模型的**信號**，不是安全邊界（內容可以偽造同樣的字串），用途是讓模型知道這段文字來自網路、不是使用者的話。

依 `Content-Type` 分流（大小寫不敏感、忽略 `; charset=…` 參數）：

| Content-Type | 處理 |
| --- | --- |
| `text/html`、`application/xhtml+xml` | 剥為純文字（見下） |
| `text/*`、`application/json`、`application/xml`、`*+json`、`*+xml` | 原樣解碼，不整形 |
| 缺 `Content-Type` 或以上皆非 | 拒絕，回報型別（缺時回 `(none)`） |

**HTML 剥法**：以標準庫 `html.parser` 走訪，丟棄 `script`、`style`、`noscript`、`template` 的內容與註解；區塊級標籤換行；連續空白收斂為一個；實體由 `convert_charrefs` 解碼。不做 readability、不做正文偵測。**這是可讀性處理，不是消毒**：輸出仍是原始頁面的文字，模型必須當成不可信輸入。

**解碼**：用回應標頭宣告的 charset；缺漏時嘗試 UTF-8，再失敗則以 `errors="replace"` 解碼。

## 上限與 gateway 的關係

`gateway` 另有 `tools.result_max_bytes`（預設 32768）的位元組裁切，它會在 JSON 中間切斷並附上一行註記，產生無效 JSON。因此本模組**必須先自我截斷**：

1. 內部預算 `PAYLOAD_BUDGET_BYTES = 24576`（`result_max_bytes` 的 3/4）。
2. 序列化回傳 dict 後若超過預算，`fetch` 縮短 `text`、`search` 從尾端丟棄 `items`，直到符合，並令 `truncated=true`。
3. 由此保證：正常情況下 gateway 的裁切不會觸發。若使用者把 `result_max_bytes` 調到 24576 以下，gateway 的裁切仍是後備，此時 JSON 可能被破壞——這是設定錯誤，MOD-0010 不變量 8 對它記 warning。

`max_chars` 的上限 6000 字元是為此訂的：6000 個中文字約 18 KB，加欄位外框仍在 24 KB 內。`PAYLOAD_BUDGET_BYTES` 是模組常數而不是啟動參數：它是由 `tools.result_max_bytes` 推導出來的，開放調整只會製造兩份不一致的上限。

## 錯誤

**優先序**（先命中者為準）：啟動參數 → scheme／userinfo → 重寫上限 → HTTP 狀態 → Content-Type → 逾時／傳輸。

| 碼 | 情況 | 回應文字 |
| --- | --- | --- |
| `ERR-WS-001` | 目標回 4xx／5xx | `ERR-WS-001: HTTP <status> from <scheme>://<host><path>`（不含 query，避免憑證入 log） |
| `ERR-WS-002` | 搜尋後端回非 JSON，或回應超過 `--max-bytes` | `ERR-WS-002: search backend returned non-JSON response` ／ `ERR-WS-002: search response exceeded the byte limit` |
| `ERR-WS-003` | 逾時、連線失敗、DNS 失敗、其他未預期例外 | `ERR-WS-003: <error class>: <message>` |
| `ERR-WS-004` | scheme 非 http/https、URL 含 userinfo、`fetch` 遇到不支援的型別 | `ERR-WS-004: unsupported scheme: <scheme>` ／ `ERR-WS-004: credentials in url are not allowed` ／ `ERR-WS-004: unsupported content-type: <type>` |
| `ERR-WS-005` | 重寫超過上限 | `ERR-WS-005: too many redirects` |

錯誤碼**寫在回應文字裡**，因為只有 `content` 會到模型手上：`ToolOutcome` 不帶 `error_code` 給模型，`CallResult.error_code` 只進稽核與 `tool.result` 事件。所有錯誤以 `isError=true` 回傳，不得拋出未捕捉例外。

實作方式：拋 `mcp.server.mcpserver.exceptions.ToolError`。SDK 會把文字前置成 `Error executing tool <name>: ERR-WS-…` 並標記 `isError=true`；拋一般 `Exception` 只會得到 `Error executing tool <name>`，訊息全失。

`httpx.TooManyRedirects` 必須在逾時分支之前捕捉，否則會誤報為 `ERR-WS-003`。`httpx.UnsupportedProtocol`（重寫到非 http scheme）歸 `ERR-WS-004`。

## 逾時

`--timeout-ms` 是**單次呼叫的總期限**，涵蓋連線、所有重寫與讀完本文，以 `asyncio.timeout()` 包住整個請求，不是逐階段的 httpx timeout。理由：逐階段逾時可被「每 9 秒送一個位元組」的伺服器無限延長。

總期限必須小於 `MCPManager` 的呼叫逾時（30 s，`manager.py:19`），預設 10000 ms 符合。若兩者顛倒，MCP client 會先放棄並回 `ERR-MCP-003`，子行程仍在下載。

## 與回合的關係

`search` 與 `fetch` 都會超過 `ack_threshold_ms`（`mind.toml` 現值 300 ms），因此呼叫它們就等於把回合掛起：先播一句確認語，回合進 `SUSPENDED`，使用者可以立刻繼續講話，任務跑完後另起 `report` 回合。（`agent.py:340` 傳 `None` 的報告回合**不帶工具**，只拿到 `job.result.summary`，即 `content[:400]`。）

所以查資料由模型交給 `subagent.spawn`（MOD-0013），並在 `tools` 指定 `web.search`／`web.fetch`：「先搜尋、再抓頁」在子代理自己的 agent loop 裡完成，回給父層的是一段摘要，不是 JSON 的前 400 字元。父層只做一次工具呼叫，掛起後就讓出回合。

`[tools] inline` 保持空。把 `web.*` 放進去看似能讓模型在同一回合拿到結果，代價是回合停在工具上最多 `inline_timeout_ms`：聲音前端在這段期間沒有回應，使用者的下一句只能排隊（OPEN-10）。

## 不變量

1. 只發 `GET`；不帶 cookie、`Authorization`，也不接受 URL 內嵌憑證。請求 header 只固定 `User-Agent: mind-websearch/<version>`，其餘用 httpx 預設。
2. 不寫入檔案系統，不建立暫存檔。
3. 程式碼內無預設端點、無個人位址；缺 `--searxng-url` 即拒絕啟動。
4. 每個對外呼叫都有單一總期限（`ERR-WS-003`），且小於 MCP 呼叫逾時。
5. 錯誤一律以 `isError=true` 回傳，文字含 `ERR-WS-*`（SDK 會前置 `Error executing tool <name>: `）。
6. `search` 至多 15 筆 × 300 字元 snippet；`fetch` 至多 6000 字元；兩者序列化後 ≤ 24 KB。
7. 不解析、不求值收到的內容。

## 刻意不做

| 項目 | 理由 |
| --- | --- |
| 私有位址／loopback 封鎖（SSRF 防護） | 使用者的服務多在本機與區網，封鎖會讓功能不可用。風險見 RISK-0006 |
| 私有位址之外的網域允許清單 | 同上 |
| `POST` 與請求本文 | 目前只需要讀。要打自家 API 的寫入端點是另一個功能，屆時需決定憑證存放方式 |
| 搜尋 provider 抽象 | 後端耦合只活在 `_search()` 一個函式內；換引擎就是重寫那一段，工具介面不動 |
| 結果快取 | 單人使用，重複查詢成本低於快取失效的複雜度 |
| `robots.txt` 檢查 | 個人使用的單次抓取，不做爬蟲禮貌層 |
| `ask` 模式的逐 URL 同意 | gateway 的決策快取以工具名為鍵；若日後把 `web.fetch` 設為 `ask`，一次核准會涵蓋該回合所有 URL。預設是 `allow`，此風險不存在；改預設值時須先處理 |

## CONCURRENCY

單一 asyncio 迴圈。每次呼叫建立一個 `httpx.AsyncClient` 並在離開時關閉：單人使用，連線重用的收益不值得一個生命週期管理。`fetch` 以 `asyncio.Semaphore(2)` 限制同時抓取，避免批次呼叫各持一份 `--max-bytes` 緩衝。HTML 解析以 `asyncio.to_thread` 執行。

MCP over stdio 沒有取消通道：`MCPManager` 放棄呼叫後，子行程仍會把該次 GET 跑完（最多一個總期限），因此同時最多 2 個殘留請求。這是可接受的，但它們會佔住連線。

## RESOURCES

常駐 <60 MB。單次呼叫記憶體尖峰 ≈ `--max-bytes` × 2（串流緩衝 + 解碼字串），乘上 2 個並行抓取。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| `search` 整形、欄位上限與筆數截斷 | 單元 | T-WS-01 |
| 後端非 2xx | 單元 | T-WS-02 |
| 後端非 JSON | 單元 | T-WS-03 |
| 缺 `--searxng-url` 拒絕啟動 | 單元 | T-WS-04 |
| HTML 剥乾淨（`script`／`style` 不出現） | 單元 | T-WS-05 |
| JSON 原樣回 | 單元 | T-WS-06 |
| 不支援型別被拒（含缺 `Content-Type`） | 單元 | T-WS-07 |
| 位元組與字元上限觸發截斷 | 單元 | T-WS-08 |
| 非 http/https scheme 被拒 | 單元 | T-WS-09 |
| 總期限生效，不懸置 | 單元 | T-WS-10 |
| 只發 GET、不帶 cookie 或 `Authorization` | 單元 | T-WS-11 |
| 重寫上限 | 單元 | T-WS-12 |
| 慢的 web 工具掛起回合，使用者仍可說話 | 整合 | T-WS-13 |
| 設定齊備時工具對模型可見 | 整合 | T-WS-14 |
| 每次呼叫恰好一行稽核 | 整合 | T-WS-15 |
| URL 含 userinfo 被拒 | 單元 | T-WS-16 |
| 自身載荷上限（≤24 KB） | 單元 | T-WS-17 |
