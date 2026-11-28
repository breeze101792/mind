# 資料模型

狀態：draft · 更新：2026-11-28（ADR-0022：`summary` 記錄）

所有**持久資料**位於 repo 內的 `.mind/`（`data_dir` 預設值，相對 `mind.toml` 所在目錄解析）。socket 與 pid 等**執行期檔案**不放這裡，見 `operations/deploy.md` §3。刪除 `.mind/` 即移除全部使用者資料。所有記錄都帶 `schema_version`（整數），升級時遞增並提供遷移。

```
.mind/                              # 持久資料（socket／pid 在 $XDG_RUNTIME_DIR）
├── sessions/<session_id>.jsonl      每次對話一檔，append-only
├── memory/permanent/<id>-<slug>.md  永久記憶，一則一檔
├── notes/<slug>.md                  助理筆記
├── index.db                         SQLite，FTS5 全文索引
├── outbox/<id>.json                 N1 結果投遞佇列
├── jobs/<job_id>.json               任務 journal
├── reports/<report_id>.json         子代理報告記錄（含來源）
├── logs/mind.log                    日誌（保留，可備份）
├── cli_history                      CLI 指令歷史
└── audit/tools-<YYYY-MM>.jsonl      工具呼叫稽核
```

## 1. Session

| 欄位 | 型別 | 單位／範圍 | 說明 |
| --- | --- | --- | --- |
| `session_id` | string | ULID，26 字元 | 檔名即 id，字典序即時間序 |
| `created_at` | string | ISO 8601 含時區 | 建立時間 |
| `cwd` | string | 絕對路徑 | 建立時的工作目錄，供工具預設路徑 |
| `model` | string | provider/model | 本 session 使用的模型，記錄用 |
| `frontend` | string | `cli` / `voice` | 來源前端 |

生命週期：永久保留（`memory.session_retention_days = 0` 表示不刪）。刪除只由使用者手動執行。

## 2. Session 記錄（JSONL 每行一筆）

共同欄位：`schema_version`、`seq`（從 1 遞增，同檔內唯一）、`ts`（ISO 8601）、`role`。

**user**

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `text` | string | 使用者原話；語音模式為 ASR 定稿 |
| `source` | string | `cli` / `voice` |
| `asr_confidence` | number? | 0–1，僅語音 |

**assistant**

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `turn_id` | string | ULID |
| `kind` | string | `user` / `report` |
| `reason` | string | `complete` / `interrupted` / `error` / `budget` / `suspended` |
| `display_text` | string | 完整輸出，含被吞掉的部分 |
| `spoken_text` | string | **本回合打算講的**全部文字（播報＋最終答案）；定稿後不可改 |
| `narration_text` | string | 本回合實際播出的播報句，依序串接；必須是 `spoken_text` 的前綴，讓 `narration_text + display_text` 還原 `spoken_text` |
| `interrupted` | bool | 回合在思考階段被取消（不是播放被插話，後者見 `playback`） |
| `spoken_chars` | int | `spoken_text` 的字元數；不是「使用者聽到的字數」 |
| `tool_calls` | int | 本回合工具呼叫次數 |
| `report_ids` | string[]? | `kind=report` 的回合，或併入背景結果的 `kind=user` 回合（ADR-0015）：本回合所依據的報告記錄 id；讓「你是在哪裡看到的」可由記錄追到來源 |

**tool**

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `call_id` | string | 對應 `tool.call` 事件 |
| `server`、`tool` | string | MCP server 名與工具名 |
| `args_digest` | string | 參數的 SHA-256 前 16 字元；完整參數在稽核檔 |
| `ok` | bool | 工具是否成功 |
| `bytes` | int | 結果位元組數（截斷後） |
| `summary` | string | 前 512 字元，供 context 使用 |

**narration**（播報也入帳，否則模型不知道自己講過什麼）

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `job_id` | string? | 所屬任務；`ack` 可能在任何任務建立前產生，故可為 null |
| `kind` | string | `ack` / `progress`（權限詢問與系統通知各自有事件型別；任務結果是 `report` 回合） |
| `text` | string | 實際講出的句子 |

**playback**（播放到哪裡；ADR-0012）

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `turn_id` | string | 對應的 assistant 記錄；同一 `turn_id` 至多一筆。記錄可在 assistant 記錄**之前**寫入（插話發生在回合仍思考時） |
| `heard_chars` | int | 該回合 `display_text` 中**已播完**的字元數（0 ≤ n ≤ 長度） |
| `reason` | string | `barge_in` / `truncated` / `complete` |

- 由 `speech.report` 觸發，可在該回合 `turn.end` 之後寫入；只追加，不改寫 assistant 記錄。
- 不進 FTS 索引，不計入 `max_turns` 的回合數。
- 下一回合的 context 用 `display_text[:heard_chars]` 取代該回合的內容，並附一行切斷標記。

**summary**（壓縮後的摘要；ADR-0022）

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `covers` | `[int, int]` | 被這份摘要覆蓋的 `seq` 範圍，含頭含尾；由程式計算的連續前綴（不是從 1 開始也可以：第一份的起點是當時最舊的未覆蓋 seq） |
| `text` | string | 摘要本體，≤ `context.summary_max_tokens`（以工具輸出的長度約束） |
| `model` | string | 產生它的 provider/model，供日後判斷品質 |
| `fidelity` | number | 保真檢查的分數（0–1）；低於 `context.fidelity_min` 的摘要不會被寫入 |
| `schema_version` | int | 與其他記錄相同 |

- 只追加，不改寫任何既有記錄；同一 session 可以有多筆，`load_summary()` 取最後一筆。
- 不進 FTS 索引。原始 user／assistant 記錄仍保留且仍被索引，`memory.search`／`memory.show` 照樣查得到被覆蓋的內容。
- `load_recent_turns()` 必須跳過它；它不是對話訊息。
- 讀取不需要遷移：既有讀者對未知 `role` 已經回 `None`（`_indexable`），只是本版之前沒有 producer。

## 3. 永久記憶（markdown ＋ front matter）

```markdown
---
schema_version: 1
id: MEM-0007
created: 2026-11-18T09:12:00+08:00
updated: 2026-11-18T09:12:00+08:00
kind: preference
tags: [tooling, editor]
source_session: 01JEX...
reason: 使用者說他固定用 neovim，且不想每次重講
---

使用者的預設編輯器是 neovim，偏好 terminal 內工作。
```

| 欄位 | 範圍 | 說明 |
| --- | --- | --- |
| `kind` | `preference` / `fact` / `habit` / `routing` | 分類，影響載入優先序與檢索加權 |
| `tags` | 0–8 個 | 小寫、`[a-z0-9-]` |
| `source_session` | string? | 來源 session；agent 自省產生時為 null |
| `reason` | string | 為何值得記；不得為空，避免無意義堆積 |
| `updated` | ISO 8601 | 同一 `id` 可被更新，不新增重複條目 |

載入規則：`preference` 與 `routing` 全量載入（預算上限 `memory.permanent_budget_tokens`）。`fact` 與 `habit` 只載入標題與標籤，內文靠檢索。

## 4. 筆記

`notes/<slug>.md`，front matter 只帶 `schema_version`、`title`、`updated`、`tags`。內文自由。助理可建立、改寫、刪除；刪除為軟刪除（移到 `notes/.trash/`）。

## 5. 索引（SQLite）

```sql
CREATE TABLE doc (
  doc_id     TEXT PRIMARY KEY,   -- 'sess:<id>:<seq>' | 'mem:<id>' | 'note:<slug>' | 'report:<report_id>'
  kind       TEXT NOT NULL,      -- session | memory | note | report
  label      TEXT NOT NULL,      -- user | assistant | memory | note | report
  ref        TEXT NOT NULL,      -- 檔名或 id
  session_id TEXT,
  ts         TEXT NOT NULL,      -- ISO 8601
  title      TEXT,
  body       TEXT NOT NULL,      -- 原文
  refs       TEXT                -- JSON 陣列；目前只放 'report:<id>'
);
-- PRAGMA user_version = 2；版本不符即重建（索引是衍生物，不視為資料遺失）。
-- refs 由 assistant 記錄的 report_ids 產生（每項前綴 report:）；其他 kind 為 NULL。
-- doc.body 存原文（供 show() 與 snippet）；doc_fts.body 才存 tokenize_for_index() 的結果。
-- 索引重建時 label 由 kind 與 session 的 role 推導，不依賴舊索引。
CREATE VIRTUAL TABLE doc_fts USING fts5(
  title, body, content='doc', content_rowid='rowid',
  tokenize='unicode61 remove_diacritics 2'
);
```

中文分詞注意：`unicode61` 對中文以字元為單位切分，召回尚可、精確度一般。若實測不足，改用 `trigram` tokenizer（SQLite 3.34+ 內建）或外部斷詞，介面不變。

> 修正（2026-11-18，challenger 指出）：上述說法不成立。實測 `unicode61` 會把整句中文當單一 token，`trigram` 又無法匹配兩字詞。實際做法是先以 `tokenize_for_index()` 自行切成單字＋二字組再寫入 `doc_fts.body`；`doc.body` 保留原文。詳見 `architecture/modules/memory.md`〈索引與中文分詞〉。

索引更新：寫入 session／記憶／筆記／報告記錄後同步 upsert；啟動時若 `doc` 與檔案數量不符則重建。

## 6. 任務（記憶體內，重啟不保留）

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `job_id` | string | ULID |
| `session_id`、`turn_id` | string | 來源 |
| `title` | string | 一句話，給播報與 `/jobs` 用 |
| `state` | enum | `queued`/`running`/`waiting_permission`/`done`/`failed`/`cancelled`/`orphaned` |
| `delivered` | bool | 報告已寫入 session 後設為 true，避免重複回報 |
| `created_at`、`started_at`、`ended_at` | ISO 8601? | 用於門檻判定 |
| `steps_used`、`tokens_used` | int | 對照預算 |
| `result_summary` | string? | 完成後的一句話結論；長度 ≤ `reports.max_chars` |
| `error` | object? | `{code, message}` |

重啟政策：執行中的任務不恢復，重啟時全部標記為 `orphaned` 並以**一則合併報告**回報（ADR-0008）。結果已寫入 session 記錄者不重跑。

## 7. 權限請求（記憶體內）

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `request_id` | string | ULID |
| `call_id` | string | 對應工具呼叫 |
| `job_id` | string? | 所屬任務；無任務時為 null（`ack` 前的詢問） |
| `origin_session` | string | 發起該回合的 session；只送給綁定它的連線（重連後仍可回答） |
| `server`、`tool` | string | 請求對象 |
| `args_digest` | string | 供顯示與稽核 |
| `expires_at` | ISO 8601 | 逾時即 deny |
| `decision` | enum? | `allow`/`deny`/`timeout`/`cancelled` |

## 8. Outbox（N1 前置）

擁有者：`narration` 模組（它同時決定 `quiet_hours` 與「無前端連線」兩種情況）。

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `id` | string | ULID |
| `job_id`、`session_id` | string | 來源 |
| `text` | string | 已由模型措辭過的完整句子 |
| `state` | enum | `pending`/`delivered`/`expired` |
| `delivered_at` | ISO 8601? | |

## 9. 稽核

工具呼叫：`audit/tools-<YYYY-MM>.jsonl`，每行一筆，欄位 `ts`、`session_id`、`call_id`、`server`、`tool`、`args`（完整，已遮罩敏感值）、`decision`、`outcome`、`bytes`、`duration_ms`。保留 12 個月，按月分檔。

記憶寫入（含壓縮產生的候選）：`audit/memory-<YYYY-MM>.jsonl`，每行一筆，欄位 `ts`、`session_id`、`source`（`tool` / `compression`）、`action`（`add` / `rejected`）、`memory_id?`、`reason`、`summary_seq?`、`overlap?`（被拒時的重疊比例）。由 MOD-0009 寫入，不經 gateway。

## 10. 報告記錄（`.mind/reports/<report_id>.json`）

擁有者：`subagents` 模組（寫入），`memory` 負責索引與讀取。`report_id` = 子代理 job id，與 `.mind/subagents/<report_id>.jsonl` 同名。

| 欄位 | 型別 | 範圍 | 說明 |
| --- | --- | --- | --- |
| `schema_version` | int | 1 | 版本 |
| `report_id` | string | ULID | 子代理 job id |
| `session_id` | string | ULID | 父 session |
| `turn_id` | string | `sub-<report_id>` | 子代理的 turn id，與稽核對得上 |
| `frontend` | string | `cli`/`voice` | 來源前端 |
| `created_at` | ISO 8601 | — | 完成時間 |
| `brief` | string | ≤2000 字元 | 任務簡報全文 |
| `summary` | string | ≤`reports.max_chars` | 已剝除 footer 的結論 |
| `sources` | array | ≤5 | `[{name ≤80, url ≤300}]`，模型宣稱的來源 |
| `unresolved` | array | ≤3 | 每條 ≤160 字元 |
| `fetched` | array | ≤10 | `[{tool, target ≤300, ok}]`，程式記錄的實際呼叫 |
| `partial` | bool | — | 預算或逾時導致的不完整 |
| `sources_truncated` | bool | — | `sources` 超過 5 條或 `unresolved` 超過 3 條時為真 |
| `duration_ms`、`tokens` | int | — | 成本 |

生命週期：永久保留，與 session 同步刪除範圍。索引對應 `doc_id = report:<report_id>`、`kind = report`、`label = report`、`ref = reports/<report_id>.json`、`session_id = 父 session`、`body = brief + summary + 來源名稱 + 未解項目`（合成文字；不含 `fetched` 的 URL，避免把網址當關鍵詞命中）。

因為 `body` 是合成文字，`memory.show()` 對 `report` 類必須再讀 `.mind/reports/<id>.json` 才拿得到 `sources`、`unresolved`、`fetched`、`brief`、`partial`；`session`／`memory`／`note` 的 `body` 則直接取自索引原文，不重讀檔案。`fetched` 是 OPEN-5 人工比對的輸入：把 `sources` 的 URL 與 `fetched` 的 target 對照，就看得出模型是否引用了沒讀過的頁面。

**不放進索引**：抓回來的頁面正文、`fetched` 的 URL。理由：正文會淹掉 session 與 memory 的命中；URL 只在追問來源時才有用，由 `show()` 回傳。

## 11. 版本與遷移

| 對象 | 版本位置 | 遷移方式 |
| --- | --- | --- |
| session JSONL | 每行 `schema_version` | 讀取時逐行升級後重寫；舊檔備份為 `.v<n>.bak` |
| 永久記憶／筆記 | front matter | 讀取時升級，寫回時保留新版本 |
| 報告記錄 | 每檔 `schema_version` | 未知版本或損毀 → 跳過並記 warning（`ERR-MEM-008`），不阻擋啟動 |
| 索引 | `PRAGMA user_version`（現為 2） | 版本不符直接重建（可從檔案重建，不視為資料遺失） |
| 設定 | `config.toml` 頂層 `schema_version` | 啟動時比對，缺少欄位補預設值，不合法則拒絕啟動並指出欄位 |
