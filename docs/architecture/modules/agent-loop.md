# MOD-0003 `core/agent.py`

**用途**：系統的心臟。擁有回合狀態機、agent loop、context 組裝、回合佇列、`spoken_text` 定稿、記憶寫入時機。
**不得做**：不做權限決策（gateway）；不決定何時播報（narration 政策）；不直接觸碰 MCP 或檔案；不裁剪工具結果（gateway）。
**依賴方向**：`config`、`llm`、`gateway`、`jobs`、`narration`、`memory`、`bus`。被 `daemon` 依賴。
**擁有的狀態**：每個 session 的回合佇列與活動回合、token 統計。生命週期 = 行程。
**可見性**：公開模組。

## 狀態機（含任務轉換）

```
IDLE ──input──► THINKING ──text──► THINKING ──► 定稿 ──► IDLE
                   │
                   ├── tool_calls ──► jobs.create(ToolRunner)
                   │                        │
                   │        ┌───────────────┴────────────────┐
                   │        ▼                                ▼
                   │  ≤ ack_threshold_ms                 > ack_threshold_ms
                   │  結果回饋模型                         ack 播報
                   │  續答（回到 THINKING）               turn.end(reason=suspended)
                   │                                      → SUSPENDED → IDLE
                   │                                           │
                   │                                    任務完成 → begin_report
                   │                                           │
                   └───────────────────────────────────────────┘

P2 才進入：LISTENING、SPEAKING。
```

關鍵：**每個工具呼叫都是任務**（`runner=ToolRunner`）。沒有「先判斷快慢再決定要不要背景執行」這種不可能實作的規則。快慢由 `ack_threshold_ms` 的等待結果決定：在門檻內完成就當場續答，超過就把回合掛起、留下一句確認語，任務在背景跑完後以新回合報告。

**查資料走子代理，不留在回合裡**。需要查證的事情（地址、營業時間、價格、天氣、新聞、任何當下的事實）由模型呼叫 `subagent.spawn`，並在 `tools` 指定 `web.search`／`web.fetch`。子代理有自己的 context，能在內部完成「先搜尋、再抓頁」的多輪流程。父層把它當普通工具呼叫：等滿 `ack_threshold_ms` 仍未完成 → 播一句確認語 → **掛起回合**。使用者可以立刻繼續講話，子代理跑完後以 `report` 回合回報摘要（MOD-0013、MOD-0014）。

**`[tools] inline` 是逃生門，預設關閉**。名稱符合樣式的工具不掛起回合：等滿 `ack_threshold_ms` 仍未完成 → `narration.acknowledge()` 照樣播一句 → **繼續等**，最多 `tools.inline_timeout_ms` → 結果以 `role=tool` 附回、回合續答，`reason` 維持 `complete`。只適合確定短、且必須在同一回合內拿到結果的工具；聲音前端留空，因為等待期間使用者對著一個不會回應的麥克風說話。等待期間 `context.cancel` 到達即 `jobs.cancel(job_id)` 並以 `reason=interrupted` 結束。

## 回合種類

| 種類 | 觸發 | 輸入訊息 |
| --- | --- | --- |
| `user` | `input.text` | 使用者原話 |
| `report` | 任務完成／失敗／取消／orphaned | 結構化 `task_result`（不是使用者訊息） |

`report` 回合沿用產生任務的前端（`Job.frontend`）：聲音任務的報告加一段「一兩句、保留來源與未確認項目」的限制（不是「drop anything the user does not need to hear」），並把顯示文字寫入 `spoken_text`。少了這一條，聲音任務的報告在 session 裡是「什麼都沒講」。

兩者都走同一條流程，差別只在起始訊息與最終事件的 `type`（`assistant.end` vs `job.report`）。

## PROVIDES

### `handle_input`

```python
async def handle_input(self, *, text: str, source: Literal["cli", "voice"], session_id: str) -> str
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 排入一個 `user` 回合，回傳 `turn_id` |
| 後條件 | 若該 session 已有活動回合，排隊；`turn_id` 在排入時即配置 |
| 回傳 | `turn_id`（不等回合完成） |

### `job_finished`

```python
async def job_finished(self, job: Job) -> None
```

由 `jobs.on_finished` 呼叫（已被 `wait()` 認領的任務不會走到這裡）。累積到 `pending_reports`，待 `report_coalesce_ms` 到期後排入**一個** `report` 回合。若無前端連線，報告仍寫入 session，並由 `narration.deliver_later()` 進 outbox。

### `cancel`

```python
async def cancel(self, session_id: str, turn_id: str) -> None
```

- 若回合在 `THINKING`：設 `cancel`，LLM 串流 1 s 內關閉，`reason=interrupted`。
- 若回合已 `SUSPENDED`：改為取消其任務（`jobs.cancel`），不產生「interrupted」的假回合。
- 若回合在佇列中尚未開始：直接丟棄，不寫記錄。
- 若回合**已定稿**（`last_finalised[session_id] == turn_id`，也就是播放階段才被插話）：這裡什麼都不做。不加入墓碑、不寫記錄、不產生假回合。切點由 `note_playback` 另行記錄。

「已定稿」不能靠「不在 `active`／`suspended` 裡」推斷：那個集合差集與「排隊中尚未開始」完全相同，兩者混用會讓合法的排隊回合被靜默吞掉。因此 `agent` 明確記住每個 session **最近一個**定稿回合的 `turn_id`（`last_finalised`，大小受 session 數約束）。只有 `session_id` 這個參數能定位它，所以 `cancel()` 必須帶 session —— daemon 手上的 `connection.session_id` 就是來源。

墓碑集合只收「尚未開始」的回合，因此它的大小受佇列上限（5）約束。已定稿的回合不得進入墓碑，否則集合無界成長且會靜默丟棄資料。

### `note_playback`

```python
async def note_playback(
    self, *, session_id: str, turn_id: str, heard_chars: int, reason: str
) -> None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 記錄某回合「實際播到哪裡」，供下一回合的 context 使用（ADR-0012） |
| 參數 | `heard_chars`：該回合 `display_text` 中已播完的字元數，≥0；`reason`：`barge_in` / `truncated` / `complete` |
| 前條件 | `turn_id` 屬於本 session：在 `active`、`last_finalised` 或既有 assistant 記錄之中。**不要求 assistant 記錄已存在**——插話最常發生在確認語播放時，那時回合還在思考、記錄尚未寫入 |
| 後條件 | 同一 `turn_id` 只採第一筆；assistant 記錄存在時 `heard_chars` 夾到 `len(display_text)`，不存在時原樣保存（通常是 0）；寫入一筆 `role=playback` 記錄 |
| 副作用 | `memory.append_playback()` |
| 上下文 | 協程；由 daemon 在收到 `speech.report` 時呼叫，**可在該回合 `turn.end` 之後** |
| 計時 | p95 < 20 ms |

不改寫既有的 assistant 記錄（REQ-CONV-005）。`interrupted` 與 `spoken_text` 仍是定稿時的值，`playback` 記錄回答「聽到了多少」。

### `state`

```python
def state(self, session_id: str) -> AgentState
```

## 回合流程（固定順序）

1. **取佇列**：每個 session 一個 `asyncio.Queue`，單一 worker 協程序列化執行。**同一 session 同時只有一個活動回合**（INV-1）。
2. **組 context**：system prompt → 環境注入 → 永久記憶（`preference`／`routing` 全量）→ 檢索片段（`memory.search_for_turn()`，每行 `[label · ts · doc_id] snippet`，不含 `report`）→ 進行中任務提示（本 session 仍有任務未完成時，一行「查詢進行中，不要重複啟動」）→ `memory.load_recent_turns()` 的近期對話 → 起始訊息（`user` 或 `task_result`）。沒有這一行，使用者問「查到了嗎」時模型看不到任務還在跑，會再開一次查詢，使用者連聽兩句確認語卻等不到答案。

   **近期對話帶播放切點**。`load_recent_turns()` 回傳每則的 `narration_text`、`display_text`、`interrupted` 與 `heard_chars`。若某則 assistant 回合有 `playback` 記錄且 `heard_chars < len(display_text)`，回饋給模型的內容是 `narration_text + display_text[:heard_chars]`，並附一行標記（語言依 `_looks_english(display_text)`）：

   - 中文：`[這一回合你在第 <N> 字之後被切斷，使用者沒有聽到後面的內容。]`
   - 英文：`[This answer was cut off after character <N>; the user did not hear the rest.]`

   沒有 `playback` 記錄時維持 `spoken_text or display_text`。標記只加在 content 裡，不寫回檔案；被截掉的字串不再重述，否則等於讓模型看到它沒講過的話。
3. **裁切**：由 `agent` 依 `context_budget_tokens` 裁切，順序為最舊對話 → 檢索片段 → 工具摘要；system 與永久記憶最後才動。`memory` 不做裁切（避免雙重裁切規則）。

   **現況缺口**：`context_budget_tokens` 已載入但沒有任何消費者（`src/mind/core/config.py:120`），這一步尚未實作。P1.3 的報告回合與 `memory.show` 依賴它；在補上之前，工具結果只受單次 `result_max_bytes` 與 `PAYLOAD_BUDGET_BYTES` 約束（記入 `docs/README.md` 的設計債）。
4. **串流**：`llm.stream(messages, tools)`。
5. **工具事件**：`ToolCalls` → `jobs.create(runner=ToolRunner(...), origin_session=..., frontend=...)` → `await jobs.wait(job_id, ack_threshold_ms)`。
   - **回傳終態** → 標記 `claimed_by_turn`（在同一次呼叫內完成，避免與 `on_finished` 競態）→ 結果以 `role=tool` 附回 → 回到步驟 4。
   - **回傳 `None`（逾時）** → `narration.acknowledge(turn_id, job)` → **仍走步驟 6、7、8**，`reason="suspended"` → 狀態 `SUSPENDED` → 回到 IDLE。任務續跑。
   - **工具名稱符合 `tools.inline`（fnmatch 樣式，預設空）** → 超過 `ack_threshold_ms` 時照樣 `narration.acknowledge()` 播一次，但**不掛起**：以 `tools.inline_timeout_ms` 再等一次，等到即續答（`claimed_by_turn` 照舊），等不到才依上一條掛起。inline 只改變「等多久」，不改變任務、稽核與播報的既有規則。
6. **定稿**：`spoken_text = await narration.close_turn(turn_id)`。這一步會**先送出該回合仍在佇列中的句子（不丟棄）**，再封閉計時器與入口，回傳最終字串。
7. **寫入**：`memory.append_turn()`（含 `display_text`、`spoken_text`、`reason`、`interrupted`、`tool_calls`）→ 索引 → 由模型決定是否 `write_memory`（每回合至多一則）。**掛起的回合照樣寫入**：使用者的問句與已播出的確認語都在裡面，否則報告回合同不到它在報告什麼。
8. **收尾**：`assistant.end` → `turn.end(reason)`。`report` 回合額外發 `job.report`；若此時無前端連線或處於 `quiet_hours`，再呼叫 `narration.deliver_later(job_ids, text)`。

順序的理由：第 6 步必須在第 7 步之前，否則定稿後仍可能有 ack 計時器觸發，寫入的 `spoken_text` 就與使用者看到的不一致（ADR-0007 要防的正是這件事）。

## 報告合併

`jobs.on_finished` 對每個未被認領的任務各觸發一次。`agent.job_finished` 收到後**不立刻**排入回合，而是記入 `pending_reports` 並啟動 `report_coalesce_ms` 計時器（注入的 clock）；計時器到期後把累積的 `job_ids` 一次排成**一個** report 回合。合併的擁有者是 `agent`，不是 `narration`（後者只管句子順序）。

## 報告回合的 payload

`_report_payload()` 的輸出是報告回合唯一的任務資訊來源。它不得只取 `job.result.summary`，也不得解析字串 JSON：工具結果的結構化載荷在 `tool.result.payload` 的 `structured` 欄位（MOD-0005、MOD-0006）。對 `subagent.spawn` 的任務，它把 `structured` 渲染成固定四行：

```
- 台北市 2026-11-21 天氣 [done] (job 01M7VDJ8)
  結論: 乾冷多雲，降雨機率低，氣溫約 14–20°C；建議帶外套。
  來源: 中央氣象署；中央社
  未確認: 降雨機率百分比；日夜分段數字為推估
  已讀取: web.fetch ×2（成功 2，失敗 0）；web.search ×2
```

| 情況 | 渲染 |
| --- | --- |
| 沒有 `structured`（`web.*`、`shell.*`、非 spawn） | `結果:` 加 `job.result.summary` 原文，不套用 spawn 的 renderer |
| `structured` 但缺 `summary` | 列出 `job.result.summary`，並記 warning |
| spawn 卻沒有 `structured` | 記 warning，列出 `job.result.summary`；**不得**退回原始 `content` |
| `structured["summary"]` 為空 | `結論: (no answer)`；job 摘要看起來是 JSON 時也不採用 |
| `sources` 為空 | `來源: (未附來源)` |
| `unresolved` 為空且 `partial=false` | 省略 `未確認` 行 |
| `partial=true` | `未確認` 行最後加 `partial=true` |
| 同回合多個工具結果 | 每個結果各一段，不得只取第一個（REQ-JOB-009） |

**每個插入值都壓成單行。** 子代理的答案來自網路，可以包含看起來像欄位的行。renderer 把 `summary`、來源名稱、`unresolved` 的換行換成 ` / `，並去掉行首的 `-`、`結論:`、`來源:`、`未確認:`、`已讀取:`；續行永不從第 0 欄開始。標頭帶短 `job_id`，讓偽造的第二段無法冒充真任務。

**`已讀取` 只給工具名與次數，不給 URL 或查詢字串。** 使用者要的是「哪個網站」，那由 `來源` 回答；把 `fetched` 的 target 放進 prompt 會讓工具參數有機會被念出來（REQ-TOOL-008、OPEN-9）。target 留在 `.mind/reports/`。

**不設全域長度上限、不丟棄任務段落。** 每段已被 `reports.max_chars` 與 footer 上限約束；同一報告最多合併 `max_concurrent_jobs`（3）個任務，最壞情況約 3 × (`max_chars` ＋ 來源行) ≈ 15 KB，仍在 `context_budget_tokens` 之內。整段丟棄會違反「每個 `job_id` 恰好出現在一則報告中」（MOD-0005 不變量 1），因此不採用。

快速路徑（工具在 `ack_threshold_ms` 內完成）用**同一個 renderer** 產生 `role=tool` 的內容；模型永遠看不到原始 JSON（REQ-SUB-011）。

報告回合寫入 session 時，把 payload 裡出現的 `report_id` 記進該筆 assistant 記錄的 `report_ids`（資料模型 §2）。這是「你是在哪裡看到的」在下一回合可追的依據：該 session 文件在索引裡的 `refs` 由它產生。

**報告回合的檢索查詢**用報告的 `brief`（長度取 `brief[:120]`），不是 `job.title`。`job.title` 對 spawn 任務是工具名 `subagent.spawn`，拿它查索引必然落空（現況缺陷，`_retrieve()` 以 `request.kind == "report"` 時改用它）。

## 報告回合的措辭規則

報告回合除了「一兩句講完」，另有三條硬規則（程式常數，不進設定檔）：

1. 講到數字或具體事實時，要說出來源名稱（口語，例如「氣象署的預報」）；URL 一律不念。
2. `未確認` 行非空或 `partial=true`：回覆必須用一個子句說明哪一項未確認，不得把推估講成事實。
3. `來源` 為 `(未附來源)`：直接說沒查到可驗證的資料或說明沒有附來源，不要複述數字。**不論任務狀態**——`done` 但沒有來源正是最常見的情況。

**語音回合的既有指令要改寫，不是疊加。** 現況同時送出「one or two short sentences」與「Drop anything the user does not need to hear」（`src/mind/core/agent.py:197-204`）；後者與規則 1、2 直接衝突，模型會照它做（2026-11-20 就是這樣）。報告回合的語音指令改為：「口語，一兩句；保留來源名稱與任何未確認的項目。」其他回合不變。

**來源子句是機械底線。** 模型仍可能不提來源，所以定稿前檢查：payload 的 `sources` 非空，而 `display_text` 沒出現任何來源名稱時，附加「依子代理所述，來源：<名稱>。」（英文回合為 `According to the subagent, source: <name>.`）。

- 措辭刻意標明是子代理**宣稱**的來源，不是程式查證過的；`sources` 與 `fetched` 的比對仍是下一步（OPEN-5）。
- 只在 `display_text` 與聲音回合的 `spoken_text` 附加；文字回合的 `spoken_text` 只有播報，附加會違反 ADR-0007。
- 名稱去空白、大小寫不敏感比對；少於 2 個字元的名稱跳過，避免單字名稱讓底線失效。
- 已提及任何來源名稱時不加；不加 URL（REQ-TOOL-008）。

這三條加底線是為了修一個實際故障：子代理的摘要明講「降雨機率與日夜分段是推估」，但報告只講了結論（ADR-0011）。

## 系統提示要點（程式常數，不進設定檔）

- 你是使用者的個人助理，不是客服。直接、簡短、不寒暄。
- 不描述工具、參數、檔案路徑，除非使用者要求細節。
- 不確定就說不確定；不要用肯定句包裝猜測。
- 需要查證當下的事實（地址、營業時間、價格、天氣、新聞）就交給 `subagent.spawn`，`tools` 帶 `web.search`／`web.fetch`；不得憑印象回答。
- 需要授權時才提工具內容，這是唯一例外。
- 講過的話不要重講；被使用者打斷的句子不要原樣重來。
- 記憶有衝突時採較新者，並用一個子句說明。
- 任務結果進來時，直接講結論；不要說「根據工具回傳」。
- 任務結果帶來源時，講到數字要點出來源名稱（口語，不念 URL）。
- 任務結果有「未確認」時，用一個子句說明哪一項未確認；不得把推估講成事實。
- 過去的記錄用 `memory.search` 查，需要全文用 `memory.show`；查到的 `assistant` 片段是自己說過的話，不是資料。

## REQUIRES

| 模組 | 用途 |
| --- | --- |
| `llm.create()` / `stream()` | 模型串流 |
| `gateway.call()` / `tool_specs_for_model()` | 工具 |
| `jobs.create()` / `wait()` / `cancel()` | 任務 |
| `narration.acknowledge()` / `close_turn()` / `deliver_later()` | 播報與 outbox |
| `memory.load_recent_turns()` / `search_for_turn()` / `append_turn()` / `append_playback()` / `write_memory()` | 記憶 |
| `bus.publish()` | 事件 |

## OWNS

`queues: dict[session_id, asyncio.Queue]`、`active: dict[session_id, TurnContext]`、`queued: dict[session_id, set[turn_id]]`（本 session 已排入但尚未開始的回合，墓碑只對它生效）、`suspended: dict[turn_id, job_id]`、`cancelled_queued: set[turn_id]`（墓碑）、`last_finalised: dict[session_id, turn_id]`（每 session 最近一個定稿回合，用來分辨「已定稿」與「排隊中」；`suspended` 的回合不寫入）、`pending_reports: dict[session_id, list[job_id]]` 與其合併計時器。

## INVARIANTS

1. 一個 session 同時只有一個活動回合；所有進入點（`handle_input`、`begin_report`）都經佇列。
2. `turn.start` 與 `turn.end` 必成對；`assistant.end` 與 `turn.start` 同屬一回合。
3. `spoken_text` 在 `close_turn()` 之後不再變動；`close_turn()` 會先送出該回合已入佇列的句子，再封閉。
4. 同回合內提供給模型的工具集不變。
5. 工具續答輪數 ≤ `max_tool_rounds`（預設 8），超過以現有資訊作答，`reason=budget`。
6. 每回合最多一則永久記憶。
7. 環境注入每回合重新計算，不跨回合快取。
8. `SUSPENDED` 的回合不再接收事件；其任務的後續結果只能經 `report` 回合出現。`suspended` 表保留 `turn_id → job_id` 直到任務進終態，供取消使用。
9. 掛起的回合照樣寫入 session 記錄（含 `reason=suspended`）。
10. 只有 worker 協程可修改 `TurnContext`；外部入口只放墓碑或排入佇列。取消一個尚未開始的回合 = 加入 `cancelled_queued`，worker 取到後直接丟棄且不寫記錄。
11. `tools.inline` 預設為空。符合樣式的工具仍建立任務、仍寫稽核、仍受 `max_tool_rounds` 限制；在 `tools.inline_timeout_ms` 內完成時，結果必須在**同一回合**回饋模型，不走 `SUSPENDED` 路徑。逾時後才依一般規則掛起。查資料不得列入 inline：掛起回合是讓使用者能繼續說話的機制。
12. 報告回合的 payload 必含每個工具結果；不得只取第一個，也不得把 `subagent.spawn` 的 JSON 原樣塞進 prompt。
13. 自動檢索只經 `memory.search_for_turn()`；`agent` 不傳 `kinds`，也不自行判斷證據等級。
14. 報告回合的檢索查詢不得是工具名（`job.title`）；沒有報告記錄時才退回 `job.title`。
15. 報告帶 `sources` 而回覆未提及任何來源名稱時，來源子句必附加；不得靠模型自願（REQ-SUB-013）。
16. 語音報告回合不得同時送出「drop anything the user does not need to hear」與來源／未確認規則。
17. 播放切點只經 `note_playback()` 寫入 `playback` 記錄；`agent` 不得改寫既有 assistant 記錄，也不得用時間估計切點。
18. 同一 `turn_id` 至多一筆 `playback` 記錄被採納；第一筆勝出。
19. 已定稿回合的 `turn.cancel` 不得寫入墓碑，也不得產生記錄或事件；判定必須用 `last_finalised[session_id]`，不得用 `active`／`suspended` 的差集。
20. `last_finalised` 每 session 只有一筆，於 `_finalize` 結尾更新；它的大小受 session 數約束，不隨回合數成長。

## ERRORS

| 碼 | 條件 | 使用者看到 |
| --- | --- | --- |
| `ERR-AGT-001` | LLM 不可達 | 「我這邊連不上模型，先這樣。」`reason=error` |
| `ERR-AGT-002` | 串流中斷（已有部分文字） | 保留部分，`reason=error`，標記不完整 |
| `ERR-AGT-003` | 工具全部被拒 | 模型以現有資訊回答，不顯示錯誤 |
| `ERR-AGT-004` | 續答輪數耗盡 | 一句收尾＋現有結論，`reason=budget` |
| `ERR-AGT-005` | context 超預算 | 依步驟 3 順序丟棄，不報錯 |
| `ERR-AGT-006` | 回合佇列積壓 > 5 | 拒絕新回合並回報（避免無限堆積） |

## CONCURRENCY

- 單一事件迴圈；每個 session 一個 worker 協程，狀態只由該 worker 修改。
- `cancel` 可在任何 `await` 期間到達：以 `asyncio.Event` 通知，每個 await 點檢查。
- 任務完成回呼 `jobs.on_finished()` 只做 `asyncio.create_task(begin_report(...))`，實際執行由佇列序列化。
- `close_turn()` 是 `await`，因為它要等該回合的計時器取消完成。

## RESOURCES

- 每回合 context 上限 `context_budget_tokens`（24000）。
- 回合佇列上限 5（`ERR-AGT-006`）。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 同 session 單一活動回合 | 整合（並發兩次 input） | T-AGT-01 |
| 快工具當場續答且無 ack | 整合（FakeClock） | T-AGT-02 |
| 慢工具掛起並以新回合報告 | 整合 | T-AGT-03 |
| `close_turn` 之後 spoken 不再變 | 單元（延遲 ack 計時器） | T-AGT-04 |
| 取消 1 s 內生效 | 整合 | T-AGT-05 |
| 佇列積壓拒絕 | 單元 | T-AGT-06 |
| 環境每回合更新 | 單元 | T-AGT-07 |
| 每回合至多一則記憶 | 單元 | T-AGT-08 |
| 報告與使用者回合不交錯 | 整合 | T-AGT-09 |
| 報告 payload 含來源與未確認 | 單元 | T-AGT-16 |
| spawn 的 JSON 不被原樣塞進 prompt | 單元 | T-AGT-17 |
| 報告回合檢索查詢用 brief | 單元 | T-AGT-18 |
| 同回合多個工具結果全部進 payload | 單元 | T-AGT-19 |
| 缺少來源名稱時附加來源子句、不重複 | 單元 | T-AGT-20 |
| 語音報告 prompt 不含「drop anything」 | 單元 | T-AGT-21 |
| 已定稿回合的插話只寫 `playback`、不進墓碑 | 整合 | T-AGT-28 |
| 下一回合的歷史截到 `heard_chars` 並帶標記 | 單元 | T-AGT-29 |
| 同一回合重複回報只採第一筆 | 單元 | T-AGT-30 |


## 提示詞的選擇方式（2026-11-18）

`core/prompts.py` 放候選提示詞，`scripts/prompt_eval.py` 用真實模型跑六個對話案例並機械評分：符號、句數、字數、是否答到重點。評分規則在 `score()`，有單元測試，所以換提示詞是「跑一次、看表」，不是「感覺一下」。

第一輪結果：四個候選都是 600/600，差別只在語氣。選 `warm_short`：

> You are a calm, competent assistant speaking out loud with one person.
> Answer in the shortest complete way: one sentence, at most two...

理由：它同時滿足「像對話」與「不帶格式」，而且對「怎麼啟動 daemon」這類容易冒出程式碼區塊的問題，仍然只回一句話。

`agent.py` 現在直接引用 `prompts.WARM_SHORT`，提示詞只有一個來源。
