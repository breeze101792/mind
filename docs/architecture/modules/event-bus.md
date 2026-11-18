# MOD-0002 `core/bus.py`

**用途**：行程內型別化事件匯流排。核心發布事件，前端與音訊層訂閱。這是核心通往外部世界的唯一路徑。
**不得做**：不做路由邏輯（不決定誰該收到什麼語意）；不做持久化；不做 backpressure 以外的排程策略。
**依賴方向**：只依賴 `config`。被 `agent`、`narration`、`jobs`、`daemon` 依賴。**任何人不得由 bus 反向 import 核心模組。**
**擁有的狀態**：訂閱者清單與每個訂閱者的有界佇列。生命週期 = 行程。
**可見性**：公開模組。

## PROVIDES

### `publish`

```python
def publish(event: Event) -> None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 把事件放進每個訂閱者的佇列 |
| 參數 | `event`：`Event`（dataclass，含 `type` 與欄位） |
| 回傳 | `None` |
| 後條件 | 每個訂閱者佇列長度 +1；不等待消費者 |
| 副作用 | 喚醒等待中的消費者 |
| 上下文 | 必須在事件迴圈執行緒呼叫；非執行緒安全 |

### `subscribe`

```python
def subscribe(self, session_id: str, queue_size: int = 256) -> Subscription
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 建立具名訂閱；回傳物件帶 `async def next_event()` 與 `close()` |
| 參數 | `session_id`：該連線目前綁定的 session；`queue_size`：佇列上限 |
| 回傳 | `Subscription` |
| 後條件 | 訂閱者收到所有無 session 的事件，以及 `session_id` 相符的事件 |
| 上下文 | 事件迴圈 |

### `Event`

```python
@dataclass(frozen=True)
class Event:
    type: str
    at: str            # ISO 8601
    payload: dict
    session_id: str | None = None   # 所屬 session；None 表示廣播給所有連線
```

`session_id` 只是**定址**，不是語意路由：bus 不判斷誰該收到什麼，只照它決定投遞範圍。過濾在 `daemon` 的每一條連線上做。

以 session 而非連線 id 定址，是為了讓「重連後換了連線」不影響權限詢問：新連線綁到同一個 session 後，自然收得到同一個詢問。

## REQUIRES

`config`（佇列上限可由設定覆寫）。

## OWNS

訂閱者清單、每個訂閱者的 `asyncio.Queue`、序號計數器。

## INVARIANTS

1. 同一訂閱者收到的事件順序等於 `publish` 呼叫順序。
2. `session_id` 非 `None` 的事件只投給綁定該 session 的連線；其他訂閱者完全看不到（`permission.*` 一律帶 `session_id`）。
3. 佇列滿時採**丟棄最舊的 `assistant.delta`**，永不丟棄 `turn.end`、`permission.*`、`job.*`、`error`。若無可丟棄者，斷開該訂閱者並記 log。
4. `publish` 永不阻塞、永不拋出。
5. 事件發布後不得被修改（frozen dataclass + 複製 payload）。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-BUS-001` | 佇列滿且無可丟棄事件 | 關閉該訂閱，記 `warn`，其他訂閱者不受影響 |

## CONCURRENCY

- `publish` 與 `subscribe` 只在事件迴圈執行緒使用。
- 其他執行緒（P2 音訊行程）不得直接呼叫；必須 `loop.call_soon_threadsafe(bus.publish, ev)`。
- 消費者各自在自己的協程中 `await next_event()`。

## RESOURCES

每訂閱者 `queue_size × ~1 KB`。預設 256 KB／訂閱者。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 順序保證 | 單元 | T-BUS-01 |
| 滿佇列丟 delta 不丟終結事件 | 單元 | T-BUS-02 |
| 斷線訂閱者不影響他人 | 單元 | T-BUS-03 |
| `publish` 不阻塞 | 單元（計時） | T-BUS-04 |
