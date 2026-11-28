# MOD-0009 `core/memory/`

**用途**：三層記憶的儲存、索引與檢索。
**不得做**：不決定該記什麼（由模型決定）；不裁剪 prompt、不估算 token（由 `agent` 依 MOD-0015 組裝與估算）；不做對話邏輯。
**依賴方向**：`config`。被 `agent`、`gateway`（稽核）、`jobs`（子逐字稿）依賴。
**擁有的狀態**：session 檔、永久記憶、筆記、FTS5 連線、寫入佇列。生命週期 = 永久（檔案）／行程（連線）。
**可見性**：公開模組。

## PROVIDES

### `append_turn`

```python
async def append_turn(session_id: str, record: TurnRecord) -> int
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 追加一筆 session 記錄並更新索引 |
| 參數 | `record`：`role` 為 `user`/`assistant`/`tool`/`narration` 的 dataclass |
| 回傳 | 寫入的 `seq` |
| 前條件 | `record` 已通過 schema 驗證 |
| 後條件 | 檔案多一行且完整（含換行）；索引已 upsert；`seq` 連續 |
| 副作用 | 檔案寫入、DB 寫入 |
| 上下文 | 協程；內部丟到 DB 執行緒 |
| 計時 | p95 < 20 ms |

### `load_recent_turns`

```python
def load_recent_turns(session_id: str, since_seq: int = 1) -> list[TurnView]
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 回傳 `since_seq` 之後的**結構化**對話，供 `agent` 自己組 prompt（含播放切點）與 MOD-0015 選壓縮範圍 |
| 回傳 | `TurnView(role, seq, turn_id, narration_text, display_text, spoken_text, interrupted, heard_chars)`；`seq` 是該記錄自己的 `seq`，壓縮的範圍計算靠它；`heard_chars` 為 `None` 表示沒有 `playback` 記錄 |
| 後條件 | 順序為檔案順序；`playback` 與 `summary` 不摺成訊息（`playback` 只摺進對應 assistant 的 `heard_chars`，`summary` 由 `load_summary()` 取）；同一 `turn_id` 取第一筆 |
| 不變量 | **沒有回合數上限**：`since_seq` 是唯一的視窗。舊版的 `max_turns=40` 會靜默丟掉第 41 回合以前的對話，且不留標記——它與 ADR-0022「不要丟掉舊內容」直接衝突，已移除 |
| 限制 | 只讀 session tail（256 KiB）；`since_seq` 落在視窗之外時，從檔頭補讀到視窗起點。呼叫端要的是「上次摘要之後」的全部內容，不能少 |
| 計時 | p95 ≤ 150 ms（一般情況）；大檔補讀走 `asyncio.to_thread` |

`load_recent()` 保留給既有呼叫端與測試，等於把 `load_recent_turns()` 壓成 `Message`；它不得再有自己的回合上限，否則又是一個隱形裁切點。

### `append_playback`

```python
async def append_playback(
    session_id: str, *, turn_id: str, heard_chars: int, reason: str
) -> bool
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 追加一筆 `role=playback` 記錄（ADR-0012） |
| 參數 | `heard_chars` ≥0；`reason` ∈ `barge_in` / `truncated` / `complete` |
| 回傳 | 寫入成功 `True`；該 `turn_id` 已有 `playback` 記錄則 `False`（第一筆勝出） |
| 前條件 | 該 session 檔存在。**不要求 assistant 記錄已存在**：插話可能發生在回合仍在思考、只有確認語被播出的時候，那時記錄還沒寫 |
| 後條件 | 檔案多一行完整 JSON；不更新索引（`playback` 不進檢索） |
| 副作用 | 檔案寫入 |
| 上下文 | 協程；可在該回合 `turn.end` 之後呼叫 |

`playback` 記錄不進 FTS 索引：它不是對話內容，只是一則量測值，讓模型檢索到「我講到第幾個字」沒有意義。

### `load_span`

```python
def load_span(session_id: str, from_seq: int, to_seq: int) -> list[dict]
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 取出 `from_seq`–`to_seq` 的原始記錄，供壓縮（MOD-0015）讀原文 |
| 後條件 | 依 `seq` 遞增回傳；**不套用 `_read_tail` 的 256 KiB 視窗**（壓縮要的正是比視窗更舊的內容），從檔頭掃到 `to_seq` 為止 |
| 限制 | 單次讀取上限 `context.max_span_bytes`（2 MiB）；超過回空清單並記 warning（`ERR-MEM-009`） |
| 上下文 | 同步函式；呼叫端以 `asyncio.to_thread` 執行 |
| 不變量 | 只讀，不改寫、不索引 |

### `append_summary`

```python
async def append_summary(session_id: str, *, covers: tuple[int, int], text: str,
                         model: str, fidelity: float) -> int
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 追加一筆 `role="summary"` 記錄（ADR-0022） |
| 前條件 | `covers[0] <= covers[1]`；`text` 非空；`0.0 <= fidelity <= 1.0` |
| 後條件 | 檔案多一行完整 JSON，含 `schema_version`、`seq`；**不更新索引**（`_indexable` 對非 user／assistant 回 `None`） |
| 副作用 | 檔案寫入（與 `append_turn` 共用同一把 session 寫入鎖） |

### `load_summary`

```python
def load_summary(session_id: str) -> SummaryRecord | None
```

回傳該 session **最後一筆** `role="summary"` 記錄；沒有則 `None`。一般只讀 session tail；摘要不在尾端視窗內時（極端大檔）退回從檔頭找最後一筆，不得回「沒有摘要」而讓同一個前綴再被壓一次。`load_recent_turns()` 必須明確跳過 `role="summary"`，不得把它當成 assistant 訊息。

### `find_similar`

```python
def find_similar(kind: str, body: str, *, threshold: float = 0.8) -> str | None
```

給記憶的寫入 gate 用：在既有永久記憶中找正規化後 token 重疊 ≥ `threshold` 的一則，回傳它的 `id`。與 `search()` 分開，因為這裡要的是「是不是同一件事」，不是「哪一則最相關」。

### `search`

```python
def search(query: str, *, top_k: int = 8, kinds: set[str] | None = None) -> list[Passage]
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 全文檢索；模型主動查詢與自動檢索共用同一個實作 |
| 回傳 | `Passage(doc_id, kind, label, ref, ts, title, snippet, score)` |
| 後條件 | 長度 ≤ `top_k`；總位元組 ≤ `retrieval_max_bytes`；每段帶 `doc_id` 與 `label` |
| 計時 | p95 ≤ 150 ms |

位元組上限由 `search()` 自己保證（截到上限為止，至少回一筆）。呼叫端不得再套一次：原本 `agent._retrieve()` 也做同一件事，等於同一個規則有兩份實作，改了一邊就漂移。

### `search_for_turn`

```python
def search_for_turn(query: str) -> list[Passage]
```

自動檢索的唯一入口，等於 `search(query, kinds=AUTO_RETRIEVAL_KINDS)`。**政策住在 `memory`，不在呼叫端**：`agent` 不傳 `kinds`，就不可能因為漏傳而讓 `report` 每回合浮出（REQ-MEM-014）。`AUTO_RETRIEVAL_KINDS = {"session", "memory", "note"}` 是模組常數，理由見 ADR-0011。

### `show`

```python
async def show(doc_id: str) -> Document | None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 依 `doc_id` 取完整文件，供模型追問「你是在哪裡看到的」 |
| 參數 | `sess:<session_id>:<seq>`、`report:<report_id>`、`mem:<id>`、`note:<slug>` |
| 回傳 | `Document(doc_id, kind, label, ref, session_id, ts, title, body, refs)`；`report` 類另含 `sources`、`unresolved`、`fetched`、`partial`、`brief`（由 `.mind/reports/<id>.json` 讀取）。找不到回 `None` |
| 後條件 | `session`／`memory`／`note` 的 `body` **直接取自索引的原文**（`doc.body`），不重讀 session 檔；不套用 `_read_tail` 的 256 KB 視窗，因此去年的記錄也查得到 |
| 錯誤 | `doc_id` 格式不合法 → `ERR-MEM-007` |

`report` 的 `body` 在索引裡是合成的（brief ＋ 摘要 ＋ 來源名稱 ＋ 未解項目），因為報告原文是 JSON；`show` 讀檔補上結構化欄位。讀檔走 `asyncio.to_thread`，不阻塞串流。

### `write_report`

```python
def write_report(record: ReportRecord) -> str
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 寫入一筆子代理報告記錄並更新索引（`kind=report`） |
| 前條件 | `report_id`、`session_id`、`brief` 非空；`summary` ≤ `reports.max_chars` |
| 後條件 | `.mind/reports/<report_id>.json` 原子寫入；索引出現 `doc_id=report:<report_id>` |
| 副作用 | 檔案、索引 |
| 錯誤 | 寫入失敗 → 記 warning，回空字串；呼叫端仍回摘要（`ERR-SUB-005`） |

### `load_report`

```python
def load_report(report_id: str) -> ReportRecord | None
```

供除錯與測試使用；模型走 `memory.show("report:<id>")`，不直接呼叫。

### `write_memory`

```python
def write_memory(
    *, kind: MemoryKind, body: str, reason: str,
    source_session: str | None, tags: list[str],
    supersedes: str | None = None,
) -> MemoryRecord
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 寫入一則永久記憶（一則一檔，原子寫入：暫存檔 + rename） |
| 前條件 | `reason` 非空；`source_session` 為現行 session（agent 自省時為 `None`）；`tags` ≤ 8 |
| 後條件 | 新 `id` 唯一；`supersedes` 存在時舊記錄標記 `superseded_by`，不刪除 |
| 並發 | `id` 配置與檔案寫入由同一把 `threading.Lock` 保護；模型的工具路徑與壓縮路徑共用。`write_memory` 是同步函式（會 glob、寫檔、upsert），呼叫端在事件圈上必須用 `asyncio.to_thread`，否則會在串流中途卡住 |
| 錯誤 | 缺 `reason` 或 `source_session` 且非自省 → 拒絕（`ERR-MEM-002`） |

### `write_note` / `delete_note`

```python
def write_note(slug: str, title: str, body: str) -> None
def delete_note(slug: str) -> None     # 軟刪除，移到 notes/.trash/
```

`slug` 只接受 `[a-z0-9-]{1,64}`。含 `/`、`\`、`..`、空字串或超長即拒絕（`ERR-MEM-007`），不得在 `notes/` 之外產生或搬移檔案——模型可以自己決定 `slug`，那是路徑穿越的入口。

### `rebuild_index`

```python
def rebuild_index() -> int
```

掃描檔案重建 `doc` 與 `doc_fts`，回傳文件數。來源包含 session 檔、永久記憶、筆記與 `.mind/reports/*.json`。

**觸發條件**（兩者之一）：`PRAGMA user_version` 與程式常數不符；或啟動時掃到的檔案數與 `doc` 列數不符。版本不符時**重建**，不是只清空表——`Index.ensure()` 現在會把表建成空的，若沒有人接著重建，升級後檢索會靜默回空。

`ensure_layout()` 需建立 `.mind/reports/`；否則報告記錄的第一次寫入會失敗（`ERR-SUB-005`），而重建也 glob 不到東西。

### `wipe`

```python
def wipe(scope: Literal["memory", "notes", "sessions", "all"]) -> None
```

供 CLI 使用；`sessions` 需明確的第二個指令（REQ-MEM-004）。

## 索引與中文分詞

`unicode61` 對中文的切分不可靠（實測會把整句當一個 token），`trigram` 又要求 ≥3 字，無法涵蓋「筆記」「專案」這類兩字詞。因此索引前先**自行斷詞**：

```python
def tokenize_for_index(text: str) -> str
```

規則：

1. CJK 連續片段 → 每個單字 + 每個相鄰二字組（bigram），以空白分隔。
   `我把專案放在筆記裡` → `我 把 專 案 放 在 筆 記 裡 我把 把專 專案 案放 …`
2. ASCII/數字連續片段 → 小寫原字（保留 `-`、`_`、`.`）。
3. 查詢字串套用同一函式，以 `OR` 串接各詞，靠 `bm25` 排序。**單字只在查詢沒有任何二字詞時才使用**：中文問句幾乎都含「我的」「是什麼」這類單字，若一併 AND 進去，任何句子都搜不到；若一併 OR 進去，又會讓所有文件都命中。實測「我的編輯器是什麼」只有靠二字詞（`編輯`、`輯器`）才能正確命中筆記。

這樣「專案」「筆記」「編輯器」都可召回，且不需要外部斷詞套件。索引與原文分表存放（`doc.body` 存原文，`doc_fts.body` 存斷詞結果）。

`doc` 另有 `label` 與 `refs` 兩欄（見 `architecture/data-model.md` §5）。`label` 是證據等級，決定注入時怎麼稱呼它；`refs` 是 JSON 陣列，目前只放 `report:<id>`，把「自己說過的話」連到「查證過的記錄」。索引 `user_version` 由 1 升到 2；版本不符即重建，不視為資料遺失。

代價：索引約為原文 2 倍；`tokenize_for_index` 的版本改變時，索引必須重建（`rebuild_index()` 已支援）。

## 模型寫入與查詢的入口

模型不能直接呼叫 `Memory`。它透過一個 in-process MCP server（`memory.*`）存取，路徑與其他工具相同：經 `gateway` 的策略、驗證與稽核。

| 工具 | 參數 | 行為 |
| --- | --- | --- |
| `memory.write_memory` | `kind`、`body`、`reason`、`tags` | 呼叫 `write_memory()`；`source_session` 取自 `Memory.active_session`（由 `agent` 在回合開始設定、結束清除） |
| `memory.write_note` | `slug`、`title`、`body` | 呼叫 `write_note()` |
| `memory.search` | `query`、`scope`、`limit` | 呼叫 `search()`；`scope` 為 `session`／`memory`／`note`／`report` 的子集，預設全部；`limit` 夾在 `1..20` |
| `memory.show` | `doc_id` | 呼叫 `show()`；序列化後自我截斷在 `PAYLOAD_BUDGET_BYTES` 以內 |

理由：`MEM-007` 要求每則永久記憶都有 `reason` 與來源；由模型自己捏造 session id 會讓追溯失效，因此來源由行程記錄，不經模型。

`memory.search` 的描述要寫明「回傳的是記錄與片段，`report` 類是查證過的資料，`assistant` 類是它自己說過的話」，否則模型會把舊發言當資料（REQ-MEM-014）。

檔名 slug 只保留 ASCII：CJK 檔名會讓假設「一位元組一字元」的工具出錯。

## 證據等級與自動檢索

索引的每份文件帶 `label`，決定它在檢索結果中的意義：

| `label` | 來源 | 注入時顯示 |
| --- | --- | --- |
| `user` | session 的 `role=user` | 使用者說過的話 |
| `assistant` | session 的 `role=assistant` | 自己說過的話，未查證 |
| `memory` | 永久記憶 | 記憶 |
| `note` | 筆記 | 筆記 |
| `report` | 子代理報告記錄 | 查證過的記錄（附來源） |

**自動檢索**（回合開始注入）只取 `AUTO_RETRIEVAL_KINDS = {"session", "memory", "note"}`，**永遠不含 `report`**。報告記錄只能由模型主動 `memory.search` 取得。理由：使用者明確要求舊記錄不得每回合自動浮出（ADR-0011）。

每段注入的格式固定為：

```
[label · ts · doc_id] snippet
```

`assistant` 類若 `refs` 非空，尾端加 `→ report:<report_id>`。模型追問來源時，一次 `memory.show` 就到達原始報告。

`PAYLOAD_BUDGET_BYTES` 是**啟動時由 `tools.result_max_bytes` 推導**的（3/4），不是寫死的 24576：使用者把上限調低時，`show` 必須跟著縮，否則 gateway 的裁切會從中切斷 JSON。`websearch` 的 `PAYLOAD_BUDGET_BYTES` 目前仍是模組常數，兩者推導方式不同，是既有的不一致（記在設計債）。

超額時的縮減順序固定：`body` → `fetched` → `sources` → `unresolved` → `brief`，每步都設 `truncated=true`；全部縮完仍超額就回錯誤物件，不回超額 payload。

## REQUIRES

`config`：`data_dir`、`permanent_budget_tokens`、`retrieval_top_k`、`retrieval_max_bytes`、`session_retention_days`、`reports.max_chars`、`context.max_span_bytes`。

## OWNS

`mind/sessions/*.jsonl`、`mind/memory/permanent/*.md`、`mind/notes/*.md`、`mind/reports/*.json`、`mind/index.db`。任何其他模組不得直接開這些檔案；子代理只經 `write_report()` 寫入。

## INVARIANTS

1. Session 檔 append-only；既有行永不改寫（遷移例外，需另存 `.bak`）。
2. 每行／每檔都帶 `schema_version`。
3. `doc.rowid` 與 `doc_fts.rowid` 一一對應；`doc` 是索引的唯一真相。
4. 檔案系統是真相，索引是衍生物；刪索引不得造成資料遺失。`.mind/reports/` 也必須能被 `rebuild_index()` 完整重建。
5. 記憶寫入為原子（暫存 + rename），半寫狀態不可見。
6. 每則永久記憶有唯一 `id`，格式 `MEM-<四位數>`，遞增不重用。**配置與寫入同一把 `threading.Lock`**：模型的 `write_memory` 與壓縮路徑不得併發配置。
7. `label` 由寫入端決定，不由查詢端猜測；同一份文件只有一個 label。索引重建時由 `kind` 與 session 記錄的 `role` 推導（`kind=report`→`report`、session 的 user→`user`、assistant→`assistant`）。
8. `report` 永不出現在自動檢索的結果中；自動檢索只能經 `search_for_turn()`，這是政策，不是排序偏好。
9. `show()` 回原文，不回斷詞結果；`search()` 回片段，不回全文。
10. `role="summary"` 記錄只被 `load_summary()` 讀取；不進索引、不被 `load_recent_turns()` 當成 assistant、不被 `show()` 取用（它不是對話，是衍生物）。
11. 摘要與原紀錄的關係是「覆蓋範圍」，不是「取代」：`covers` 指到的原始記錄永遠留在檔案裡，且仍可檢索。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-MEM-001` | session 記錄的未知主要 schema 版本 | 跳過該筆，記 warning，續讀 |
| `ERR-MEM-002` | 記憶缺 `reason` | 拒絕寫入，回結構化錯誤 |
| `ERR-MEM-003` | 檔案寫入失敗（磁碟滿、權限） | 向上拋；回合結束時捕捉並記 error，不宣稱成功 |
| `ERR-MEM-004` | 索引損毀（`SQLITE_CORRUPT`） | 重建索引，記 warning |
| `ERR-MEM-005` | 最後一行被截斷 | 載入時丟棄該行，記 warning |
| `ERR-MEM-006` | 永久記憶／筆記的未知 schema 版本 | **拒絕啟動**並指出檔案；這些是使用者資料，不得猜測或略過 |
| `ERR-MEM-007` | `show()` 的 `doc_id` 不合法（沒有 `sess:`／`report:`／`mem:`／`note:` 前綴，或 `sess:` 缺 `seq`）、`report:` 之後不是 26 位 ULID、或筆記 `slug` 不在 `[a-z0-9-]{1,64}` | 回錯誤文字給模型，不拋例外；不得產生或讀寫 `notes/`／`reports/` 之外的檔案 |
| `ERR-MEM-008` | 報告記錄的未知 schema 版本或 JSON 損毀 | 跳過該檔，記 warning，重建索引時排除；不得讓 daemon 拒絕啟動 |
| `ERR-MEM-009` | `load_span()` 的範圍大於 `context.max_span_bytes` 或檔案不可讀 | 回空清單，記 warning；壓縮改以下一個較新的起點重試 |

## CONCURRENCY

- 對外全是 `async`（除同步的 `load_recent`、`search_for_turn`、`search`，它們內部以 `run_in_executor` 丟到 DB 執行緒）。
- `show()` 對 `report` 類要讀 JSON 檔：以 `asyncio.to_thread` 執行，不阻塞事件迴圈與 `assistant.delta` 串流（REQ-CONV-001）。
- 專屬 DB 執行緒持有唯一 `sqlite3.Connection`（`check_same_thread=False` 但只由該執行緒使用）。
- 寫入經單一佇列序列化；讀取可並發（WAL 模式）。
- 永久記憶的 `id` 配置與檔案寫入共用一把 `threading.Lock`。壓縮在背景執行，模型的 `write_memory` 工具可能同時到達（MCP 工具可能在另一個執行緒），兩者不得併發；呼叫端在事件圈上必須 `asyncio.to_thread`。
- `load_span()` 從檔頭掃描，跑在 `asyncio.to_thread`；不得在事件圈上執行（2 MiB 檔案會卡住串流）。

## RESOURCES

- 每 session 檔：隨對話成長，單回合約 1–4 KB。
- 索引：約為原文 30–50%。
- DB 執行緒：固定 1 執行緒，佇列上限 1024。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| append-only 與位元組穩定 | 單元 | T-MEM-01 |
| 未知版本不崩潰 | 單元 | T-MEM-02 |
| 缺 `reason` 拒絕 | 單元 | T-MEM-03 |
| 索引重建後檢索結果一致 | 整合 | T-MEM-04 |
| 中文檢索可用 | 整合（固定語料） | T-MEM-05 |
| 檢索延遲 ≤150 ms | 整合（1 萬筆語料） | T-MEM-06 |
| 衝突時取較新並說明 | 整合 | T-MEM-07 |
| 原子寫入（模擬中斷） | 單元 | T-MEM-08 |
| `search` 每筆帶 `label` 與 `doc_id` | 單元 | T-MEM-15 |
| `show` 回原文；`report` 類帶來源 | 單元 | T-MEM-16 |
| 摘要記錄不進索引、不進近期對話 | 整合 | T-MEM-27 |
| `search()` 自己守住 `retrieval_max_bytes` | 單元 | T-MEM-28 |
| 記憶 id 在兩個寫入者下不重複 | 整合（並發） | T-MEM-29 |
| `load_span()` 不受 256 KiB tail 限制 | 整合（大檔） | T-MEM-30 |
| `show` 自我截斷且 JSON 有效 | 單元 | T-MEM-17 |
| 自動檢索不含 `report`、assistant 標未查證 | 整合 | T-MEM-18 |
| 報告記錄進索引、可由 brief 命中、重建後仍在 | 整合 | T-MEM-19 |
| `user_version` 1→2 重建成功 | 整合 | T-MEM-20 |
| `doc_id` 格式錯誤回 `ERR-MEM-007` | 單元 | T-MEM-21 |
| 自動檢索只經 `search_for_turn`，不含 `report` | 單元 | T-MEM-22 |
