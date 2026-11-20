# MOD-0006 `core/tools/gateway.py`

**用途**：所有工具呼叫的唯一入口。負責權限決策、參數驗證、結果截斷、稽核、拒絕計數，以及權限詢問的生命週期。
**不得做**：不實作任何工具；不自行呼叫 HTTP 或子行程（只經 `mcp`）；不修改模型輸出。
**依賴方向**：`config`、`mcp`、`memory`（稽核）、`bus`（權限事件）。被 `agent`、`jobs` 依賴。
**擁有的狀態**：每回合的拒絕計數、進行中的權限請求、工具定義雜湊快取。生命週期 = 回合／行程。
**可見性**：公開模組。

## PROVIDES

### `call`

```python
async def call(
    self,
    *,
    turn_id: str,
    call_id: str,
    name: str,
    args: dict,
    frontend: str,          # "cli" | "voice"
    origin_session: str | None,  # 發起此回合的 session；None 表示無前端（背景任務）
    cancel: asyncio.Event,
) -> ToolOutcome
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 決策 → 驗證 → 呼叫 → 截斷 → 稽核，回傳結果 |
| 參數 | `turn_id` 用於歸屬與遲到結果判定；`frontend` 決定權限逾時 |
| 回傳 | `ToolOutcome(ok, content, structured, denied_reason, bytes, duration_ms)` |
| 前條件 | `name` 合法；`call_id` 在本回合唯一 |
| 後條件 | 必寫一筆稽核；`content` ≤ `result_max_bytes` 且截斷時附註記 |
| 副作用 | 發 `tool.call`／`tool.result`；可能發 `permission.request` 並等待 |
| 計時 | 不含使用者思考時間；呼叫本身受 `mcp` 逾時約束 |

`structured`（工具的結構化回傳）必須原樣轉交：`CallResult.structured` → `ToolOutcome.structured` → `JobResult.payload[i].structured`。它是 `subagent.spawn` 報告的唯一可信載荷，字串 `content` 會被長度上限切斷，不是可靠通道。

### `call_context`

```python
@dataclass(frozen=True)
class CallContext:
    turn_id: str
    session_id: str | None
    frontend: str          # "cli" | "voice" | "unknown"
    job_id: str | None

def call_context() -> CallContext | None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 讓 in-process MCP 工具（`subagent.spawn`）取得發起這次呼叫的父層資訊 |
| 實作 | `call()` 在 `mcp.call()` 前後設定／還原一個 `ContextVar`；同一個 task 內傳遞 |
| 回傳 | 不在呼叫中時回 `None`；呼叫端不得回退到 `memory.active_session` 或猜 `cli` |
| 理由 | 子代理常在回合結束後才跑，`memory.active_session` 已清空或被下一個 session 覆蓋 |

### `tool_specs_for_model`

```python
def tool_specs_for_model(self, turn_id: str) -> list[ToolSpec]
```

回傳本回合可提供給模型的工具。`deny` 且規則明確拒絕者不回傳（減少誤試）；`ask` 者回傳。

### `PermissionBroker.ask`

```python
async def ask(
    self,
    request: PermissionRequest,
    *,
    origin_session: str | None,
    frontend: str,
    cancel: asyncio.Event,
) -> Decision
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 發詢問、等回答、處理逾時與取消 |
| 參數 | `origin_session`：事件只送給綁定該 session 的連線（重連後仍成立）；`None` 時走語音路徑或直接 deny |
| 後條件 | 恰好一個決策（`allow`/`deny`/`timeout`/`cancelled`）；必定發 `permission.resolved` |
| 計時 | 文字 `timeout_text_ms`；語音 `timeout_voice_ms`；等使用者回答的時間**不計入**回合預算 |

### `resolve_permission`

```python
def resolve_permission(self, request_id: str, decision: str, *, session_id: str) -> bool
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 受理前端的回答 |
| 回傳 | `False` 表示該請求不存在、已結案、或 `session_id` 不符（一律忽略並記 warn） |
| 前條件 | `request_id` 存在且未結案 |
| 後條件 | 設定對應 `Future`；決策來源記為 `user` |

### `cancel_pending_for_job`

```python
def cancel_pending_for_job(self, job_id: str) -> int
```

把屬於該任務的所有未決詢問以 `cancelled` 收尾，回傳處理數量。`jobs.cancel` 必須先呼叫它，否則等待中的詢問會佔住併發名額直到逾時。

## REQUIRES

- `mcp.tools()`、`mcp.call(cancel=...)`
- `config.decision_for()`
- `memory.append_audit()`
- `bus.publish()`（事件帶 `session_id`）

## OWNS

`denial_counts: dict[(turn_id, name), int]`、`pending: dict[request_id, PendingRequest]`（含 `origin_session`, `job_id`）、`hash_cache: dict[name, str]`。

## INVARIANTS

1. 沒有任何工具呼叫能繞過 `call()`：`mcp.call()` 只被此模組呼叫（以 import-linter 禁止其他模組 import `mcp` 的 `call`）。
2. 決策順序固定：明確 `deny` 規則 → `ask` → `allow`；最後符合者勝出。
3. 同一（回合，工具）的 `ask` 只發一次；`reask_max_per_turn` 之後一律沿用首次決策。
4. 同一（回合，工具）被拒達 `denial_max_per_turn` 後，本回合不再嘗試，回傳 `ERR-GW-004`。
5. 截斷後必在內容尾端加 `[truncated: N bytes omitted]`，模型看得到。
6. 每個 `call_id` 恰好一次稽核，即使逾時或取消。
7. 工具描述雜湊改變 ⇒ 本次強制 `ask`，不受規則影響。
8. 每個權限詢問只送給 `origin_session` 的連線；其他連線看不到、也無法回答。`origin_session=None` 且前端為文字時直接 `deny`（無人可問）。
9. 等待使用者回答的時間不計入回合預算，但受 `timeout_*` 約束。

## ERRORS

| 碼 | 條件 | 回給模型 |
| --- | --- | --- |
| `ERR-GW-001` | 參數不符 schema | 驗證錯誤訊息＋正確 schema |
| `ERR-GW-002` | 策略拒絕 | `denied by policy: <rule>` |
| `ERR-GW-003` | 使用者拒絕／逾時 | `denied by user`（模型不得重試） |
| `ERR-GW-004` | 達拒絕上限 | `tool disabled for this turn` |
| `ERR-GW-005` | server 不可用 | 轉發 `ERR-MCP-001` |
| `ERR-GW-006` | 路徑越界（由 `toolshell` 回報） | 附允許根目錄，計入拒絕次數 |

被拒時**不**向使用者顯示錯誤，模型必須用可行方式回答（REQ-TOOL-006）。

## CONCURRENCY

- 事件迴圈；`pending` 由 `asyncio.Future` 管理。
- `cancel` 觸發時，未決的 `ask` 以 `cancelled` 收尾並清理 `pending`。
- 遲到的 `ToolOutcome` 若其 `turn_id` 已死，丟棄不進 context，但**保留稽核**並在下一回合以一行告知使用者實際執行了什麼（副作用已發生）。

## RESOURCES

每回合計數與少量字串；無長期配置。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 無其他路徑可呼叫工具 | 靜態（import-linter） | T-GW-01 |
| 預設 deny | 單元 | T-GW-02 |
| ask 只發一次 | 單元 | T-GW-03 |
| 拒絕上限 | 單元 | T-GW-04 |
| 截斷附註記 | 單元 | T-GW-05 |
| 逾時與取消都收尾 | 單元 | T-GW-06 |
| 遲到結果不污染新回合 | 整合 | T-GW-07 |
| 稽核必寫 | 單元 | T-GW-08 |
