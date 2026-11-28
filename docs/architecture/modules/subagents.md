# MOD-0013 `core/subagents/`

**用途**：把一個自成一體的任務交給子代理，子代理有自己的 context、受限的工具集與預算，回一段帶來源的摘要，並留下一筆可查的報告記錄。
**不得做**：不繼承父對話；不直接寫 session；不對使用者說話；不自行決定權限；不由模型宣稱來源而不留痕。
**依賴方向**：`config`、`llm`、`jobs`（型別）、`gateway`、`memory`、`bus`、`compression`（估算與安全網）。被 `daemon` 組裝。
**擁有的狀態**：子逐字稿（`.mind/subagents/<job_id>.jsonl`）、報告記錄（`.mind/reports/<report_id>.json`）。生命週期 = 一次呼叫（檔案永久）。
**可見性**：公開模組（以 MCP server 的形式被組裝）。

## 為什麼是 MCP server

模型只能透過工具取得能力。`subagent.spawn` 是一個 in-process MCP server 的工具，因此與其他工具走同一條路徑：gateway 的策略、schema 驗證、逾時、稽核。

## 主要用途：查資料

需要查證當下事實（地址、營業時間、價格、天氣、新聞）時，模型呼叫 `spawn`，`tools` 指定 `web.search`／`web.fetch`。理由：

1. 子代理能在自己的 agent loop 裡跑完「先搜尋、再抓頁」的多輪流程，父層只看到一段摘要（MOD-0014）。
2. 這是一個普通工具呼叫，超過 `ack_threshold_ms` 就掛起回合：本回合尚未出聲時先播一句「我查一下。」（ADR-0018），使用者可以立刻繼續說話，子代理跑完後以 `report` 回合回報（MOD-0003）；使用者還在說話時，結果併入下一則回覆（ADR-0015）。

`subagent.timeout_ms` 預設 25000，必須小於 MCP 呼叫逾時（30 s）。子代理自己先停，回得出 `partial=true` 的部分摘要；若顛倒，client 會先回 `ERR-MCP-003`，摘要就沒了。

子代理**不做背景壓縮**：它只活一次呼叫，沒有「下一個回合」可以換入摘要。估算與安全網目前只套用在 `agent` 路徑；`compression` 之所以獨立成模組，是為了讓子代理之後能直接引用而不必 import `agent`（依賴方向禁止）。

## 與 jobs 的關係（重要）

父層的每一個工具呼叫本身就是一個 job（`ToolRunner`）。`spawn` 是一個工具呼叫，所以子代理執行時，外層已經有一個 job。因此 **`SubagentRunner` 不再另外註冊 job**，它直接在同一個工具呼叫內執行。

理由：`jobs` 的併發上限是 3。若 `spawn` 再建一個 job 並等待它，三個 `spawn` 同時發生就會互相等死。少一層 job，也少一層 journal 與取消的傳遞。

代價：子代理的取消來自外層 job 的 `cancel`，`jobs.cancel` 看到的仍是外層那一個 job。

## PROVIDES

### `spawn`（MCP 工具）

```json
{"brief": "string", "tools": ["string"]}
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 執行一個簡報，回傳帶來源的結構化摘要 |
| `brief` | 自成一體；子代理看不到對話，缺資訊就是缺 |
| `tools` | 子代理可用的工具名（`server.tool`），預設唯讀 fs 四個 |
| 回傳 | `{"summary": string, "brief": string, "sources": [{"name": string, "url": string}], "unresolved": [string], "partial": bool, "report_id": string, "fetched": [{"tool": string, "target": string, "ok": bool}]}` |
| 前條件 | `brief` 非空；`tools` 至少一個可用，否則回報並中止 |
| 後條件 | 子逐字稿與報告記錄已寫入；`summary` ≤ `reports.max_chars`（字元） |

回傳 dict 由 SDK 序列化成 `content` 文字，同時產生 `structured_content`。**傳遞走 `structured`**：`CallResult.structured`（`mcp/manager.py:42`）→ `ToolOutcome.structured` → `JobResult.payload[i].structured`。字串 `content` 只供人看與稽核，任何一方都不得用字串長度上限切它——切了就不可解析，而切點正好落在最完整的答案上。

`structured` 的消費者有兩個，都用同一個 renderer（MOD-0003）：掛起路徑的 `_report_payload`，與快速路徑附回的 `role=tool` 訊息。模型不看原始 JSON。

### 報告記錄（`report`）

每次 `run` 結束（含逾時、失敗、`(no answer)`）寫一筆，不經模型：

```json
{
  "schema_version": 1,
  "report_id": "01M7VDJ8T72J3FFTXPD3VE5DS9",
  "session_id": "01M7VDJ6D6HZN6EPPC7BD44A3A",
  "turn_id": "sub-01M7VDJ8T72J3FFTXPD3VE5DS9",
  "frontend": "voice",
  "created_at": "2026-11-20T10:46:37.848+08:00",
  "brief": "查詢台北市 2026-11-21 的天氣預報…",
  "summary": "乾冷多雲，降雨機率低，氣溫約 14–20°C…",
  "sources": [{"name": "中央氣象署", "url": "https://www.cwa.gov.tw/V8/C/W/County/County.html?CID=63"}],
  "unresolved": ["降雨機率百分比；日夜分段數字為推估"],
  "fetched": [{"tool": "web.fetch", "target": "https://www.cwa.gov.tw/…", "ok": true}],
  "partial": false,
  "duration_ms": 9937,
  "tokens": 0
}
```

| 欄位 | 規則 |
| --- | --- |
| `report_id` | 子代理的 job id（`subagents/server.py` 產生），逐字稿以同一 id 命名 |
| `session_id` | 父 session，取 `gateway.call_context().session_id`；不得讀 `memory.active_session`（回合結束後已清空） |
| `frontend` | 取 `gateway.call_context().frontend`；缺脈絡時記 `unknown`，不猜 `cli` |
| `brief` | 全文，≤ 2000 字元；超長截斷並在尾端加 `…` |
| `summary` | 已剝除 footer 的最後一輪文字，≤ `reports.max_chars`（字元） |
| `sources` | footer 解析結果；解析不出為 `[]`；超過 5 條截斷並令 `sources_truncated=true` |
| `fetched` | 由逐字稿的工具記錄推導：`web.search` 記 `query`、`web.fetch` 記最終 `url`，最多 10 筆，`target` ≤ 300 字元 |
| `unresolved` | footer 的 `UNRESOLVED:`；`none`、空行、缺行皆視為空陣列；超過 3 條截斷，每條 ≤ 160 字元 |
| `sources_truncated` | `sources` 或 `unresolved` 任一被截斷時為真 |

寫入順序：逐字稿 → 報告記錄 → 索引（`memory.write_report()`）。任一寫入失敗只記 warning，摘要仍回父層（`ERR-SUB-005`）。

`fetched` 與 `sources` 的差別是這次設計的核心：`sources` 是模型**宣稱**用的來源，`fetched` 是程式**知道**被讀取的目標。兩者不相等就代表模型可能引用了沒讀過的頁面。

### `SubagentRunner.run`

```python
async def run(self, job: Job, ctx: RunContext) -> JobResult
```

子代理的 agent loop：串流 → 工具 → 續答，最多 `subagent.max_steps` 輪、`subagent.timeout_ms`、`subagent.token_budget`。context 的順序是 `CHILD_PROMPT`、一行 `Now: <ISO 時間>`、`brief`。時間由 runner 自己注入，不依賴父層寫進簡報，否則模型得記得帶。

**摘要只取最後一輪。** 每一輪的文字只屬於該輪，最後一次「沒有工具呼叫」的輸出才是摘要；中途的「我先查一下」不進摘要。這條是必要的：模型在工具輪常會先講計畫，把各輪接起來當摘要，父層收到的就是一段自言自語（實際發生過：子代理跑滿 25 s，回傳「我將查中央氣象署…」）。

**最後一輪的文字尾巴是 footer，不是內容。** `CHILD_PROMPT` 要求結論之後另起最多四行：

```
SOURCES: 中央氣象署 https://www.cwa.gov.tw/…; 中央社 https://www.cna.com.tw/…
UNRESOLVED: 降雨機率百分比；日夜分段數字為推估
```

解析規則（只有這一套，不得在實作裡各自解讀）：

1. 只看最後一輪文字**尾端最多四行**；兩行各最多出現一次，順序不拘。
2. 前綴大小寫不敏感：`SOURCES:`／`來源:`／`來源：`、`UNRESOLVED:`／`未確認:`／`未確認：`。
3. 分隔符 `;` 或 `；`；每條可只寫名稱（`url` 為空字串）。
4. 名稱是分隔符前的文字，去頭尾空白，≤ 80 字元；URL 取第一個 `https?://\S+`，去掉尾隨的 `，。；、)`。
5. `none`、`n/a`、`無`、`沒有`（去空白、小寫後比較）視為空。
6. 超過 5 條來源或 3 條未解 → 保留前 5／前 3，令 `sources_truncated=true`。
7. 先解析、再剝除、**最後**才套用 `reports.max_chars`；順序顛倒會把 footer 切掉，每份報告都會變成「沒有來源」。
8. 答案中間（非尾端區塊）出現同樣前綴的行不解析、不剝除。
9. `SOURCES:` 有寫但解析後 0 條 → `ERR-SUB-004` warning，`sources=[]`；摘要原文保留。

`CHILD_PROMPT` 同時要求 footer 用英文前綴、固定兩行、不要換行折行。

**預算尾段留給答案。** 剩餘時間不足 `ANSWER_RESERVE_MS`（6 s）時，下一次模型呼叫不帶工具，模型只能作答。`CHILD_PROMPT` 另要求最多兩次搜尋與兩次抓頁、失敗的網站不重試，時間不夠就用已有的 snippet 作答。

## REQUIRES

| 模組 | 用途 |
| --- | --- |
| `llm.stream()` | 子代理的模型呼叫 |
| `gateway.tool_specs_for_model()`、`gateway.call()` | 受限工具集與呼叫 |
| `config.subagent.*` | 預算 |
| `config.reports.max_chars` | 摘要上限 |
| `gateway.call_context()` | 父 session、frontend、父 job id；不得讀全域的 `memory.active_session` |
| `memory.write_report()` | 報告記錄入索引（MOD-0009） |

## INVARIANTS

1. 子代理的 context 只含 system prompt、當下時間一行與 `brief`；不含父層任何一則訊息。
2. 子代理可用的工具是父層可用工具的子集；交集為空即中止並回報，不偷偷放寬。
3. 步數、時間、token 任一超限即結束，回傳 `partial=true`。
4. 父層只收到帶來源的 `summary`；完整逐字稿與報告記錄只寫在 `.mind/` 供人事後查。
5. `summary` 不超過 `reports.max_chars`（預設 4096，以字元計），超長截斷並在尾端標記。
6. 子代理不得呼叫 `subagent.spawn`（預設工具集不含它；即使指定，`tool_specs_for_model` 也不回傳巢狀 spawn，避免無限遞迴）。
7. `summary` 只取最後一輪（無工具呼叫）的文字；耗盡步數而未作答時為 `(no answer)`，不得拼接中途各輪的解說。
8. `sources` 只來自 footer，不來自程式推測；footer 缺漏即空陣列。
9. `fetched` 只由實際發生的工具呼叫產生，與 `sources` 分開存放，兩者不得互相填補。
10. 每次 `run` 恰寫一筆報告記錄；即使摘要為 `(no answer)`、執行逾時，或簡報的工具全部不可用（`ERR-SUB-001`）。
11. 報告記錄寫入失敗不影響回傳；摘要仍然有效，但 `payload.report_id` 必須清空，避免 session 指向不存在的記錄。
12. 解析順序固定為「footer → 剝除 → 長度上限」，任何實作不得先截斷再解析。
13. 父 session 與 `frontend` 只能取自呼叫脈絡；缺脈絡時 `session_id` 記 `unknown`、`frontend` 記 `unknown`，不得回退到全域狀態。
14. `payload.brief` 必須存在（≤2000 字元）；報告回合的標題與檢索查詢都只用它，不得用工具名。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-SUB-001` | 請求的工具全部不可用 | 回報並中止，不執行簡報 |
| `ERR-SUB-002` | 預算耗盡 | 回傳部分摘要，`partial=true` |
| `ERR-SUB-003` | 模型或工具拋錯 | 例外傳回 gateway，父層收到工具錯誤；父回合繼續 |
| `ERR-SUB-004` | `SOURCES:` 有寫但解析出 0 條 | 摘要照回，`sources=[]`，記 warning |
| `ERR-SUB-005` | 報告記錄或索引寫入失敗 | 記 warning，摘要照回；記錄標 `degraded` |

## CONCURRENCY

- 在事件迴圈執行；工具呼叫經 gateway，因此也受 gateway 的拒絕計數約束（以 `sub-<job_id>` 為 turn id 隔離）。
- 取消事件由外層 job 傳入。

## RESOURCES

- 逐字稿每子代理 <100 KB（工具輸出截到 2 KB，參數截 300 字元）。
- 報告記錄每筆 <16 KB（`brief` 2 KB ＋ `summary` 4 KB ＋ 來源與 `fetched` 上限）。
- 常駐記憶體與父層共用模型 client。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 只含 brief | 單元 | `test_child_answers_without_parent_history` |
| 工具子集 | 單元 | `test_unavailable_tool_set_is_reported` |
| 預算標記 partial | 單元 | `test_step_budget_marks_the_result_partial` |
| 逐字稿另存 | 單元 | `test_child_can_use_a_tool_and_transcript_is_kept` |
| 失敗不殺父層 | 單元 | `test_child_failure_is_reported_without_killing_the_parent` |
| 子層 `ask` 仍問到使用者 | 單元 | `test_permission_ask_from_a_child_still_reaches_the_user` |
| footer 解析並剝除 | 單元 | T-SUB-11 |
| footer 缺漏或壞掉 → `sources=[]` | 單元 | T-SUB-12 |
| 每次執行恰一筆報告記錄 | 單元 | T-SUB-13 |
| `fetched` 由實際呼叫產生、與 `sources` 分開 | 單元 | T-SUB-14 |
| 逐字稿工具記錄帶 query／url | 單元 | T-SUB-15 |
| 先解析再截斷（footer 不在長答案尾端遺失） | 單元 | T-SUB-16 |
| 父 session／frontend 取自呼叫脈絡 | 單元 | T-SUB-17 |
