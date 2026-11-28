# MOD-0001 `daemon/`

**用途**：行程生命週期（啟動順序、關閉順序、訊號）與 Unix socket 轉接（NDJSON 進出）。它是唯一知道「前端存在」的地方。
**不得做**：不含業務邏輯；不判斷權限；不決定播報；不解析模型輸出。前端斷線不得影響核心。
**依賴方向**：`daemon → core.{agent, jobs, gateway, narration, memory, mcp, bus, config}`。**任何 core 模組不得 import `daemon`**（以 import-linter 強制）。daemon 是組裝點，只有它可以同時看到所有模組；這也是它唯一比其他模組多知道的事。
**擁有的狀態**：連線集合、每個連線的訂閱、pid 檔、socket 檔。生命週期 = 行程。
**可見性**：公開模組（行程外邊界）。

## PROVIDES（`daemon/main.py`）

### `async def run`

```python
async def run(cfg: Config) -> None
```

啟動順序（任何一步失敗即結束並回報）：

1. `config.load()` 已完成（由 `__main__` 傳入）。
2. `memory.ensure_index()`，必要時重建。
3. 載入永久記憶（`preference`、`routing` 全量）。
4. `mcp.start(cfg)` → `StartupReport`。
5. 建 socket、寫 pid。
6. `jobs.recover()` → 對 `orphaned` 產生補報。
7. `compression = Compressor(cfg, llm, memory)` 並傳給 `Agent`（MOD-0015；`context.enabled=false` 時仍建立，只是不排程）。
8. 發 `notice`：server 數、工具數、失敗項、待回報事項。
9. 進入服務迴圈直到 SIGINT／SIGTERM。

關閉順序（反向，且每步有逾時）：

1. 停止接受新連線。
2. `compression.preempt(None)` 後 `compression.aclose()`：取消進行中的摘要請求，等 task 結束（上限 2 s）。必須在 `provider.aclose()` 之前，否則 HTTP client 會在請求途中被關掉。
3. `agent.cancel_all()`（進行中回合）。
4. `jobs.cancel_all()`，等 `shutdown_grace_ms`（5 s）。
5. `narration.drain()`（把已定稿但未送出的句子寫入 session，不強制播出）。
6. `memory.flush()`（DB 佇列排空、WAL checkpoint）。
7. `mcp.stop()`：先對所有進行中的 `tools/call` 送取消（`ERR-MCP-006`），等 2 s，再 SIGTERM，2 s 後 SIGKILL。
8. `provider.aclose()`：關閉 HTTP client。必須在壓縮的 task 全部結束之後（第 2 步），否則進行中的請求會被抽掉 client。
9. 移除 socket 與 pid。

### `stop` / `running_pid` / `pid_file`

```python
def stop(cfg: Config) -> str
def running_pid(cfg: Config) -> int | None
def pid_file(cfg: Config) -> Path
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 由 `mind daemon --stop`／`--restart` 從行程外停止這個 daemon；pid 檔是唯一的把手 |
| 回傳 | `stop`：`"stopped daemon <pid>"` 或 `"daemon is not running"`；pid 檔存在但內容或對象不對時拋 `SystemExit`（結束碼 1），不送訊號 |
| 前條件 | 無（pid 檔不存在即視為沒在跑） |
| 後條件 | 送 SIGTERM 後等行程消失，上限 `STOP_TIMEOUT_S`（10 s，大於關閉順序的 8 s 上限）；逾時不送 SIGKILL，拋 `SystemExit` |
| 副作用 | 對 `/proc/<pid>/cmdline` 不在 `mind` 名稱上的行程拒絕操作；pid 檔已死只回報，不刪除 |
| 上下文 | 同步、阻塞（最多 10 s）；只在 CLI 行程呼叫，不在 daemon 內 |

`--restart` 不是另一支程式：同一個 CLI 行程先呼叫 `stop()`，再 `asyncio.run(run(cfg))` 接手成為 daemon。因此不會留下背景行程，也不改變「兩個終端、不自動啟動」的立場。

## PROVIDES（`daemon/server.py`）

### 連線處理

```python
async def handle_connection(reader: StreamReader, writer: StreamWriter, ctx: ServerContext) -> None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 握手 → 訂閱 bus → 雙向泵送（輸入指令 / 輸出事件） |
| 前條件 | 第一行必須是 `hello`；10 s 內未收到即斷線 |
| 後條件 | 連線結束時一定取消訂閱、釋放 session 主控權、取消其未決權限詢問 |
| 錯誤 | 版本不符回 `hello.reject` 後關閉；行過長（>1 MiB）斷線並記 log |
| 上下文 | 每連線兩個協程（讀、寫） |

### 指令分派

| 輸入 | 動作 |
| --- | --- |
| `input.text` | `agent.handle_input()`（先於同一次定稿的 `input.state{capturing:false}`；順序即語意，ADR-0015） |
| `input.state` | `agent.note_input_state(session_id, capturing)`；驗證 `capturing` 是真正的 bool，否則回 `bad_request`；不帶 `id`、不回 `ack` |
| `permission.answer` | `gateway.resolve_permission()` |
| `turn.cancel` | `agent.cancel(session_id, turn_id)` |
| `speech.report` | `agent.note_playback(session_id=…, turn_id=…, heard_chars=…, reason=…)`（可在該回合 `turn.end` 之後；見 ADR-0012） |
| `job.cancel` | `jobs.cancel()` |
| `session.new` / `session.resume` | 換 session（僅主控連線）；換之前以 `capturing=false` 清掉舊 session 的擷取狀態 |
| `ping` | 回 `pong` |

分派表是**封閉集合**：未列出的 `type` 回 `error(bad_request)`。新增指令需改此表與 `contracts/schemas.md`。

連線結束時（`finally`）必須以 `capturing=false` 呼叫一次 `note_input_state()`：前端崩潰或斷線不會送 `false`，而被扣住的報告不能跟著一起消失。同一條路徑也是 `input.state` 唯一的釋放保證，`report_hold_max_ms` 只是第二道保險。

連線生命週期同時是**前端存在狀態**的來源：連上時 `publish(frontend.state, connected=n)`，斷線時同樣發布。`agent` 與 `narration` 據此決定報告要送前端還是進 outbox。daemon 不判斷「該不該播」，只提供事實。

事件投遞：每條連線的訂閱以它綁定的 session 建立（`bus.subscribe(session_id)`）。`session_id` 非 `None` 的事件（所有 `permission.*`）只投給該 session 的連線；重連後新連線綁到同一 session 即重新收到。其他事件廣播。

## REQUIRES

`agent`、`jobs`、`gateway`、`narration`、`memory`、`mcp`、`bus`、`config`、`llm`、`compression`。

## OWNS

`connections`、`main_controller: session_id -> connection`、pid 檔、socket 檔、`Compressor` 的 task 生命週期（元件本身屬於 MOD-0015）。

## INVARIANTS

1. 核心模組永不 import `daemon`（無環）。
2. 同一 session 只有一條 `mode=interactive` 連線；第二條直接拒絕（P1 不提供觀察者模式，避免第二條連線能回答權限詢問）。
3. 前端斷線 ⇒ 其權限詢問以 `cancelled` 收尾，任務續跑。
4. 寫入端不得因慢速前端而阻塞核心：每連線有界佇列，滿則依 `bus` 的丟棄規則。
5. 輸出必為單行 JSON；序列化失敗記 error 並丟棄該事件，不得中斷連線。
6. pid 檔與 socket 檔同進同出：啟動成功才寫，正常關閉時一併刪除；內容是十進位 pid，不加其他欄位。
7. `stop()` 只對「pid 活著、cmdline 名稱是 mind、且 pid 檔存在」的目標送訊號；任一條件不成立即拒絕或回報，不猜。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-DMN-001` | socket 已存在且有人監聽 | 拒絕啟動，提示已在執行 |
| `ERR-DMN-002` | socket 存在但無人監聽 | 移除殘留檔後繼續 |
| `ERR-DMN-003` | 握手逾時／版本不符 | 關閉連線 |
| `ERR-DMN-004` | 行過長或非法 JSON | 回 `error` 或斷線 |
| `ERR-DMN-005` | 關閉時任務未在寬限期結束 | 強制取消並記 warn |

## CONCURRENCY

- 事件迴圈；`asyncio.start_unix_server`。
- 每連線一個讀取協程與一個寫入協程；事件由 bus 訂閱取得。
- 訊號處理以 `loop.add_signal_handler`，只設定停止事件。

## RESOURCES

每連線兩個緩衝（各 64 KB）；連線上限定義於設定（預設 4）。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 無 import 環 | 靜態 | T-DMN-01 |
| 握手與版本拒絕 | 整合 | T-DMN-02 |
| 斷線取消權限詢問 | 整合 | T-DMN-03 |
| 關閉順序與逾時 | 整合 | T-DMN-04 |
| 慢速前端不阻塞核心 | 整合（慢讀者） | T-DMN-05 |
| 殘留 socket 處理 | 整合 | T-DMN-06 |
| `stop` 送出 SIGTERM 並等行程結束 | 單元（替身行程） | T-DMN-11 |
| 錯的 pid 檔不送訊號（已死、非 mind、有 socket 沒 pid 檔） | 單元 | T-DMN-12 |
| `mind daemon` 預設 `start`；`restart` 先停再起 | 單元（參數解析） | T-DMN-13 |
| `mind status` 印出 pid 或 `(not running)` | 單元 | T-DMN-14 |
