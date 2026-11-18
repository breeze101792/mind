# 資料模型

狀態：draft · 更新：2026-11-18

所有**持久資料**位於 repo 內的 `.mind/`（`data_dir` 預設值，相對 `mind.toml` 所在目錄解析）。socket 與 pid 等**執行期檔案**不放這裡，見 `operations/deploy.md` §3。刪除 `.mind/` 即移除全部使用者資料。所有記錄都帶 `schema_version`（整數），升級時遞增並提供遷移。

```
.mind/                              # 持久資料（socket／pid 在 $XDG_RUNTIME_DIR）
├── sessions/<session_id>.jsonl      每次對話一檔，append-only
├── memory/permanent/<id>-<slug>.md  永久記憶，一則一檔
├── notes/<slug>.md                  助理筆記
├── index.db                         SQLite，FTS5 全文索引
├── outbox/<id>.json                 N1 結果投遞佇列
├── jobs/<job_id>.json               任務 journal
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
| `spoken_text` | string | 實際到達使用者的文字（播報＋最終答案） |
| `interrupted` | bool | 是否被打斷 |
| `spoken_chars` | int | 被打斷時，`spoken_text` 已輸出的字元數；未打斷時等於長度 |
| `tool_calls` | int | 本回合工具呼叫次數 |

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
  doc_id     TEXT PRIMARY KEY,   -- 'sess:<id>:<seq>' | 'mem:<id>' | 'note:<slug>'
  kind       TEXT NOT NULL,      -- session | memory | note
  ref        TEXT NOT NULL,      -- 檔名或 id
  session_id TEXT,
  ts         TEXT NOT NULL,      -- ISO 8601
  title      TEXT,
  body       TEXT NOT NULL
);
-- body 存的是 tokenize_for_index() 的輸出，不是原文；
-- 原文在 doc.body，供顯示與重建索引使用。
CREATE VIRTUAL TABLE doc_fts USING fts5(
  title, body, content='doc', content_rowid='rowid',
  tokenize='unicode61 remove_diacritics 2'
);
```

中文分詞注意：`unicode61` 對中文以字元為單位切分，召回尚可、精確度一般。若實測不足，改用 `trigram` tokenizer（SQLite 3.34+ 內建）或外部斷詞，介面不變。

> 修正（2026-11-18，challenger 指出）：上述說法不成立。實測 `unicode61` 會把整句中文當單一 token，`trigram` 又無法匹配兩字詞。實際做法是先以 `tokenize_for_index()` 自行切成單字＋二字組再寫入 `doc_fts.body`；`doc.body` 保留原文。詳見 `architecture/modules/memory.md`〈索引與中文分詞〉。

索引更新：寫入 session／記憶／筆記後同步 upsert；啟動時若 `doc` 與檔案數量不符則重建。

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
| `result_summary` | string? | 完成後的一句話結論 |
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

每行一筆，欄位：`ts`、`session_id`、`call_id`、`server`、`tool`、`args`（完整，已遮罩敏感值）、`decision`、`outcome`、`bytes`、`duration_ms`。保留 12 個月，按月分檔。

## 10. 版本與遷移

| 對象 | 版本位置 | 遷移方式 |
| --- | --- | --- |
| session JSONL | 每行 `schema_version` | 讀取時逐行升級後重寫；舊檔備份為 `.v<n>.bak` |
| 永久記憶／筆記 | front matter | 讀取時升級，寫回時保留新版本 |
| 索引 | `PRAGMA user_version` | 版本不符直接重建（可從檔案重建，不視為資料遺失） |
| 設定 | `config.toml` 頂層 `schema_version` | 啟動時比對，缺少欄位補預設值，不合法則拒絕啟動並指出欄位 |
