# 系統架構總覽

狀態：draft · 更新：2026-11-27 · 模組契約見 `modules/`

## 1. 形狀

單一行程的 asyncio daemon，對外只有一個 Unix socket。前端是笨的，核心是唯一的行為來源。語音是**另一個行程**的前端，用同一條 socket 與同一組事件，因此 daemon 內沒有任何音訊程式碼。

```
┌──────────────┐   NDJSON over UDS   ┌──────────────────────────────────────┐
│ frontends/   │◄───────────────────►│ daemon/server  (adapter only)        │
│  cli.py      │                     │        │                             │
│  (P2 voice)  │                     │        ▼                             │
└──────────────┘                     │   core/bus  (typed events)           │
                                     │        │                             │
                                     │        ▼                             │
                                     │   core/agent  (turn + agent loop)    │
                                     │     │        │            │          │
                                     │     ▼        ▼            ▼          │
                                     │ narration  jobs      tool-gateway    │
                                     │     │        │            │          │
                                     │     │        └────► gateway          │
                                     │     │                     │          │
                                     │     ▼                     ▼          │
                                     │  speech queue        mcp-manager      │
                                     │                           │          │
                                     │  core/llm  ◄──────────────┘          │
                                     │  core/memory (session/mem/notes/FTS5)│
                                     │  core/config                         │
                                     └──────────────────────────────────────┘
```

## 2. 模組清單與理由

每個模組都有真實觸發條件；純粹為了整齊而存在的邊界一律砍掉。

| 模組 | 責任 | 存在的理由 |
| --- | --- | --- |
| MOD-0001 `daemon/` | 生命週期、關閉順序、socket 轉接 | 需要明確的關閉順序，且核心不得 import 前端 |
| MOD-0002 `core/bus.py` | 型別化事件匯流排 | 解掉 core → daemon → core 的循環依賴；讓 P2 音訊層能訂閱同一事件 |
| MOD-0003 `core/agent.py` | 回合狀態機與 agent loop | 系統的心臟：串流、工具、續答、`spoken_text` 定稿。不能只是一組 enum |
| MOD-0004 `core/narration.py` | 播報決策 + 朗讀佇列 | 兩個寫入者（回合、任務）需要單一排序點；決策與佇列必須分離 |
| MOD-0005 `core/jobs.py` | 任務註冊表、runner、預算、取消 | 子代理與工具任務共用同一套預算與取消，避免兩套機制 |
| MOD-0006 `core/tools/gateway.py` | 權限、驗證、截斷、稽核 | 協議無審批機制，這是唯一攔截點 |
| MOD-0007 `core/mcp/` | server 生命週期、探索、命名空間 | stdio 子行程需要監督與重連；命名空間是協議缺口 |
| MOD-0008 `core/llm/` | provider 介面與 adapter | 模型會換，串流與工具呼叫的介面必須定死 |
| MOD-0009 `core/memory/` | 三層儲存、索引、檢索；報告記錄的索引與 `memory.search`／`memory.show` | 三種儲存語意不同（append-only／可改寫／可刪），不能混在一個 DAO；模型需要一個由它自己發起的回溯入口 |
| MOD-0010 `core/config.py` | 設定載入與驗證 | 門檻與策略集中一處，避免散落在各模組 |
| MOD-0011 `audio/`（P2） | 擷取、AEC、VAD、ASR、TTS | CPU 密集且需獨立行程；與核心的介面現在就定 |
| MOD-0012 `toolshell/` | 自家 MCP server | 唯讀 shell 需要自己的 argv 與路徑限制，不能放進 daemon |
| MOD-0013 `core/subagents/` | 子代理：獨立 context、受限工具、預算、帶來源的摘要、報告記錄 | 模型要能主動把一件自成一體的事外包出去；以 MCP 工具形式提供，路徑與其他工具相同 |
| MOD-0014 `websearch/` | 自家 MCP server：網頁搜尋與抓取 | 對外取用需要自己的逾時、大小上限與格式分流；端點屬個人設定，不得進版控，因此不能寫進 daemon |
| MOD-0015 `core/compression.py` | prompt 估算、超預算時的精簡（安全網）、背景壓縮舊對話 | 估算有兩個消費者（`agent` 與子代理路徑），放進 `agent` 會讓 `subagents` import `agent`；`memory` 的契約明文不裁 prompt。壓縮必須在背景且可先占，不能走 `jobs`（會變成使用者看得到的報告回合） |

合併與否決：

- **jobs 與 subagent 合併**成一個模組、兩種 runner。子代理就是「runner 是一個 LLM loop 的任務」，分開寫會有兩套預算與取消。
- **narration 的佇列故意很笨**：只接受已定稿的句子（優先序、可否插話），不做決策。若佇列也做決策，回合與任務兩個寫入者就會互相搶。
- **不建 DAO 層**：沒有第二個資料庫，抽象只是繞路。
- **不建 event-sourcing 框架**：session JSONL 與 job journal 已足夠。
- **`websearch` 不併入 `toolshell`**：兩者要能分開關。合併後「檔案可讀、網路不可用」就無法用 `mind.toml` 一行表達，權限退化成全開或全關。

## 3. 依賴方向（必須無環）

```
daemon ──► core.agent ──► {narration, jobs, tool-gateway} ──► {llm, mcp, memory} ──► config
   └──────────────────────────────────────────────────────────────► （組裝點）
```

- `daemon` 是唯一的組裝點，可以 import 全部 core 模組（啟動、關閉、socket 轉接）。
- 其餘模組之間只允許上圖的箭頭方向：無環。
- `daemon` 不得被任何 core 模組 import。
- `gateway → mcp`（schema 與呼叫）、`gateway → memory`（稽核寫入）、`agent → memory`（逐字稿）。
- `jobs → gateway`（任務內的工具呼叫）、`jobs → llm`（子代理 runner）。
- `subagents → {gateway, llm, memory}`；它不 import `jobs` 以外的核心狀態，也不被 `jobs` import（避免兩套預算與取消）。
- `jobs → agent` 只透過 `on_finished` 回呼（不 import）。
- `compression` 依賴 `config`、`llm`、`memory`；被 `agent` 與 `subagents` 依賴，生命週期由 `daemon` 啟停。它不 import `agent`：範圍由 `choose_span()` 從帶 `seq` 的 `TurnView` 自己算，`agent` 只呼叫 `estimate_messages()`／`choose_span()`／`fit()`／`schedule()`／`preempt()`。
- `toolshell` 與 `websearch` 是獨立行程，不被任何 core 模組 import；core 只透過 `mcp` 的命名空間看到它們的工具。
- 以 `import-linter` 在 CI 強制，不是靠自律。

## 4. 併發模型

| 工作 | 位置 | 防止的失敗 |
| --- | --- | --- |
| socket I/O、agent loop、MCP 呼叫、播報消費、任務排程 | 單一事件迴圈 | 回合與任務狀態不需鎖（無跨 await 的共享可變狀態） |
| SQLite／FTS5 | 專屬執行緒，寫入經由佇列序列化 | SQLite 執行緒綁定錯誤、交錯寫入損毀 |
| MCP server | 子行程（stdio） | 工具崩潰不拖垮 daemon；stdin/stdout 自然隔離 |
| 記憶體檢索、其他 CPU 工作 | `asyncio.to_thread`（>10 ms 者） | 事件迴圈停頓造成串流斷續 |
| 音訊擷取／AEC／VAD／ASR／TTS（P2） | 獨立行程，環形緩衝，`call_soon_threadsafe` 回報 | GIL 競爭與 DSP 抖動 |
| 背景上下文壓縮（MOD-0015） | 事件圈上的獨立 task，每個 session 至多一個；`turn.start` 先占 | 壓縮排在使用者前面，吃掉首字預算；同一 session 兩份摘要互相覆蓋 |

規則：**事件迴圈擁有的狀態不加鎖；跨執行緒只傳佇列，不共享可變物件。** 唯一的「鎖」是 DB 執行緒的單連線約定，加上 MOD-0009 的記憶寫入鎖（`MEM-` id 配置與寫檔）。

## 5. 主要資料流

**一個文字回合**

1. `server` 收到 `input.text` → `agent.handle_input()`。
2. `agent` 取 `config`、`memory` 的環境與記憶片段，組 prompt。
3. `llm.stream()` 回非同步事件：`text` 或 `tool_calls`。
4. 首事件為 `tool_calls` → `jobs.create(runner=ToolRunner)` → `jobs.wait(job_id, ack_threshold_ms)`。
5. 任務內：`gateway` 決策 → 必要時 `permission`（經 bus，只送發起連線）→ `mcp` 呼叫 → 截斷 → 稽核。
6. 門檻內完成 → 結果回饋模型 → 續答 → `assistant.delta`；逾時 → 本回合尚未出聲才 `narration.acknowledge()`（ADR-0018）→ `close_turn()` → `turn.end(reason=suspended)`，任務轉背景。
7. 回合結束：定稿 `spoken_text` → 寫 session → 索引 upsert → 可能寫一則永久記憶。
8. 事件經 `bus` → `server` → 前端。

**一個背景任務**

1. 逾時後任務已存在（步驟 6），`agent` 回到 IDLE，任務狀態每次變化寫 journal 並發 `job.update`。
2. 20 s 未完成 → `narration.progress()` 一句；之後每 60 s 最多一句。
3. 完成 → `jobs.on_finished()` → `agent.job_finished(job)`；`report_coalesce_ms` 到期後排入 **一個** `report` 回合。若使用者正在說話（`input.state.capturing`），先不排：留在 `pending_reports`，下一則 `input.text` 把它併進同一個回合（ADR-0015）。
4. `report` 回合：把結構化結果（結論／來源／未確認／已讀取）注入，由模型措辭 → `job.report`（可合併多個任務）。
5. 若無前端連線或處於 `quiet_hours` → 報告仍寫入 session，並由 `narration` 寫入 outbox。
6. 子代理的另一份輸出是報告記錄（`.mind/reports/`）：它進索引但不進自動檢索，只在模型主動 `memory.search`／`memory.show` 時出現（ADR-0011）。

## 6. 狀態所有權

| 狀態 | 擁有者 | 生命週期 | 重啟後 |
| --- | --- | --- | --- |
| 回合狀態 | `agent` | 一個回合 | 不保留；`spoken_text` 已寫入 session |
| session 逐字稿 | `memory` | 永久 | 保留（來源真相） |
| 報告記錄 | `subagents` 寫、`memory` 索引 | 永久 | 保留；可重建索引 |
| 任務註冊表 | `jobs` | daemon 執行期 | journal 保留；執行中標 `orphaned` 並回報 |
| 朗讀佇列 | `narration` | daemon 執行期 | 不保留（已定稿的句子先入帳） |
| 記憶索引 | `memory` | daemon 執行期 | 可重建 |
| MCP 連線與工具表 | `mcp` | daemon 執行期 | 重新探索 |
| 權限策略與「永遠允許」 | `config` | 永久 | 設定檔 |

## 7. 五個最危險的正確性問題

| # | 問題 | 機制 |
| --- | --- | --- |
| 1 | 確認語與結果競態（講了「我查一下」又講一次） | 每個（回合，工具）只 arm 一次；本回合已產生顯示文字就不播確認語（ADR-0018）；單一佇列消費者（去重只作用在 `progress`，不套用 `ack`） |
| 2 | 任務結果遺失 | job 狀態含 `delivered`；報告先寫 session 再送前端；重啟掃 journal 補報**仍在執行**的任務。已 `done` 但尚未回報的批次只存在記憶體，重啟即失去播報（記錄與索引仍在，可檢索）——等待使用者說完會把這個窗口從 1.5 s 放大到 60 s，見 ADR-0015 |
| 3 | 重複朗讀（工具續答後模型重講） | 回饋給模型的是定稿的 `spoken_text`，不是原始 delta；相鄰近重複句去重 |
| 4 | context 漂移（自以為講過別的、把截斷結果當完整） | `spoken_text` 帶切斷標記；截斷結果帶明確註記；記憶版本化 |
| 5 | 插話撞上已執行的工具 | 每個呼叫帶 `turn_id`；死回合的遲到結果丟棄但記錄副作用，並告知使用者實際執行了什麼 |

## 8. 垂直切片（第一個可跑的東西）

`server → bus → agent（mock LLM 腳本化：第一事件為 tool call）→ 一個真的 MCP server → gateway（全 allow，但仍發 permission 事件）→ narration 佇列 → session JSONL → CLI 完整事件`。

這一片證明最危險的縫：一次串流呼叫驅動工具、ack 決策、事件協議、工具執行中被取消。其餘都掛在這組契約上。

可延後而不使設計失效：子代理（保留 runner 縫）、FTS5（索引是衍生物）、語音層（narration 已是契約）、完整 `ask` 流程、token 預算細節。

## 9. 模組化決策（顯式結論）

**採用上述 13 個模組，不合併成單一模組。** 理由：三處真實的重複若不合併會分叉（工具與子代理的預算／取消、兩條朗讀路徑、兩套權限判斷），以及一個必須隔離的即時路徑（P2 音訊）。其餘沒有任何「為了整齊」而存在的邊界：沒有 DAO、沒有 repository、沒有 plugin registry。
