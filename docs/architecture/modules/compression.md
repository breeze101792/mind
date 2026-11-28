# MOD-0015 `core/compression.py`

**用途**：估算 prompt 的 token 成本；選出要被壓縮的區段；在背景把最舊的一段對話壓成摘要；提供超預算時的精簡（安全網）。
**不得做**：不決定哪些段落進 prompt（那是 `agent` 的回合語意）；不直接讀寫 session 檔（經 `memory`）；不產生使用者可見的事件或報告回合；不改寫既有回合記錄；不裁剪工具的單次結果（gateway 的上限）。
**依賴方向**：`config`、`llm`、`memory`。被 `agent` 與 `subagents` 依賴；生命週期由 `daemon` 啟停。
**擁有的狀態**：每個 session 的壓縮 task、失敗次數（以 `start_seq` 為鍵）。生命週期 = 行程（摘要本身在 session 檔）。
**可見性**：公開模組。

## 為什麼是獨立模組

兩個消費者：`agent` 與 `subagents` 的 agent loop 都要估算與安全網。若放在 `agent`，`subagents` 就得 import `agent`，依賴方向明文禁止（`overview.md:75`）。`memory` 也不能收：它的契約是「不裁剪 prompt」（`modules/memory.md:4`）。裁切與估算只能有一份實作。

## PROVIDES

### `estimate_tokens`

```python
def estimate_tokens(text: str) -> int
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 估算一段文字的 prompt token 數 |
| 回傳 | `ceil(cjk / 1.84 + other / 4.49)`；非負整數 |
| 後條件 | 空字串回 0；同一輸入恆定 |
| 上下文 | 純函式，同步，無 I/O |

常數來自實測（2026-11-28，`deepseek-v4.1-flash:cloud`）：54,029 ASCII 字元 → 12,038 tokens；2,166 中文字 → 1,176 tokens。換模型要重跑 `tests/test_compression.py::test_measured_ratios`。

### `estimate_messages`

```python
def estimate_messages(messages: Sequence[Message], tools: Sequence[ToolSpec] = ()) -> int
```

每則訊息 `estimate_tokens(content) + 4`，加上工具 schema 的 `estimate_tokens(json.dumps(...))`。工具 schema 每次都送，三個 server 可達 1–2k tokens，漏算就等於少算一整輪工具結果。

### `PromptBudget`

```python
@dataclass(frozen=True)
class PromptBudget:
    limit: int          # context_budget_tokens - completion_reserve_tokens
    trigger: int        # compress_at × limit
    target: int         # resume_below × limit
    ratio: float = 1.0  # provider 校正；只讓估算變保守，不放大 limit

    @classmethod
    def from_config(cls, cfg: Config, ratio: float = 1.0) -> "PromptBudget": ...
```

`effective(estimate) = int(estimate * ratio)`。`ratio` 由 `agent` 每回合傳入；本模組不持有可變狀態，測試才能固定。`limit`／`trigger`／`target` 的算法只在這裡寫一次，其他文件引用它。

### `choose_span`

```python
@dataclass(frozen=True)
class Span:
    raw: tuple[int, int]        # start_seq, end_seq（含）
    merge: str                  # 上一份摘要的文字；沒有則 ""
    covers: tuple[int, int]     # 新摘要要寫的範圍
    predicted: int              # 壓完之後的估算值

def choose_span(
    turns: Sequence[TurnView], summary: Summary | None,
    fixed_tokens: int, budget: PromptBudget, *,
    min_recent_turns: int, min_compress_turns: int, max_compress_tokens: int,
) -> Span | None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 決定要被摘要的區段與預測結果 |
| 參數 | `turns`：帶 `seq` 的近期檢視，**已排除本回合**；`summary`：最新一份（可為 `None`）；`fixed_tokens`：system＋記憶＋檢索＋報告＋工具 schema 的估算 |
| 回傳 | 最短前綴、最長 `max_compress_tokens`；無合法前綴時 `None` |
| 規則 | `start_seq = summary.covers[1] + 1`（否則 1）；`end_seq` 只能落在群組邊界，且必須在最新 `min_recent_turns` 組之前；`predicted = fixed_tokens + tokens(未被覆蓋的歷史) − tokens(raw) + tokens(merge) + summary_max_tokens + marker` |
| 邊界情況 | 固定開銷超過 `target` 時取保留區之外的最大前綴；不足 `min_compress_turns` 回 `None` |
| 上下文 | 純函式；`agent` 用來判斷要不要排程，`Compressor` 在寫入前再算一次 |

**在寫入前重算**是必要的：排程到完成之間可能又多了幾回合，用舊的 `end_seq` 會把新對話壓進摘要。

### `heard_text` / `span_as_heard`

```python
def heard_text(record: dict) -> str
def span_as_heard(records: Sequence[dict]) -> list[str]
```

`heard_text()` 是「使用者實際聽到的 assistant 內容」的唯一實作：有 `playback` 記錄時 `narration_text + display_text[:heard_chars]` 加切斷標記，否則 `spoken_text or display_text`。`agent._history_messages()` 與壓縮都呼叫它，不得有第二份規則。

`span_as_heard()` 回傳逐則 `"User: …"`／`"Assistant: …"` 字串，供摘要輸入；角色必須保留，否則摘要分不出問句與答句。

### `Unit` 與 `fit`

```python
@dataclass(frozen=True)
class Unit:
    label: str                     # 只供除錯
    messages: tuple[Message, ...]
    policy: Literal["pin", "drop", "shrink"]

def fit(units: Sequence[Unit], budget: PromptBudget, tools: Sequence[ToolSpec] = ()) -> list[Message]
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 安全網：估算 ≥ `limit` 時依序精簡，回傳可直接送出的清單 |
| 參數 | `units` 的順序即處置順序；`pin` 不動、`drop` 整組移除、`shrink` 只縮 `role="tool"` 的 `content`。`tools` 必須傳入，否則「超預算是 schema 造成」的情況精簡不到任何東西 |
| 回傳 | 攤平後的 `list[Message]`；永不修改輸入 |
| 後條件 | 先 `shrink`（由前到後）、再 `drop`（由前到後），直到 `effective(estimate) ≤ limit` 或無可處理；`pin` 永遠保留 |
| 縮法 | 保留前 50% 與後 25%，中間換成 `[... N chars omitted]`，切在字元邊界 |
| 上下文 | 純函式，同步，無 await |

一個工具輪次是一個 `shrink` 單元：`assistant(tool_calls)` 與它的 `tool` 訊息同進同出，**不得整組 `drop`**（provider 會拒絕孤兒 `role=tool`）。保留區的歷史不進 `units`，由呼叫端排除；`fit()` 自己不加碼，否則同一件事會有兩個擁有者。

### `Compressor`

```python
class Compressor:
    def __init__(self, cfg: Config, llm: Provider, memory: Memory) -> None: ...
    def schedule(self, session_id: str, *, fixed_tokens: int | None = None,
                 exclude_seq: int | None = None) -> bool: ...
    def preempt(self, session_id: str | None = None) -> None: ...
    async def aclose(self) -> None: ...
```

| 方法 | 契約 |
| --- | --- |
| `schedule` | 該 session 沒有進行中的壓縮、且 `start_seq` 的失敗次數 < `max_attempts_per_span` 時建立 task；回傳是否排入。**不 await**，不阻塞呼叫端。`fixed_tokens` 是 `agent` 當下看到的固定開銷（system＋記憶＋檢索＋報告＋schema；**不含**摘要本身與保留區歷史，`choose_span` 自己加），本模組看不到那些內容；留空則只用永久記憶估。`exclude_seq` 是本回合的 `user` 記錄，不得進壓縮範圍。`enabled=false` 時永遠回 `False`（安全網仍生效） |
| `preempt` | 只取消指定 session 的請求（`None` = 全部，僅供關閉）；範圍留在下一次重算，不計入失敗次數。**有上限**：同一 session 連續被先占 `PREEMPT_SKIP_AFTER`（2）次後，下一次不再取消，讓摘要跑完——否則連續說話會讓壓縮永遠跑不完，安全網接手 |
| `aclose` | 取消全部 task 並等待（上限 2 s）；`daemon` 在 `provider.aclose()` 之前呼叫 |

一次壓縮的流程：

1. `memory.load_summary(session_id)` 取上一份；`memory.load_recent_turns(session_id, since_seq=summary.covers[1]+1)` 取近期（排除本回合，由呼叫端提供 `user_seq`）。
2. `choose_span()` 重算區段；`None` → 結束（不記失敗）。
3. `memory.load_span(session_id, span.raw)` 取原文（`asyncio.to_thread`）。
4. `span_as_heard()`；若 `span.merge` 非空，先送「Previous summary（保留其中的事實）」再接「New turns to fold in」。以 tool call `save_summary(summary, memory_candidate?)` 呼叫 `llm.stream(first_token_ms=compress_first_token_ms, max_tokens=summary_max_tokens)`，外層 `asyncio.wait_for(summary_timeout_ms)`。
5. 解析：沒有 `save_summary` 呼叫 → `ERR-CTX-001`，失敗 +1。`retained_facts < fidelity_min` → `ERR-CTX-003`；該 `start_seq` 不再重試。
6. `memory.append_summary(session_id, covers=span.covers, text=…, model=…, fidelity=…)`；失敗 → `ERR-CTX-002`，失敗 +1。
7. `memory_candidate` 過 gate 後以 `memory.write_memory()` 寫入（`asyncio.to_thread`，`source_session` 明示，`reason` 前置 `compression <summary seq>: `），並寫一筆記憶稽核。

## REQUIRES

| 模組 | 用途 |
| --- | --- |
| `llm.stream()` | 壓縮請求；per-call 的 `first_token_ms` 與 `max_tokens` |
| `memory.load_summary()` / `load_recent_turns()` / `load_span()` / `append_summary()` / `write_memory()` | 讀摘要與原文、寫摘要與記憶 |
| `config` | `[context]`、`[llm]`、`[memory]` |

## OWNS

`tasks: dict[session_id, asyncio.Task]`、`failures: dict[tuple[session_id, start_seq], int]`、`fixed: dict[session_id, int]`、`exclude: dict[session_id, int]`、`preempted: dict[session_id, int]`。`start_seq` 只在成功寫入摘要後才前進，所以舊的失敗鍵在 `start_seq` 前進時清除；其餘字典都受 session 數約束。

## INVARIANTS

1. 每個 session 同時至多一個壓縮 task；`preempt` 只影響自己那一個。
2. 壓縮不寫入 `user`／`assistant` 記錄、不產生 bus 事件；只追加 `summary`（或什麼都不寫）。
3. `covers` 是從 `start_seq` 到 `end_seq` 的連續前綴；`end_seq` 在**寫入前**重新驗證落在最新 `min_recent_turns` 組之外。
4. `covers` 由程式計算，模型提供的任何範圍一律忽略。
5. `retained_facts` 是唯一的接受條件；模型自評、信心值都不算。未達 `fidelity_min` 計入失敗次數（達 `max_attempts_per_span` 才停），不是永久放棄。
6. 記憶候選只存在於模型主動回傳的 `memory_candidate`；程式不得自行生成。
7. 估算、`choose_span`、`fit`、`heard_text` 是純函式：無 I/O、無 await、不改輸入、不看行程狀態。
8. 先占之後，被取消的請求不得寫入任何檔案。

## ERRORS

| 碼 | 條件 | 使用者看到 |
| --- | --- | --- |
| `ERR-CTX-001` | 請求逾時、provider 回錯、或模型沒有呼叫 `save_summary` | 無（log warning；對話照常） |
| `ERR-CTX-002` | 摘要寫入失敗 | 無（log warning；下次再試） |
| `ERR-CTX-003` | 保真檢查未過 | 無（log warning；計入失敗次數，達上限才停） |
| `ERR-CTX-004` | 失敗次數達 `max_attempts_per_span` | 無（log info；改由安全網處理） |
| `ERR-AGT-005` | 安全網精簡後仍超預算 | 無（log error；照常送出，見 MOD-0003） |

全部錯誤都不改變回合的 `reason`：壓縮失敗不是對話失敗。

## CONCURRENCY

- 每個 session 一個 task；`schedule()` 在事件圈上同步完成登記，不 await。
- 壓縮與回合共用同一個 provider 實例。`turn.start` → `preempt(session_id)`；取消是 best-effort，伺服器端的 prefill 不保證立刻停止，所以驗收靠量測。
- `memory.write_memory()` 是同步的（會 glob 目錄、寫檔、upsert 索引）：一律 `asyncio.to_thread`，鎖是 `threading.Lock`，與 MCP 工具路徑共用。
- 讀原文一樣走 `asyncio.to_thread`；2 MiB 的掃描不得在事件圈上跑。
- 關閉順序：`daemon` 先 `preempt(None)`，再 `aclose()`，最後 `provider.aclose()`。

## RESOURCES

- 一次壓縮的 prompt 上限 = `max_compress_tokens`（12,000）＋ 上一份摘要＋schema，實測約 13k；不是 2 MiB 的原文。
- 原文讀取上限 `context.max_span_bytes`（2 MiB）只是防呆；真正的前綴由 token 上限決定。
- 記憶體：一次最多一份被覆蓋的原文與一份摘要。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 估算常數與單調性 | 單元 | T-CTX-01、T-CTX-02 |
| 80% 觸發、65% 目標、最短前綴 | 單元（注入 `PromptBudget`） | T-CTX-03、T-CTX-04 |
| 保留區與群組邊界 | 單元（含 report 回合與半開的 user） | T-CTX-05、T-CTX-06 |
| 只在回合邊界換入、尾巴不變 | 整合 | T-CTX-07、T-CTX-08 |
| 摘要記錄可重讀、重啟後生效 | 整合（暫存目錄） | T-CTX-09 |
| 摘要用聽到的文字（含 `narration_text`） | 單元 | T-CTX-10、T-CTX-22 |
| 保真不足即作廢、同一 `start_seq` 不再重試 | 單元 | T-CTX-11 |
| 先占只影響同一 session、失敗上限 | 整合（兩個 session） | T-CTX-12、T-CTX-13 |
| 記憶 gate（含由程式寫入與稽核） | 整合 | T-CTX-14、T-CTX-15 |
| 安全網順序、縮法、工具組原子性 | 單元 | T-CTX-16、T-CTX-17 |
| `include_usage`、截斷偵測、per-call 首字 | 單元（假 provider） | T-CTX-18、T-CTX-23 |
| 長時間腳本對話仍可回溯事實 | 整合 | T-CTX-19 |
| 壓縮在飛時首字不變差 | 實機 | T-CTX-20 |
| 摘要寫入失敗不影響對話 | 整合 | T-CTX-21 |
