# ADR-0022：上下文以壓縮為主，丟棄只當安全網

狀態：accepted（已實作 2026-11-28；T-CTX-20 待實機）· 新增 MOD-0015 `core/compression.py`；修改 MOD-0003 的回合流程、MOD-0009 的讀寫介面、MOD-0008 的串流參數

## 問題

`context_budget_tokens` 從 v1 起就存在（`src/mind/core/config.py:138`），但沒有任何消費者：`agent` 把每一塊都塞進 prompt，超過模型視窗的部分由伺服器自己處理。實際量的規模：

| 來源 | 上限 | 一回合可達 |
| --- | --- | --- |
| 工具結果 | 每筆 `tools.result_max_bytes` 32 KB（`gateway.py:286`）；`memory`／`websearch` 的載荷預算 24 KB（`store.py:105-107`） | 8 輪（`tools.max_tool_rounds`）≈ 200 KB |
| 近期對話 | `RECENT_TURNS` 40 回合（`agent.py:78`） | 無字數上限 |
| 檢索片段 | `memory.retrieval_max_bytes` 16 KB | 16 KB |
| 永久記憶 | 全部檔案（`store.py:280-287`） | 無上限 |
| 報告區塊 | `reports.max_chars` 4096 字 | 約 12 KB |
| 預算 | `context_budget_tokens` 24000 | 約 4.5 萬 token 以上 |

三個實測事實（2026-11-28，本機 Ollama，`deepseek-v4.1-flash:cloud`）：

1. **串流預設不回 usage。** 沒有 `stream_options.include_usage` 時最後一個 chunk 沒有 `usage`，`prompt_tokens` 永遠是 0；`agent.py:558` 也把它丟掉。加上之後拿到 32／12,038 等值。
2. **中文與英文的 token 密度不同。** 54,029 個 ASCII 字元 → 12,038 tokens（4.49 字元/token）；2,166 個中文字 → 1,176 tokens（1.84 字元/token）。單一除數會低估中文 2.4 倍，守門本身變成溢出源。
3. **伺服器視窗不是我們決定的。** payload 只有 `model`／`messages`／`stream`／`temperature`（`ollama.py:38-46`），沒有 `num_ctx`。本機 `qwen3.8:27b` 的 Modelfile 也沒有設，實際窗口由伺服器預設決定。而 `prompt_tokens` 是**截斷後**的計數，所以它不能用來偵測截斷。

使用者要求（2026-11-28）：對話滿的時候不要丟掉舊內容，要**壓縮**；門檻 80%；壓縮在背景做，不要影響正在進行的對話；壓縮完成後把前面那段換成摘要；**保留最近幾輪原句**，否則對話會前後不連貫。

## 決策

**壓縮是政策，丟棄是安全網。** 兩者共用同一份估算，但只有安全網會讓內容離開 prompt。

### 1. 估算與預算（單一定義）

```
limit     = context_budget_tokens − completion_reserve_tokens      # 24,000 − 1,024
estimate' = estimate_messages(messages, tools) × ratio             # ratio 來自 provider 校正
trigger   = 0.80 × limit      # 排壓縮
target    = 0.65 × limit      # 壓縮後的預測值
hard      = limit             # 安全網的起點
```

`limit` 是上限，`ratio` 只能讓估算更保守，**不得把上限放大**：`ratio > 1`（低估）時等效於可用空間變小。校正值被截斷時（`ERR-LLM-005`）不採用。這三個數字由 `compress_at`／`resume_below` 兩個設定鍵決定，算法只在 MOD-0015 寫一次，其他文件引用它。

估算：CJK 1.84 字元/token、其他 4.49 字元/token、每則訊息 +4、工具 schema 計入。不引入 tokenizer（與實際模型的分詞不一致，且多一份模型檔）；兩組常數用實測釘住，校正後誤差 <10%，測試要能重跑量測。

### 2. 什麼被壓縮：由程式算，不靠模型

新增 `choose_span(turns, summary, budget) -> Span | None`，輸入是**帶 `seq` 的 `TurnView`** 與目前的預測值，輸出：

- `raw`: `(start_seq, end_seq)` — 要交給模型摘要的原文範圍；`start_seq = 上一份摘要的 covers[1] + 1`（沒有摘要則 1）。**不會每次從 1 重讀。**
- `merge`: 上一份摘要的文字（≤ `summary_max_tokens`），與 `raw` 一起送。
- `result_covers`: `(上一份的 covers[0] 或 start_seq, end_seq)` — 新摘要覆蓋的連續前綴。

規則：

| 條件 | 行為 |
| --- | --- |
| 前綴的預測值 = `estimate' − tokens(raw) + tokens(摘要上限) + marker` ≤ `target` | 取**最短**這樣的前綴 |
| 最短前綴超過 `max_compress_tokens`（12,000） | 只壓到上限為止；下一回合仍 ≥ trigger 時再壓一次（漸進） |
| 保留區（`min_recent_turns`，8 組）之外不足 `min_compress_turns`（4） | 不壓，回 `None` |
| 固定開銷（system、記憶、檢索、報告、工具 schema）本身已超過 `target` | 取保留區之外的最大前綴（仍受 `max_compress_tokens` 約束），不追求 `target` |
| 模型回覆不是 `save_summary` 呼叫、或缺 `summary` | 這次失敗（`ERR-CTX-001`），次數 +1 |

**保留區是回合群組，不是 token。** `user`＋`assistant`＋`playback` 是一組；`report` 回合只有 `assistant`（`agent.py:676-699` 不寫 user 記錄），自成一群。邊界只能落在群組之間，且 `end_seq` 必須在最新 `min_recent_turns` 組之前。**邊界在寫入前重算一次**：排程到寫入之間可能又多了幾回合，用排程當下的 `end_seq` 會把新對話壓進去。

回合自己的 `user` 記錄在 `_build_messages` 之前就寫入（`agent.py:526`），而同一段文字又作為最後一則訊息附上。歷史必須排除本回合的 `user_seq`，否則群組是半開的、而且同一句話出現兩次。

### 3. 歷史不再有第二個隱形上限

`load_recent_turns(session_id, since_seq)` 回傳 `since_seq` 之後、**所有** user／assistant 記錄（帶 `seq`），不再有 40 回合的切片。`since_seq = 最新摘要的 covers[1] + 1`；沒有摘要則從 1 開始。原本的 `RECENT_TURNS=40` 會靜默丟掉第 41 回合以前的對話，而且不是壓縮、沒有任何標記——它必須消失，否則「不要丟掉舊內容」是假的。

`TurnView` 增加 `seq`；這是最小改動，`load_recent_turns` 已經在讀同一批記錄。

### 4. 背景執行、先占、可重試

- 新增 MOD-0015 的 `Compressor`：每個 session 一個 `asyncio.Task`，由 `daemon` 啟停。**不經 `jobs`**：`jobs.on_finished` 會把它變成使用者看得到的報告回合（`agent.py:818-829`），也會被算進「查詢進行中」與 orphan 掃描。
- `schedule(session_id, fixed_tokens=…, exclude_seq=…)`：不 await；已在跑就忽略。`fixed_tokens` 由 `agent` 提供（system／記憶／檢索／報告／工具 schema；不含摘要與保留區歷史）。`exclude_seq` 是本回合的 `user` 記錄。`preempt(session_id)`：只取消**該 session** 的請求（daemon 可以有多個連線）；同一 session 連續被先占兩次後放行一次，避免永遠壓不完。
- 先占不計入失敗次數。失敗次數以 `start_seq` 為鍵（它會一直穩定到下次成功寫入），不是每次重算的 `end_seq`；達 `max_attempts_per_span` 就停止，直到 `start_seq` 改變。
- 每次執行前重算 span（見第 2 點），所以排程到執行之間的回合變化是安全的。

### 5. 摘要的產生與接受

- 送給模型的是 `span_as_heard(records)`：`user` 標 `User:`，`assistant` 標 `Assistant:`；被插話的回合只取聽到的前綴（`heard_text()`，與 `agent._assistant_content()` 同一份規則），附切斷標記。摘要不得宣稱它講過被切掉的話。
- 輸出用 tool call（`temperature=0.7`、沒有 `response_format`，自由 JSON 一定會出現圍欄）：`save_summary(summary, memory_candidate?)`。`covers` **不由模型提供**，程式自己算。
- `summary_max_tokens`（600）作為 `max_tokens` 傳入；`compress_first_token_ms`（20,000）與 `summary_timeout_ms`（30,000）同時生效，且必須 `compress_first_token_ms < summary_timeout_ms`。目前 `first_token_budget_ms`（1 s）套用在每一次串流（`ollama.py:76`），19k token 的 prefill 必失敗——這是前置修正，不是調參。
- 保真檢查：從原文抽出數字、latin 詞 ≥4 字元、`sess:`／`mem:`／`note:`／`report:` id，摘要必須保留 ≥80%（`fidelity_min`），否則作廢、不寫，並計入失敗次數（上限 `max_attempts_per_span`）。

### 6. 儲存與換入

- 追加 `role="summary"` 記錄：`covers`、`text`、`model`、`fidelity`、`schema_version`。原文永不刪改，仍在 FTS 索引裡；摘要不進索引。
- 只在**回合邊界**換入：被 `covers` 涵蓋的 seq 不進歷史；摘要以 `system` 插在歷史之前，內容是「你自己先前的摘要，未經查證」＋文字＋`[earlier turns omitted]`。工具續答之間不換。
- 換入前後，保留區的訊息必須逐位元組相同。

### 7. 記憶：只新增，且由程式執行

- 模型只能在同一次 tool call 裡附一個 `memory_candidate`（`kind`、`body`、`reason`）。`write_memory` 由程式呼叫，不經過 gateway，也不給模型一個「任意寫記憶」的通道。
- Gate：`body` 與既有記憶正規化重疊 ≥80% → 拒絕；每次壓縮最多 1 筆（`memory_ops_max`）；`source_session` 由程式帶入；`reason` 由程式前置 `compression <summary seq>: `；每次套用寫一筆記憶稽核（`audit/memory-YYYY-MM.jsonl`）。
- 寫入經 `asyncio.to_thread`（`write_memory` 是同步的，會 glob 整個目錄），鎖是 `threading.Lock`，與 MCP 工具路徑共用。
- `update`／`merge`／`forget` 不在本決策內：改寫會覆蓋 `source_session` 與 `reason`（`store.py:250-264`），而 OPEN-3 的「沒有人工審核」仍然成立。要有改寫，先做 `mind memory review`，另立 ADR。

### 8. 安全網

估算 ≥ `hard`（= `limit`）時，`fit()` 依序：① 舊工具結果的 `content`（shrink，保留最新一輪；只縮內容不刪訊息，否則 `role=tool` 會失去 `assistant(tool_calls)`）② 檢索片段（drop）③ 保留區之外的舊歷史（drop；保留區本身永不丟）。精簡完仍超 → 送出並記 `ERR-AGT-005`。

只縮 `content` 的規則要可判定：保留前 50% 與後 25%，中間替換成 `[... N chars omitted]`，切在字元邊界。`fit()` 需要的 `min_recent_turns` 由呼叫端先排除，`fit()` 自己不加碼。

### 9. Provider 前置修正

- payload 加 `stream_options.include_usage`（OpenAI 相容欄位，Ollama 接受），否則校正永遠沒有資料。
- `stream()` 增加 per-call 的 `first_token_ms` 與 `max_tokens`；校正倍率 `measured/estimated` 的 EWMA（α=0.3）clamp `[0.7, 1.5]`，只影響「估算變保守」，不得放大 `limit`。
- `prompt_tokens` < 估算 ×0.7 → `ERR-LLM-005`，不更新校正。被截斷的計數不能當證據。

## 否決的替代方案

| 方案 | 否決原因 |
| --- | --- |
| 只丟棄、不壓縮（原設計） | 使用者明確反對；丟掉的是對話，模型之後會前後不連貫 |
| 用 `tiktoken`／`tokenizers` 精算 | 多依賴、多模型檔，且分詞與實際模型不一致；實測常數＋校正已足夠 |
| 在裁切路徑上同步做摘要 | 熱路徑一回合最多 9 次 `stream()`，一次模型呼叫 0.5–3 s，首字 1 s 直接爆 |
| 把壓縮做成 `JobManager` 任務 | 會變成使用者聽到的報告回合、被算進「查詢進行中」、進 orphan 掃描 |
| 一次壓到 50%／一次把 100 輪全壓掉 | 保留的原句太少，正是「忘記我上兩三輪講的事」 |
| 固定回合數當門檻 | 回合大小差 100 倍（報告回合 15 KB、閒聊 100 字），與預算無關 |
| 讓模型提供 `covers` | 範圍是程式的責任；模型給的範圍無法驗證，還會壓進保留區 |
| 讓壓縮直接呼叫 `write_memory` 工具 | 要給模型任意寫記憶的通道，且 gateway 的稽核格式是工具呼叫形狀；改成候選欄位＋程式套用 |
| 摘要進 FTS 索引 | 與原文重複命中，排序變成兩份；原文仍可查 |
| 保留 `RECENT_TURNS=40` 當第二道上限 | 它就是「靜默丟掉第 41 回合」的來源；壓縮之外不得有第二個裁切點 |

## 後果

- 新增 `src/mind/core/compression.py`、`tests/test_compression.py`；`agent` 的 `_build_messages` 改成回傳帶策略的單位、`_run_tools` 回傳增量而非原地改 `list`。
- `TurnView` 增加 `seq`；`load_recent_turns()` 增加 `since_seq` 並移除 40 回合切片。這是既有介面的變更，`agent` 與測試要同步。
- 新增設定 `[context]`（13 鍵）與 `llm.completion_reserve_tokens`；`mind.toml.example`、`schemas.md`、`config.py` 的封閉鍵集合必須同步，否則 `ERR-CFG-003` 拒絕啟動。
- 新增 `summary` 記錄型別；`_indexable` 對非 user／assistant 回 `None`，索引與既有讀者不受影響。
- 記憶寫入鎖改為 `threading.Lock`，同時覆蓋模型工具路徑與壓縮路徑。
- 風險一：模型伺服器序列化。先占是 best-effort，取消不保證伺服器立刻放棄 prefill；驗收靠量測（壓縮在飛時首字 p95 不變差 5%）。
- 風險二：摘要是改寫。保真檢查只抓數字與名稱；原文永久保留、摘要明標未查證、不進索引，這是緩解而不是保證。不改寫永久記憶也是同一個理由。
- 風險三：遞迴摘要。每次只把「上一份摘要 + 新的一段」合成一份，`covers[0]` 不動；最舊的內容每代都會被重寫一次，長期仍會失真。原文可查是唯一的補救。
- 需求與測試：REQ-CTX-001～013、T-CTX-01～23；`REQ-SYS-007` 的 token 統計從「有事件但被丟掉」變成可實作。
