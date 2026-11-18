# MOD-0009 `core/memory/`

**用途**：三層記憶的儲存、索引與檢索。
**不得做**：不決定該記什麼（由模型決定）；不裁剪 prompt（由 `agent` 依預算裁剪）；不做對話邏輯。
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

### `load_recent`

```python
def load_recent(session_id: str, max_turns: int = 40) -> list[Message]
```

回傳最近 `max_turns` 個回合的訊息，**不依 token 預算裁切**（裁切由 `agent` 擁有，避免兩套規則互相打架）。超出 `max_turns` 的部分以一行註記取代（`[earlier turns omitted]`）。

### `search`

```python
def search(query: str, *, top_k: int = 8, kinds: set[str] | None = None) -> list[Passage]
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 全文檢索，這是唯一的檢索介面（之後換向量只換實作） |
| 回傳 | `Passage(doc_id, kind, ref, ts, title, snippet, score)` |
| 後條件 | 長度 ≤ `retrieval_top_k`；總位元組 ≤ `retrieval_max_bytes`；每段帶 `doc_id` |
| 計時 | p95 ≤ 150 ms |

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
| 錯誤 | 缺 `reason` 或 `source_session` 且非自省 → 拒絕（`ERR-MEM-002`） |

### `write_note` / `delete_note`

```python
def write_note(slug: str, title: str, body: str) -> None
def delete_note(slug: str) -> None     # 軟刪除，移到 notes/.trash/
```

### `rebuild_index`

```python
def rebuild_index() -> int
```

掃描檔案重建 `doc` 與 `doc_fts`，回傳文件數。耗時與檔案數成正比，啟動時僅在數量不符時執行。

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

代價：索引約為原文 2 倍；`tokenize_for_index` 的版本改變時，索引必須重建（`rebuild_index()` 已支援）。

## 模型寫入的入口

模型不能直接呼叫 `Memory`。它透過一個 in-process MCP server（`memory.write_memory`、`memory.write_note`）寫入，路徑與其他工具相同：經 `gateway` 的策略、驗證與稽核。

| 工具 | 參數 | 行為 |
| --- | --- | --- |
| `memory.write_memory` | `kind`、`body`、`reason`、`tags` | 呼叫 `write_memory()`；`source_session` 取自 `Memory.active_session`（由 `agent` 在回合開始設定、結束清除） |
| `memory.write_note` | `slug`、`title`、`body` | 呼叫 `write_note()` |

理由：`MEM-007` 要求每則永久記憶都有 `reason` 與來源；由模型自己捏造 session id 會讓追溯失效，因此來源由行程記錄，不經模型。

檔名 slug 只保留 ASCII：CJK 檔名會讓假設「一位元組一字元」的工具出錯。

## REQUIRES

`config`：`data_dir`、`permanent_budget_tokens`、`retrieval_top_k`、`session_retention_days`。

## OWNS

`mind/sessions/*.jsonl`、`mind/memory/permanent/*.md`、`mind/notes/*.md`、`mind/index.db`。任何其他模組不得直接開這些檔案。

## INVARIANTS

1. Session 檔 append-only；既有行永不改寫（遷移例外，需另存 `.bak`）。
2. 每行／每檔都帶 `schema_version`。
3. `doc.rowid` 與 `doc_fts.rowid` 一一對應；`doc` 是索引的唯一真相。
4. 檔案系統是真相，索引是衍生物；刪索引不得造成資料遺失。
5. 記憶寫入為原子（暫存 + rename），半寫狀態不可見。
6. 每則永久記憶有唯一 `id`，格式 `MEM-<四位數>`，遞增不重用。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-MEM-001` | session 記錄的未知主要 schema 版本 | 跳過該筆，記 warning，續讀 |
| `ERR-MEM-002` | 記憶缺 `reason` | 拒絕寫入，回結構化錯誤 |
| `ERR-MEM-003` | 檔案寫入失敗（磁碟滿、權限） | 向上拋；回合結束時捕捉並記 error，不宣稱成功 |
| `ERR-MEM-004` | 索引損毀（`SQLITE_CORRUPT`） | 重建索引，記 warning |
| `ERR-MEM-005` | 最後一行被截斷 | 載入時丟棄該行，記 warning |
| `ERR-MEM-006` | 永久記憶／筆記的未知 schema 版本 | **拒絕啟動**並指出檔案；這些是使用者資料，不得猜測或略過 |

## CONCURRENCY

- 對外全是 `async`（除同步的 `load_recent`、`search`，它們內部以 `run_in_executor` 丟到 DB 執行緒）。
- 專屬 DB 執行緒持有唯一 `sqlite3.Connection`（`check_same_thread=False` 但只由該執行緒使用）。
- 寫入經單一佇列序列化；讀取可並發（WAL 模式）。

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
