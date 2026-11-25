# MOD-0005 `core/jobs.py`

**用途**：背景任務的建立、執行、預算、取消、journal 與結果交付。工具呼叫與子代理共用此機制，差別在 runner。
**不得做**：不做播報決策（通知 narration）；不直接呼叫工具（經 gateway）；不組 prompt（由 runner 決定）；不直接發 `job.report`（由 `agent` 的 report 回合發）。
**依賴方向**：`config`、`bus`、`gateway`、`llm`（子代理）、`memory`（子逐字稿）。被 `agent` 依賴。
**擁有的狀態**：任務註冊表、每個任務的 `asyncio.Task`、journal 檔。生命週期 = 行程（journal 永久）。
**可見性**：公開模組。

## Runner 介面（唯一的擴充點）

```python
class Runner(Protocol):
    kind: Literal["tool", "subagent"]

    async def run(self, job: Job, ctx: RunContext) -> JobResult: ...
```

`RunContext` 提供：`gateway`、`llm`、`memory`、`cancel` 事件、預算計數器、`progress()` 回呼，以及**權限所需的來源資訊** `origin_session`、`frontend`（由 `create()` 帶入，runner 不得自行捏造）。

- `ToolRunner`：執行一批 `tool_calls`（順序執行，因為同一回合的工具可能有先後依賴）。
- `SubagentRunner`（P1.1，實作在 `core/subagents/`）：跑一次子 session 的 agent loop，回傳結構化摘要。它**不經** `jobs.create()`——父層的 `spawn` 工具呼叫已經是一個 job，再開一層會在併發上限 3 時互相等死。詳見 `subagents.md`。

新增任務類型只實作 `Runner`，不得改狀態機或預算邏輯。

### `JobResult`（runner 的回傳契約）

```python
@dataclass
class JobResult:
    ok: bool
    summary: str                 # 給報告回合與 journal 的結論，≤ reports.max_chars（字元）
    payload: Any = None          # 每個工具呼叫的結果：{call_id,name,ok,bytes,content,structured,error}
    partial: bool = False
```

| 欄位 | 規則 |
| --- | --- |
| `summary` | 由 runner 決定語意。`ToolRunner`：工具結果有 `structured["summary"]` 時用它（例如 `subagent.spawn`），否則用 `content`；超過 `reports.max_chars`（**字元**）才截斷並在尾端標記 `[truncated]`。**不得使用比設定更小的固定常數**：曾以 `content[:400]` 截斷，報告回合因此看不到子代理的證據與保留（ADR-0011） |
| `payload` | 完整結果，供 `agent` 在報告回合重建可讀的任務描述；每筆帶 `structured`（工具提供時）。不受 `summary` 的長度限制，但受 `tools.result_max_bytes` 約束 |
| `partial` | 任一結果不完整、或 runner 自己標記 |

`summary` 與 `payload` 的分工是刻意的：`summary` 是給人看的一句話（也寫進 journal），`payload` 是給 `agent` 解析的結構。任何需要「多個工具結果」的呈現都必須讀 `payload`，不得只讀 `summary`。

單位注意：`reports.max_chars` 以字元計，journal 與 gateway 以位元組計。4096 個中文字約 12 KB，因此 journal 的單檔上限要按位元組重估，不能沿用「<8 KB」。

## PROVIDES

### `create`

```python
async def create(
    self,
    *,
    session_id: str,
    turn_id: str,
    title: str,
    runner: Runner,
    budget: Budget,
    origin_session: str,
    frontend: str,
) -> Job
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 建任務、寫 journal、排入執行 |
| 前條件 | 併發 < `max_concurrent_jobs`，否則 `queued` |
| 後條件 | `job_id` 唯一；狀態 `queued` 或 `running`；`created_at` 已設 |
| 副作用 | journal、`job.update` |

### `wait`

```python
async def wait(self, job_id: str, timeout_ms: int) -> Job | None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 讓 `agent` 在 `ack_threshold_ms` 內等結果；逾時回 `None`（任務續跑） |
| 後條件 | 回傳終態時**在同一段程式碼內**設定 `job.claimed_by_turn = turn_id`，並抑制該任務的 `on_finished`；逾時前一刻完成者，一律以終態回傳（先設 claim 再回傳） |
| 計時 | 由呼叫端給定 |

`wait()` 逾時後必須**再檢查一次**任務狀態：若已在邊界完成，回傳該任務而不是 `None`。否則同一個任務會同時被當成「當場續答」與「稍後報告」。

### `cancel`

```python
async def cancel(self, job_id: str, *, reason: str) -> None
```

1. 設 `cancel` 事件。
2. 若任務在 `waiting_permission`，呼叫 `gateway.cancel_pending_for_job(job_id)`，讓該詢問立即以 `cancelled` 收尾（否則會佔住併發名額直到 120 s 逾時）。
3. 等 runner 於 2 s 內退出；逾時強制取消 `asyncio.Task`。
4. 狀態 `cancelled`，最終報告標明未完成。

### `on_finished`

```python
def on_finished(self, callback: Callable[[Job], Awaitable[None]]) -> None
```

由 `agent` 在啟動時註冊。任務進入終態（`done`／`failed`／`cancelled`／`orphaned`）後，**只對未被 `claimed_by_turn` 認領的任務**呼叫一次。這是 jobs → agent 的唯一反向通道；不 import `agent`。

### `recover`

```python
async def recover(self) -> list[Job]
```

啟動時掃 journal（最近 7 天）：`running`／`queued`／`waiting_permission` → `orphaned`，回傳供合併回報。

## REQUIRES

- `config`：`max_concurrent_jobs`、`subagent.*`、`reports.max_chars`、工具逾時
- `gateway.call()`、`gateway.cancel_pending_for_job()`
- `narration.progress()`、`narration.close_job()`（任務進終態或完成時封住進度播報）
- `llm.stream()`（子代理）
- `memory`：子逐字稿與摘要
- `bus.publish()`

## OWNS

`jobs: dict[str, Job]`、`tasks: dict[str, asyncio.Task]`、`jobs/<job_id>.json`。

## 狀態機

```
queued ──► running ──► done
  │           │  ▲
  │           │  └── waiting_permission
  │           ├──► failed
  │           ├──► cancelled
  │           └──► orphaned（僅由 recover）
  └──────────► cancelled / orphaned
```

`delivered` 是 `done` 之後的獨立旗標，在報告回合**或併入使用者回合**之後設定（ADR-0015）；目前沒有讀者，判準是 `job.report` 或合併回合的 `assistant.end`，不是這個旗標。`frontend` 記下發起任務的前端（`voice`／`cli`）；報告回合用它決定措辭長度，並決定 `spoken_text` 是否等於報告文字；合併回合取使用者那一側的前端。

## INVARIANTS

1. 每個 `job_id` **恰好被回報一次**：一則合併報告，或併入一則使用者回合（ADR-0015）。
2. 狀態只能沿上圖前進；`orphaned` 只能由 `recover` 產生。
3. `waiting_permission` 不計入執行時間，但計入牆鐘時間（供進度播報）。
4. journal 在**每次狀態變化**後寫入並 `fsync`。
5. runner 不得直接 `publish` 給前端，只能回傳結果。
6. 取消後不得再產生工具呼叫（`ToolRunner` 在每個呼叫前檢查 `cancel`）。
7. `on_finished` 對每個**未被認領**的任務恰好呼叫一次，即使任務在 `create` 後立刻失敗。
8. 一個任務只會走「當場續答」或「稍後報告」其中一條路徑，不會兩者都發生。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-JOB-001` | runner 拋出未捕捉例外 | `failed`，記 error，產生失敗報告 |
| `ERR-JOB-002` | 預算耗盡 | `done` 且 `partial=true`，報告說明 |
| `ERR-JOB-003` | journal 寫入失敗 | 記 error，任務繼續但標 `degraded` |
| `ERR-JOB-004` | 併發已滿 | 排隊，不報錯 |
| `ERR-JOB-005` | 取消時 runner 未在 2 s 內退出 | 強制取消 task，記 warn |

## CONCURRENCY

- 事件迴圈；每個任務一個 `asyncio.Task`，併發以 `asyncio.Semaphore` 限制。
- 狀態轉移在同一段無 `await` 的程式碼內完成（單迴圈即原子）。
- `cancel` 與 `on_finished` 可能同時到達：狀態已是終態時 `cancel` 為 no-op。

## RESOURCES

每任務 <100 KB（不含 runner context）；journal 每任務 <24 KB（`summary` 以字元計，4096 中文字約 12 KB，每次狀態變化重寫）。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 狀態機不得跳躍 | 單元 | T-JOB-01 |
| `wait` 逾時任務續跑 | 整合 | T-JOB-02 |
| 一任務恰好被回報一次（獨立報告或併入使用者回合） | 整合（含合併） | T-JOB-03、T-AGT-33、T-AGT-35 |
| 取消 2 s 內停止 | 整合 | T-JOB-04 |
| 取消會收掉等待中的權限詢問 | 整合 | T-JOB-05 |
| journal 重啟後標 orphaned | 整合 | T-JOB-06 |
| 預算耗盡回部分結果 | 單元 | T-JOB-07 |
| 併發上限 | 整合 | T-JOB-08 |
| `on_finished` 恰好一次 | 單元（含立即失敗） | T-JOB-09 |
| `summary` 上限為 `reports.max_chars`，不是 400 | 單元 | T-JOB-13 |
| `payload` 保留每一筆工具結果與 `structured` | 單元 | T-JOB-14 |
