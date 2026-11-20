# ADR-0011：報告帶引註，舊記錄用拉的

狀態：accepted · 2026-11-20

## 背景

2026-11-20 的一次真實對話（`.mind/subagents/01M7VDJ8T72J3FFTXPD3VE5DS9.jsonl`）：

1. 使用者問隔天天氣，模型 `subagent.spawn`，子代理的答案 1372 bytes，分「結論／依據／未能確認」，且在最後一段明講降雨機率與日夜分段是推估。
2. 講出來的卻是「乾冷多雲，氣溫約 14 到 20 度，降雨機率低」——只有結論，保留被丟掉。
3. 使用者追問來源，模型再 spawn 一次；第二次抓不到中央氣象署，於是回答「我剛才那些數字其實沒有依據」。這句話本身也是錯的：第一次確實有中央社報導與新聞摘要。

原因是三個缺陷疊在一起：

| 缺陷 | 位置 |
| --- | --- |
| 掛起路徑在附回工具結果前就 `return`，父模型從未收到 spawn 的結果 | `src/mind/core/agent.py:352-353` |
| `JobResult.summary` 取 `content[:400]`（字元），「未能確認」在第 404 字元才開始 | `src/mind/core/jobs.py:136` |
| 報告 prompt 要求「leading with the outcome」，語音再加「drop anything the user does not need to hear」 | `src/mind/core/agent.py:193-204` |

使用者要的是兩件事，不是一件：**報告要說明資訊來自哪裡**；**主 agent 要能回頭查過去的對話與子代理記錄，但不得自動注入**。

## 決策

### 1. 子代理的報告帶可解析的來源 footer

最後一輪文字之後接兩行固定格式，由 runner 解析後剝除：

```
SOURCES: 中央氣象署 https://www.cwa.gov.tw/...; 中央社 https://www.cna.com.tw/...
UNRESOLVED: 降雨機率百分比；日夜分段數字為推估
```

規則（完整版見 MOD-0013）：

- 只解析**答案尾端**、最多四行的區塊；兩行各最多一次，順序不拘。
- 前綴大小寫不敏感，接受 `SOURCES:`／`來源:` 與 `UNRESOLVED:`／`未確認:`。
- `none`、`n/a`、`無`、`沒有` 視為空。
- 超過 5 條來源／3 條未解即截斷並標記；一條都解析不出來時 `sources=[]`。
- 解析 → 剝除 → 才套用長度上限。

理由：footer 是兩行，對小型模型最不容易壞；JSON 輸出在 `timeout_ms = 25000` 的預算下失敗率更高，而失敗就等於沒有來源。

### 2. 傳遞走結構化欄位，不切字串

- `CallResult.structured` 已經存在（`src/mind/core/mcp/manager.py:42`），spawn 回傳 dict 時 SDK 會給 `structured_content`；`tool-gateway.md` 的 `ToolOutcome` 也早已宣告 `structured`，只是實作丟掉了它（`src/mind/core/tools/gateway.py:260-273`）。本決策把它接起來：`ToolOutcome.structured` → `JobResult.payload[i].structured`。
- `reports.max_chars` 只約束 `summary` 這個**欄位**（給人看的一句話、寫進 journal），不約束整個工具結果。字串載荷被切就不可解析，切在「允許的摘要長度」上等於讓最完整的答案失效——這正是本次要修的錯。
- `agent` 用同一個 renderer 產生四行（結論／來源／未確認／已讀取）。掛起路徑的 `_report_payload` 與快速路徑的 `role=tool` 訊息都走它，模型永遠看不到原始 JSON。
- 沒有 `structured` 的工具（`web.*`、`shell.*`）用 `job.result.summary`（已被 `reports.max_chars` 約束），標籤 `結果:`；不得對任意工具結果套用 spawn 的 renderer。用 `content`（可到 32 KB）會讓三個合併任務撐出 96 KB 的報告 prompt。
- renderer 把每個插入值壓成單行、去掉行首的欄位前綴，並在標頭帶短 `job_id`；`已讀取` 只給工具名與次數，不給 URL 或查詢字串。網頁內容是不可信輸入，不能讓它偽造欄位、偽造任務段落，或把工具參數帶進 prompt。

### 3. 每次執行寫一筆報告記錄，可拉不可推

`.mind/reports/<report_id>.json`（`report_id` = 子代理 job id），進索引 `kind=report`。

- 父 `session_id` 與 `frontend` 取自 gateway 的呼叫脈絡（`call_context()`），不讀 `memory.active_session`：子代理常在回合結束後才跑，那個全域值已清空或已被別的 session 覆蓋。
- 索引只放 `brief`、摘要、來源名稱、未解項目。**不放抓回來的頁面正文**，也不放 `fetched` 的 URL；正文留在 `.mind/subagents/`。
- `report` 不進自動檢索。使用者原話：「不能自動，不然每次說話都會出現舊紀錄」。
- 主 agent 用 `memory.search` / `memory.show` 取用，由它自己決定何時查。

### 4. 自動檢索每筆帶證據等級

`_retrieve` 注入的每行改成 `[label · ts · doc_id] snippet`：

| `label` | 顯示 | 意義 |
| --- | --- | --- |
| `user` | 使用者說過的話 | 使用者自己講的 |
| `assistant` | 自己說過的話，未查證 | 模型的舊發言，不是資料 |
| `memory` | 記憶 | 有 `reason` 與 `source_session` |
| `note` | 筆記 | 工作材料 |
| `report` | 查證過的記錄 | 只有 `memory.search`／`memory.show` 會給 |

assistant 記錄若帶 `report_ids`，該行附 `→ report:<id>`，讓追問來源時一次 `memory.show` 就到達原始記錄。

政策由 `memory.search_for_turn()` 執行，`agent` 不傳 `kinds`：`agent` 拿不到「該不該含 report」的判斷權，才不會因為少傳一個參數而讓舊報告每回合浮出。

### 5. 來源子句由程式保證，不靠模型自願

報告回合的措辭規則（MOD-0003）要求講出來源，但 prompt 規則在 25 s 預算下已經輸過一次（本次故障）。因此加一道機械底線：

- 報告 payload 的 `sources` 非空，而最終 `display_text` 沒有提到任何一個來源名稱時，`agent` 在定稿前附加一個來源子句（中文「依子代理所述，來源：中央氣象署。」／英文「According to the subagent, source: CWA.」）。子句進入 `display_text`；只在聲音回合進入 `spoken_text`。
- 措辭標明是子代理**宣稱**的來源。這一點在安全審查後改過：原本的「來源：X」讀起來像程式替該來源背書，而 `sources` 是模型寫的、沒有和 `fetched` 比對。名稱少於 2 字元時跳過，只在 `reason=complete` 時附加。
- 不加 URL（REQ-TOOL-008），已提及任何名稱時不加。

這是下限，不是風格選擇：使用者要求「資訊的可靠度」與「查得到」。

## 否決的替代方案

| 方案 | 否決原因 |
| --- | --- |
| 只靠 prompt 要模型在回答裡說出來源 | 本次故障就是 prompt 規則被後面的「drop anything…」蓋掉；沒有機械保證 |
| 把整個工具結果當字串傳遞並在報告回合解析 | 字串一旦被長度上限切斷就不可解析；而切點正好落在最完整的答案上（challenger 指出） |
| 子代理回 JSON 而非散文 | 小模型在時間預算內失敗率高，失敗等於沒有報告；footer 承載同一資訊 |
| 舊報告自動注入每回合 | 使用者明確否決 |
| 排除 assistant 舊發言，只留使用者與報告 | 會丟掉「我們剛才說到哪」；改用 label 分級，判斷權留給模型 |
| 從稽核重建來源清單 | 稽核有完整 args（`gateway.py:306-320`），但那是 `gateway` 的資料；改由 runner 在子逐字稿記下 query／URL |
| span 級引註或 claim 蘊含檢查 | 只有 pointer 級能機械驗證；蘊含要第二次模型呼叫，25 s 預算內不成比例（見 `research/agent-memory-provenance.md`） |

## 實作必須一起改的地方

設計文件不能自動改程式；以下每一項都是本決策的前置，漏一項功能就不成立：

| 項目 | 內容 |
| --- | --- |
| `config.py` | `TOP_KEYS` 加 `reports`、`SECTION_KEYS` 加 `max_chars`、`ReportConfig` 資料類別；未知鍵會 `ERR-CFG-003` 拒絕啟動 |
| `mind.toml` 與 `mind.toml.example` | 新增 `[reports] max_chars = 4096`；`[permissions.rules]` 加 `memory.search`／`memory.show`（`default = "deny"`，沒加就看不到工具） |
| `gateway` | `ToolOutcome` 保留 `structured`；新增 `call_context()`（ContextVar：`turn_id`、`session_id`、`frontend`、`job_id`），供 in-process 工具取得父層資訊 |
| `jobs` | `JobResult.payload` 每筆帶 `structured`；`summary` 上限改 `reports.max_chars`（字元），journal 大小註記同步 |
| `memory` | `ensure_layout()` 建 `.mind/reports/`；`user_version` 不符時**重建**而不是只清空；`show`／`search_for_turn` |
| `agent` | 共用 renderer、`report_ids` 寫入、語音報告規則覆寫、來源子句底線 |
| `subagents` | footer 解析、報告記錄、逐字稿記 args、`call_context()` 取 session／frontend |

## 後果

- 模型仍可能捏造來源名稱。footer 讓捏造**可見**：`sources` 可與同一次執行的 `fetched`（runner 記錄的實際 URL）比對。比對是下一步，不在本次實作（OPEN-5）。
- OPEN-5 由「沒有比對機制」降為「有記錄、無自動比對」。
- 索引 schema 由 `user_version` 1 升到 2（新增 `label`、`refs`），索引可重建，不視為資料遺失（REQ-MEM-008）。
- 報告回合依賴 `agent-loop` 步驟 3 的 context 裁切；`context_budget_tokens` 目前沒有任何消費者（`src/mind/core/config.py:120`）。在此之前，單一工具結果受 `result_max_bytes` 約束、`show` 受 `PAYLOAD_BUDGET_BYTES` 約束，但一回合多次呼叫仍可能超量（記入設計債）。
