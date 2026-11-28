# MOD-0003 `core/agent.py`

**用途**：系統的心臟。擁有回合狀態機、agent loop、context 組裝、回合佇列、待回報任務的合併、`spoken_text` 定稿、記憶寫入時機、預算的套用與壓縮的排程。
**不得做**：不做權限決策（gateway）；不決定何時播報（narration 政策）；不直接觸碰 MCP 或檔案；不裁剪工具結果（gateway）；不實作 token 估算、不寫摘要（MOD-0015）。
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
                   │  結果回饋模型                         ack 播報（ADR-0018）
                   │  續答（回到 THINKING）               turn.end(reason=suspended)
                   │                                      → SUSPENDED → IDLE
                   │                                           │
                   │                                    任務完成 → begin_report
                   │                                           │
                   └───────────────────────────────────────────┘

P2 才進入：LISTENING、SPEAKING。

`LISTENING` 由核心之外觀測（ADR-0015）：前端以 `input.state{capturing:true}` 告知，核心只把它當成「不要把報告回合排進來」的閘門，不改回合狀態、不影響 `turn.start`。所以圖上不畫成狀態，畫成 `SUSPENDED` 旁的一個條件：任務完成 → 若 `capturing` 則留在 `pending_reports`，否則排 `report` 回合。
```

關鍵：**每個工具呼叫都是任務**（`runner=ToolRunner`）。沒有「先判斷快慢再決定要不要背景執行」這種不可能實作的規則。快慢由 `ack_threshold_ms` 的等待結果決定：在門檻內完成就當場續答，超過就把回合掛起；**本回合尚未產生顯示文字時**留下一句確認語（ADR-0018），任務在背景跑完後以新回合報告。

確認語的守門在 `agent`，不在 `narration`：判定點是 `jobs.wait()` 逾時的那一刻，此時 `"".join(context.display).strip()` 就是本回合已經講給使用者聽的全部。非空就不呼叫 `acknowledge()`——模型自己講了「我幫你查一下」，使用者不是安靜的，再補一句就是重複。基準是整回合，不是單一輪：第一輪的預告同樣涵蓋第二輪的工具。

**查資料走子代理，不留在回合裡**。需要查證的事情（地址、營業時間、價格、天氣、新聞、任何當下的事實）由模型呼叫 `subagent.spawn`，並在 `tools` 指定 `web.search`／`web.fetch`。子代理有自己的 context，能在內部完成「先搜尋、再抓頁」的多輪流程。父層把它當普通工具呼叫：等滿 `ack_threshold_ms` 仍未完成 → 本回合尚未出聲時播一句確認語 → **掛起回合**。使用者可以立刻繼續講話，子代理跑完後以 `report` 回合回報摘要（MOD-0013、MOD-0014）。

**`[tools] inline` 是逃生門，預設關閉**。名稱符合樣式的工具不掛起回合：等滿 `ack_threshold_ms` 仍未完成 → 本回合尚未出聲時 `narration.acknowledge()` 播一句 → **繼續等**，最多 `tools.inline_timeout_ms` → 結果以 `role=tool` 附回、回合續答，`reason` 維持 `complete`。只適合確定短、且必須在同一回合內拿到結果的工具；聲音前端留空，因為等待期間使用者對著一個不會回應的麥克風說話。等待期間 `context.cancel` 到達即 `jobs.cancel(job_id)` 並以 `reason=interrupted` 結束。

## 回合種類

| 種類 | 觸發 | 輸入訊息 |
| --- | --- | --- |
| `user` | `input.text` | 使用者原話；若同 session 有待回報任務（`pending_reports` 非空），同一回合附上結構化 `task_result` |
| `report` | 任務完成／失敗／取消／orphaned，且使用者沒有在說話 | 結構化 `task_result`（不是使用者訊息） |

`report` 回合沿用產生任務的前端（`Job.frontend`）：聲音任務的報告加一段「一兩句、保留來源與未確認項目」的限制（不是「drop anything the user does not need to hear」），並把顯示文字寫入 `spoken_text`。少了這一條，聲音任務的報告在 session 裡是「什麼都沒講」。

兩者都走同一條流程，差別只在起始訊息與最終事件的 `type`（`assistant.end` vs `job.report`）。**合併的 `user` 回合不發 `job.report`**：它的結果已經在 `assistant.delta`／`assistant.end` 裡（IF-0002、ADR-0015）。

## PROVIDES

### `handle_input`

```python
async def handle_input(self, *, text: str, source: Literal["cli", "voice"], session_id: str) -> str
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 排入一個 `user` 回合，回傳 `turn_id` |
| 後條件 | 若該 session 已有活動回合，排隊；`turn_id` 在排入時即配置 |
| 合併 | 若該 session 的 `pending_reports` 非空，把其中的 `job_id` 收養進本回合（`TurnRequest.job_ids`），並清空該清單與其等待；該回合取代原本的 `report` 回合（ADR-0015）。收養必須在排入成功之後才生效：佇列已滿（`ERR-AGT-006`）時任務留在 `pending_reports`，不得被丟棄 |
| 排入結果 | 內部 `_enqueue()` 回 `bool`；`handle_input()` 仍回 `turn_id`（既有 ack 契約不變），因此回傳值**不代表**已排入佇列——被拒時另發 `ERR-AGT-006`。合併與回滾都靠這個回傳值 |
| 回傳 | `turn_id`（不等回合完成） |

### `note_input_state`

```python
def note_input_state(self, *, session_id: str, capturing: bool) -> None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 記錄使用者是否正在說話，作為報告回合的閘門（ADR-0015） |
| 參數 | `capturing`：`true`＝已開始擷取語句、尚未定稿 |
| 後條件 | 只記布林值；由 `true → false` 時喚醒該 session 等待中的合併計時器。重複值為 no-op；不產生事件、不寫記錄 |
| 呼叫者 | `daemon` 在收到 `input.state` 時；連線關閉時以 `capturing=false` 呼叫一次 |
| 上下文 | 同步、非阻塞、可從事件迴圈直接呼叫 |
| 計時 | <1 ms |

擷取狀態屬於連線綁定的 session。`session.new` 之後必須重設為 `false`，否則新 session 的第一份報告會被上一個 session 的閘門扣住。同一 session 只允許一條主控連線（`protocols.md` §1），所以不會有兩條連線競爭同一個布林值；真的出現時以最後寫入者為準，代價只是一份報告被延後，不會遺失。

### `job_finished`

```python
async def job_finished(self, job: Job) -> None
```

由 `jobs.on_finished` 呼叫（已被 `wait()` 認領的任務不會走到這裡）。累積到 `pending_reports`，待 `report_coalesce_ms` 到期後排入**一個** `report` 回合。

| 欄位 | 內容 |
| --- | --- |
| 前條件 | 任務已進終態且未被 `wait()` 認領 |
| 後條件 | 該 `job_id` 恰好進入一個待回報清單；合併計時器重設，但等待上限的起算點（`report_hold_since`）不重設 |
| 閘門 | 計時器到期時若 `capturing=true`，**不**排回合：等 `note_input_state(false)` 或 `report_hold_max_ms` 到期。等待期間新完成的任務併入同一份清單 |
| 再檢查 | worker 取到 `report` 回合、尚未呼叫模型之前再檢查一次 `capturing`：成立就把 `job_ids` 放回清單並重新等，避免「排隊時沒在說話、開始時在說話」。批次已等滿 `report_hold_max_ms`（`TurnRequest.hold_expired`）時不再攔：上限的意義就是到此為止 |
| 無前端 | 報告仍寫入 session，並由 `narration.deliver_later()` 進 outbox（沿用既有路徑，不受閘門影響） |

`report_hold_max_ms` 到期是**降級**，不是失敗：照常排 `report` 回合，由前端的播放閘門保證它不會在說話中出聲（REQ-NARR-006）。結果永遠不會因為等不到「講完」而消失。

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

1. **取佇列**：每個 session 一個 `asyncio.Queue`，單一 worker 協程序列化執行。**同一 session 同時只有一個活動回合**（INV-1）。回合開始時先 `compression.preempt(session_id)`：讓模型伺服器先服務使用者，摘要稍後再試（ADR-0022）。
2. **組 context**：system prompt → 環境注入 → 永久記憶（`preference`／`routing` 全量）→ 檢索片段（`memory.search_for_turn()`，每行 `[label · ts · doc_id] snippet`，不含 `report`）→ 進行中任務提示（本 session 仍有任務未完成時，一行「查詢進行中，不要重複啟動」）→ 合併指示（僅合併回合）→ `memory.load_recent_turns(since_seq=summary.covers[1]+1)` 的近期對話（不含本回合的 `user_seq`）→ 起始訊息（`user` 或 `task_result`）。沒有「查詢進行中」這一行，使用者問「查到了嗎」時模型看不到任務還在跑，會再開一次查詢，使用者連聽兩句確認語卻等不到答案。

   **合併回合的形狀（ADR-0015）**。`kind=user` 且 `job_ids` 非空時，在**近期對話與使用者訊息之間**插入一則 `system`：指示與 `_report_payload()` 的輸出放在同一則訊息裡。

   - 位置與獨立報告回合相同（報告回合也是「歷史之後、起始訊息之前」一則 `system`），所以 provider 路徑只有一條，沒有「使用者訊息之後再補 system」的問題。
   - 措辭：`A background lookup finished a moment ago. Answer the user's message first, then give its outcome in one or two short sentences: the conclusion, the source name, and any unconfirmed item. Do not repeat what the answer already said.`
   - **合併回合取代、不疊加語音指令。** 既有的聲音回合指令含「Say what matters, not how you found it」（`agent.py:310-321`），與「保留來源名稱」直接衝突。`job_ids` 非空的聲音回合只送合併指示（它已含「一兩句」與「來源／未確認」），不得同時送出泛用那句——否則模型會挑對它較省事的那一句，來源就靠機械子句硬補（INV-16）。
   - `request.text` 保持原話：它是要寫進 `user` 記錄與 `_retrieve()` 查詢的字串，不得把報告區塊塞進去。
   - **檢索查詢不變**：合併回合用使用者的話查，不是用報告的 `brief`。查詢跟著問題走，否則「查到了嗎」檢索不到任何東西（INV-14）。
   - 回合的 `source` 取**使用者**這一側（`voice`／`cli`），不是 `job.frontend`：文字回合不朗讀，聲音回合朗讀，合併不改變這件事。

   **近期對話帶播放切點**。`load_recent_turns()` 回傳每則的 `narration_text`、`display_text`、`interrupted` 與 `heard_chars`。若某則 assistant 回合有 `playback` 記錄且 `heard_chars < len(display_text)`，回饋給模型的內容是 `narration_text + display_text[:heard_chars]`，並附一行標記（語言依 `_looks_english(display_text)`）：

   - 中文：`[這一回合你在第 <N> 字之後被切斷，使用者沒有聽到後面的內容。]`
   - 英文：`[This answer was cut off after character <N>; the user did not hear the rest.]`

   沒有 `playback` 記錄時維持 `spoken_text or display_text`。標記只加在 content 裡，不寫回檔案；被截掉的字串不再重述，否則等於讓模型看到它沒講過的話。
3. **預算**：**每一次 `llm.stream()` 之前**都估算（不是只在組 context 時做一次）：≥ 0.80 × `limit` 排背景壓縮，只有 ≥ `limit` 才精簡（ADR-0022）。工具續答之後回到這一步，不是直接回串流。
   - 估算：`compression.estimate_messages(messages, tools)`，`PromptBudget(limit=context_budget_tokens - completion_reserve_tokens, ratio=provider 校正值)`；`effective = estimate × ratio`，`ratio` 只讓估算變保守。工具 schema 必須計入。工具續答是最大來源（8 輪 × 24 KB），所以續答前必須再算一次。
   - 壓縮：`compression.schedule(session_id, fixed_tokens=…)`；`fixed_tokens` 是 pin 單位（不含保留區歷史）加工具 schema 的估算，因為 MOD-0015 看不到那些內容。**範圍由 MOD-0015 的 `choose_span()` 在執行時自己算**（`start_seq` = 上一份摘要的尾端 +1，保留 `min_recent_turns`（8）組、上限 `max_compress_tokens`），`agent` 不傳 seq。**排程不阻塞**：這一回合照常送出。
   - 換入：被某份 `summary` 的 `covers` 涵蓋的記錄不進歷史（`load_recent_turns(since_seq=summary.covers[1]+1)`）；摘要以 `system` 插在歷史之前，內容是「你自己先前的摘要，未經查證」＋文字，前面標 `[earlier turns omitted]`。**只在回合邊界換入**，工具續答之間不換。
   - 歷史不得重複：本回合的 `user` 記錄在 `_build_messages` 之前就寫入，同一段文字又作為最後一則訊息附上；歷史必須排除本回合的 `user_seq`，否則壓縮的群組邊界會是半開的。
   - 安全網：`effective ≥ limit`（壓縮還沒好、或失敗）→ `compression.fit()` 依序 shrink 舊工具結果的 `content`（保留最新一輪）→ drop 檢索片段 → drop 保留區之外的舊歷史。保留區（`min_recent_turns`）本身永不丟；工具組只縮不刪，否則 `role=tool` 會失去它的 `assistant(tool_calls)`。精簡完仍超 → 送出並記 `ERR-AGT-005`。
   - `memory` 不做裁切（避免雙重裁切規則）；`context_budget_tokens` 只由本步驟消費。
4. **串流**：`llm.stream(messages, tools)`。
5. **工具事件**：`ToolCalls` → `jobs.create(runner=ToolRunner(...), origin_session=..., frontend=...)` → `await jobs.wait(job_id, ack_threshold_ms)`。
   - **回傳終態** → 標記 `claimed_by_turn`（在同一次呼叫內完成，避免與 `on_finished` 競態）→ 結果以 `role=tool` 附回 → **回到步驟 3**（重新估算；這是最大的一塊成長）。
   - **回傳 `None`（逾時）** → 若本回合尚未產生顯示文字（`"".join(context.display).strip()` 為空）呼叫 `narration.acknowledge(turn_id, job)`，否則跳過（ADR-0018）→ **仍走步驟 6、7、8**，`reason="suspended"` → 狀態 `SUSPENDED` → 回到 IDLE。任務續跑。
   - **工具名稱符合 `tools.inline`（fnmatch 樣式，預設空）** → 超過 `ack_threshold_ms` 且本回合尚未出聲時 `narration.acknowledge()` 播一次，但**不掛起**：以 `tools.inline_timeout_ms` 再等一次，等到即續答（`claimed_by_turn` 照舊），等不到才依上一條掛起。inline 只改變「等多久」，不改變任務、稽核與播報的既有規則。
6. **定稿**：`spoken_text = await narration.close_turn(turn_id)`。這一步會**先送出該回合仍在佇列中的句子（不丟棄）**，再封閉計時器與入口，回傳最終字串。
7. **寫入**：`memory.append_turn()`（含 `display_text`、`spoken_text`、`reason`、`interrupted`、`tool_calls`）→ 索引 → 由模型決定是否 `write_memory`（每回合至多一則）。**掛起的回合照樣寫入**：使用者的問句與已播出的確認語（或模型的預告句）都在裡面，否則報告回合同不到它在報告什麼。
8. **收尾**：`assistant.end` → `turn.end(reason)`。`report` 回合額外發 `job.report`；若此時無前端連線或處於 `quiet_hours`，再呼叫 `narration.deliver_later(job_ids, text)`。帶 `job_ids` 的回合要沿用同一段收尾（`job.report` 只給 `report` 回合；`delivered` 兩者都要），因此把它抽成一個 `_close_reports(request, text, *, announce: bool)`：`_run_report()` 的既有行為不變，`_run_turn()` 在 `_finalize()` 之後對 `job_ids` 非空且 `reason != "suspended"` 的回合呼叫它。**合併回合永遠不寫 outbox**：報告內容已經在使用者的答案裡，而答案已寫進 session；再寫一筆 outbox 會在下次啟動時重講一次。outbox 只服務「沒有聽眾的獨立報告回合」。`_finalize()` 的回傳值也必須在這種回合回 `display_text`（不是 `spoken`），否則文字前端的答案是空的。

順序的理由：第 6 步必須在第 7 步之前，否則定稿後仍可能有 ack 計時器觸發，寫入的 `spoken_text` 就與使用者看到的不一致（ADR-0007 要防的正是這件事）。

## 報告合併

`jobs.on_finished` 對每個未被認領的任務各觸發一次。`agent.job_finished` 收到後**不立刻**排入回合，而是記入 `pending_reports` 並啟動 `report_coalesce_ms` 計時器（測試以縮小的設定值驅動）；計時器到期後把累積的 `job_ids` 一次排成**一個** report 回合。合併的擁有者是 `agent`，不是 `narration`（後者只管句子順序）。

**閘門與收養（ADR-0015）**。閘門是「使用者是否正在擷取語句」，由 `note_input_state()` 設定，只在兩處檢查：

| 檢查點 | 條件成立時 |
| --- | --- |
| 合併計時器到期 | 不排回合，`job_ids` 留在清單；等釋放事件或 `report_hold_max_ms` 到期。每個計時器只對它甦醒時看到的那一批負責：等待期間被收養或被新批次取代就結束，不得拿新批次套用已經過期的上限 |
| worker 取到 `report` 回合、呼叫模型之前（僅限批次尚未等滿上限） | 把 `job_ids` 放回清單前端（保序）、重新啟動等待，回合直接結束且不寫記錄（同 `cancelled_queued` 的處理） |

實作成一個 `asyncio.Event`：**set＝可以講（沒有在擷取）**。不用「bool ＋ Event」兩個物件，兩者會漂移；沒有這個 session 的項目就視為 set（`cli`、以及從未送 `input.state` 的前端）。等待上限從**這批第一筆任務完成**起算（`report_hold_since`），不是從上一次合併計時器重設起算——否則連續完成的任務會把上限一直往後推。

收養發生在 `handle_input()`，而且是**無條件**的：`pending_reports[session]` 非空就整批併入該 `user` 回合，`cli` 與 `voice` 一樣。`capturing` 只決定「報告回合能不能開始」，不決定「要不要合併」。因為前端保證 `input.text` 先於 `capturing=false`，計時器在收養當下仍在等，不會出現「報告回合先排進去」；但佇列已滿時收養不生效。

**回滾規則（同一份清單只有一個取用者）**。`_take_pending(session)` 是唯一會把批次取走的地方（取消計時器、清掉 `report_hold_since`、`pop` 清單）。任何「取走之後沒有回報成功」的路徑都必須把批次放回清單前端並重設計時器：

| 路徑 | 條件 | 結果 |
| --- | --- | --- |
| 佇列已滿 `ERR-AGT-006`（合併回合或獨立 `report` 回合） | `_enqueue()` 回 `False` | 使用者回合照舊被拒；批次放回清單，稍後重試 |
| 合併回合在產生任何文字前被取消 | `reason=interrupted` 且 `display_text` 空白 | 批次放回清單 |
| 合併回合以 `reason=error` 結束 | 模型不可達（即使有 fallback 句） | 批次放回清單：那句錯誤訊息不是答案 |
| 合併回合自己掛起（`reason=suspended`） | 回合內的工具超過 `ack_threshold_ms` | 批次放回清單，**不**設 `delivered`、不進 outbox：掛起回合只留下確認語或先前串流的文字，報告根本沒被說出來 |
| 排隊中的合併回合被 `turn.cancel` | worker 取到墓碑 | 批次放回清單 |
| 回合沒有完成收尾 | `_build_messages()`、`close_turn()` 或 `append_turn()` 拋錯（`settled` 仍為假） | worker 的 `except` 把批次放回清單，再發 `ERR-AGT-001` |

`reason=budget` 與「已有部分文字的 `interrupted`」**不**回滾：模型已經看過報告區塊，回滾會讓下一回合重講一次使用者可能已聽到的內容。`suspended` 例外，因為確定沒說：掛起路徑的 `display_text` 通常為空，或只有模型自己的預告句。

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

**不設全域長度上限、不丟棄任務段落。** 每段已被 `reports.max_chars` 與 footer 上限約束；同一報告最多合併 `max_concurrent_jobs`（3）個任務，最壞情況約 3 × (`max_chars` ＋ 來源行) ≈ 15 KB，仍在 `context_budget_tokens` 之內。整段丟棄會違反「每個 `job_id` 恰好被回報一次」（MOD-0005 不變量 1），因此不採用。

快速路徑（工具在 `ack_threshold_ms` 內完成）用**同一個 renderer** 產生 `role=tool` 的內容；模型永遠看不到原始 JSON（REQ-SUB-011）。

報告回合寫入 session 時，把 payload 裡出現的 `report_id` 記進該筆 assistant 記錄的 `report_ids`（資料模型 §2）。這是「你是在哪裡看到的」在下一回合可追的依據：該 session 文件在索引裡的 `refs` 由它產生。**合併的 `user` 回合用同一個規則**：收下批次時寫 `report_ids`，並在 `reason=complete` 時套用來源子句（`_finalize()` 的條件從 `kind == "report"` 改為「本回合收下了一批任務」）。這兩個條件若留在 `kind == "report"` 上，合併路徑就會同時失去引註與索引 refs——而它正是最常被使用的那條路。

**`report_ids` 必須跟著回報的結果走，不是跟著 `job_ids` 走。** 批次被回滾的回合（`suspended`、`error`、無文字的 `interrupted`）不得寫 `report_ids`，否則索引會宣稱一則從未發生的回報；判準與 `_close_reports()` 是否收下這個批次相同。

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

**合併回合的已知代價**：模型可能完全沒理會報告（只答了問題），機械底線仍會把來源子句接在後面。這是刻意選的：寧可多一句「依子代理所述，來源：…」，也不要讓合併路徑——最常走的那條——悄悄失去引註。要消除它得先有「回覆是否真的用了報告」的判定，而那個判定本身就是模型。

這三條加底線是為了修一個實際故障：子代理的摘要明講「降雨機率與日夜分段是推估」，但報告只講了結論（ADR-0011）。

## 系統提示要點（程式常數，不進設定檔）

- 你是使用者的個人助理，不是客服。直接、簡短、不寒暄。
- 不描述工具、參數、檔案路徑，除非使用者要求細節。
- 不要預告工具呼叫（「我查一下」「我看看」這類話由機制講）；需要查就直接呼叫，回答時講結果。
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
| `compression.estimate_messages()` / `fit()` / `schedule()` / `preempt()` | 預算、安全網、背景壓縮（MOD-0015） |
| `bus.publish()` | 事件 |

## OWNS

`queues: dict[session_id, asyncio.Queue]`、`active: dict[session_id, TurnContext]`、`queued: dict[session_id, set[turn_id]]`（本 session 已排入但尚未開始的回合，墓碑只對它生效）、`suspended: dict[turn_id, job_id]`、`cancelled_queued: set[turn_id]`（墓碑）、`last_finalised: dict[session_id, turn_id]`（每 session 最近一個定稿回合，用來分辨「已定稿」與「排隊中」；`suspended` 的回合不寫入）、`pending_reports: dict[session_id, list[job_id]]` 與其合併計時器、`capturing: dict[session_id, bool]` 與等待釋放的喚醒事件（ADR-0015）。

## INVARIANTS

1. 一個 session 同時只有一個活動回合；所有進入點（`handle_input`、`_flush_reports` 排入的報告回合）都經佇列。
2. `turn.start` 與 `turn.end` 必成對；`assistant.end` 與 `turn.start` 同屬一回合。
3. `spoken_text` 在 `close_turn()` 之後不再變動；`close_turn()` 會先送出該回合已入佇列的句子，再封閉。
4. 同回合內提供給模型的工具集不變。
5. 工具續答輪數 ≤ `max_tool_rounds`（預設 8），超過以現有資訊作答，`reason=budget`。
6. 每回合最多一則永久記憶。
7. 環境注入每回合重新計算，不跨回合快取。
8. `SUSPENDED` 的回合不再接收事件；其任務的後續結果只能經 `report` 回合，或併入下一個 `user` 回合出現。`suspended` 表保留 `turn_id → job_id` 直到任務進終態，供取消使用。
9. 掛起的回合照樣寫入 session 記錄（含 `reason=suspended`）。
10. 只有 worker 協程可修改 `TurnContext`；外部入口只放墓碑或排入佇列。取消一個尚未開始的回合 = 加入 `cancelled_queued`，worker 取到後直接丟棄且不寫記錄。
11. `tools.inline` 預設為空。符合樣式的工具仍建立任務、仍寫稽核、仍受 `max_tool_rounds` 限制；在 `tools.inline_timeout_ms` 內完成時，結果必須在**同一回合**回饋模型，不走 `SUSPENDED` 路徑。逾時後才依一般規則掛起。查資料不得列入 inline：掛起回合是讓使用者能繼續說話的機制。
12. 報告回合與合併回合的 payload 必含每個工具結果；不得只取第一個，也不得把 `subagent.spawn` 的 JSON 原樣塞進 prompt。
13. 自動檢索只經 `memory.search_for_turn()`；`agent` 不傳 `kinds`，也不自行判斷證據等級。
14. 報告回合的檢索查詢不得是工具名（`job.title`）；沒有報告記錄時才退回 `job.title`。合併的 `user` 回合用使用者原話查，不得改用報告的 `brief`。
15. 報告帶 `sources` 而回覆未提及任何來源名稱時，來源子句必附加；不得靠模型自願（REQ-SUB-013）。合併的 `user` 回合同樣適用。
16. 語音報告回合與合併回合不得同時送出泛用的「not how you found it」／「drop anything the user does not need to hear」與「保留來源、說明未確認」這兩組規則；後者取代前者，不疊加。
17. 播放切點只經 `note_playback()` 寫入 `playback` 記錄；`agent` 不得改寫既有 assistant 記錄，也不得用時間估計切點。
18. 同一 `turn_id` 至多一筆 `playback` 記錄被採納；第一筆勝出。
19. 已定稿回合的 `turn.cancel` 不得寫入墓碑，也不得產生記錄或事件；判定必須用 `last_finalised[session_id]`，不得用 `active`／`suspended` 的差集。
20. `last_finalised` 每 session 只有一筆，於 `_finalize` 結尾更新；它的大小受 session 數約束，不隨回合數成長。
21. `capturing=true` 時不產生新的 `report` 回合。唯二的例外是 `report_hold_max_ms` 到期與連線中斷；兩者都只是「放棄合併」，此時由前端閘門保證它仍不會在說話中出聲。
22. 每個未被 `wait()` 認領的 `job_id` 恰好被回報一次：出現在一則 `job.report` 的 `job_ids`，或一則帶 `job_ids` 的合併回合（它發 `assistant.end`）。`report_ids` 只涵蓋有報告記錄（`subagent.spawn`）的任務，其他工具沒有這個 id——「恰好一次」的判準是事件，不是 `report_ids`。取走批次之後沒有回報成功的路徑（佇列已滿、`interrupted` 且無文字、`error`、`suspended`、排隊中被取消）必須把批次放回清單，不得兩邊都沒有。
23. `report_ids`、來源子句、`job.delivered` 的條件是「本回合實際收下這批任務」，不是 `kind == "report"`，也不是單看 `job_ids` 非空：被回滾的回合一個都不能寫。
24. `capturing` 只由 `note_input_state()` 寫入，只決定報告回合是否開始；不得延後或改寫已排入的回合、不得影響 `narration` 的句子順序、不得讓 `close_turn()` 之後仍有句子出現。
25. 合併回合的報告區塊是使用者訊息**之前**的一則 `system`（與獨立報告回合同一個位置），`request.text` 保持原話，模型看到的 `_report_payload()` 輸出與獨立報告回合逐字相同。
26. 每一份送到 provider 的請求都先估過（含工具 schema），**包括工具續答前的那幾次**。`effective < 0.80 × limit` 才什麼都不做；≥ 0.80 × limit 只排壓縮；≥ `limit` 才走安全網。安全網依序 shrink 工具內容、drop 檢索、drop 保留區之外的歷史；保留區與工具組永不整組刪除。
27. 摘要只在回合邊界換入。換入前後，保留區（最近 `min_recent_turns` 組）的訊息必須逐位元組相同；工具續答之間不得換入。
28. 壓縮永遠不阻擋回合：`schedule()` 不 await；回合開始時 `preempt(session_id)`，只取消同一個 session 的請求。壓縮失敗不改變回合的 `reason`。
29. 永久記憶只經 `write_memory` 新增，且由程式在 gate 通過後呼叫。壓縮與任何背景路徑都不得改寫既有記憶檔（`update`／`merge`／`forget` 不在本版）。

## ERRORS

| 碼 | 條件 | 使用者看到 |
| --- | --- | --- |
| `ERR-AGT-001` | LLM 不可達 | 「我這邊連不上模型，先這樣。」`reason=error` |
| `ERR-AGT-002` | 串流中斷（已有部分文字） | 保留部分，`reason=error`，標記不完整 |
| `ERR-AGT-003` | 工具全部被拒 | 模型以現有資訊回答，不顯示錯誤 |
| `ERR-AGT-004` | 續答輪數耗盡 | 一句收尾＋現有結論，`reason=budget` |
| `ERR-AGT-005` | 安全網精簡後仍超預算 | 無（log error；照常送出） |
| `ERR-AGT-006` | 回合佇列積壓 > 5 | 拒絕新回合並回報（避免無限堆積） |

## CONCURRENCY

- 單一事件迴圈；每個 session 一個 worker 協程，狀態只由該 worker 修改。
- `cancel` 可在任何 `await` 期間到達：以 `asyncio.Event` 通知，每個 await 點檢查。
- 任務完成回呼 `jobs.on_finished()` 只做 `asyncio.create_task(begin_report(...))`，實際執行由佇列序列化。
- `close_turn()` 是 `await`，因為它要等該回合的計時器取消完成。

## RESOURCES

- 每回合 prompt 上限 `limit = context_budget_tokens − llm.completion_reserve_tokens`（預設 24000 − 1024）；0.80 × `limit` 排壓縮、0.65 × `limit` 為壓縮目標、≥ `limit` 進安全網（ADR-0022）。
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
| 擷取期間完成的任務不排 `report` 回合 | 單元 | T-AGT-32 |
| 下一則 `input.text` 收養並合併為一則回覆（無 `job.report`） | 整合 | T-AGT-33 |
| 佇列已滿時收養回滾，任務仍在清單 | 單元 | T-AGT-34 |
| 合併回合在產生文字前被取消 → 任務回到清單 | 單元 | T-AGT-35 |
| 合併回合 `reason=error` → 任務回到清單（fallback 不算回報） | 單元 | T-AGT-36 |
| 合併回合自己掛起 → 任務回到清單，且不設 `delivered`、不寫 outbox | 單元 | T-AGT-37 |
| `report_hold_max_ms` 到期 → 獨立報告回合 | 整合 | T-AGT-38 |
| 釋放後沒有 `input.text` → 獨立報告回合 | 整合 | T-AGT-39 |
| worker 呼叫模型前再檢查擷取狀態 | 單元 | T-AGT-40 |
| 合併回合的來源子句與 `report_ids` 只在實際收下批次時寫入（回滾的回合不寫） | 單元 | T-AGT-41 |
| 文字回合合併後 `spoken_text` 不含答案 | 單元 | T-AGT-42 |
| 排隊中的合併回合被取消 → 任務回到清單 | 單元 | T-AGT-43 |
| 80% 觸發、65% 目標、最短前綴 | 單元（注入 `PromptBudget`） | T-CTX-03、T-CTX-04 |
| 摘要只覆蓋保留區之外 | 單元 | T-CTX-05、T-CTX-06 |
| 摘要只在回合邊界換入、尾巴不變 | 整合 | T-CTX-07、T-CTX-08 |
| 安全網先縮工具內容、工具組不成孤兒 | 單元 | T-CTX-16、T-CTX-17 |


## 提示詞的選擇方式（2026-11-18）

`core/prompts.py` 放候選提示詞，`scripts/prompt_eval.py` 用真實模型跑六個對話案例並機械評分：符號、句數、字數、是否答到重點。評分規則在 `score()`，有單元測試，所以換提示詞是「跑一次、看表」，不是「感覺一下」。

第一輪結果：四個候選都是 600/600，差別只在語氣。選 `warm_short`：

> You are a calm, competent assistant speaking out loud with one person.
> Answer in the shortest complete way: one sentence, at most two...

理由：它同時滿足「像對話」與「不帶格式」，而且對「怎麼啟動 daemon」這類容易冒出程式碼區塊的問題，仍然只回一句話。

`agent.py` 現在直接引用 `prompts.WARM_SHORT`，提示詞只有一個來源。
