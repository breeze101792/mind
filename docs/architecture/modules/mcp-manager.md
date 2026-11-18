# MOD-0007 `core/mcp/`

**用途**：管理 MCP server 的啟動、探索、斷線重連，並提供唯一的工具呼叫入口與跨 server 命名空間。
**不得做**：不做權限決策（在 gateway）；不驗證業務語意；不裁切結果給模型（在 gateway）；不對工具描述做「相信它」的判斷。
**依賴方向**：`config`。被 `gateway` 依賴。
**擁有的狀態**：子行程、client 連線、工具表、定義雜湊。生命週期 = 行程。
**可見性**：公開模組。

## PROVIDES

### `start`

```python
async def start(cfg: Config) -> StartupReport
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 依設定啟動全部 server，取回工具表 |
| 回傳 | `StartupReport(servers: list[ServerStatus], tools: int, failures: list[Failure])` |
| 後條件 | 成功的 server 已可用；失敗的不阻擋啟動 |
| 計時 | 每個 server 10 s 逾時，總計不超過 12 s |

### `tools`

```python
def tools(self) -> Mapping[str, ToolSpec]
```

鍵為 `<server>.<tool>`。`ToolSpec` 含 `name`、`description`、`input_schema`、`server`、`definition_hash`。

### `call`

```python
async def call(
    name: str,
    args: dict,
    *,
    timeout_ms: int | None = None,
    cancel: asyncio.Event | None = None,
) -> CallResult
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 送出 `tools/call`，回傳結構化結果 |
| 前條件 | `name` 存在於 `tools()` |
| 回傳 | `CallResult(ok, content, structured, is_error, bytes, duration_ms)` |
| 後條件 | `bytes` 為實際內容位元組數；不修改 `content`（截斷在 gateway）；取消時回 `ERR-MCP-006` 並記錄是否可能已產生副作用 |
| 錯誤 | 未知工具 `ERR-MCP-002`；逾時 `ERR-MCP-003`；server 不可用 `ERR-MCP-001`；取消 `ERR-MCP-006` |

### `health`

```python
async def health(self) -> dict[str, ServerHealth]
```

每 server：`state`（`up`/`down`/`starting`）、`tool_count`、`last_error`、`restarts`。

## REQUIRES

`config`：`[mcp.servers.*]`。

## OWNS

子行程生命週期、stdio pipes、工具表、每個工具的定義雜湊。

## INVARIANTS

1. 工具鍵唯一；兩個 server 同名時以設定鍵區分，設定鍵重複即拒絕啟動。
2. `tools()` 回傳的 `definition_hash` 在連線期間不變；重連後若改變，呼叫端可據此強制 `ask`（REQ-TOOL-012）。
3 任何一個 server 掛掉不影響其他 server 的工具。
4. `call` 不得在未啟動完成前被呼叫。
5. 不假設 server 會發起請求；遇到 elicitation 一律回 `decline`。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-MCP-001` | server 不可用 | 回結構化錯誤給模型，標記 server 30 s 後重試 |
| `ERR-MCP-002` | 未知工具 | 回錯誤，不重試 |
| `ERR-MCP-003` | 逾時 | 嘗試取消；標記該 server 可能卡住 |
| `ERR-MCP-004` | 協定錯誤／回應無法解析 | 記 error，標記 server 不可用 |
| `ERR-MCP-005` | 啟動失敗 | 收進 `StartupReport.failures`，不拋出 |
| `ERR-MCP-006` | 被 `cancel` 取消 | 送出協議層取消（若支援）或關閉該請求的 stream；回報「不確定是否已執行」，由 gateway 記入稽核 |

## CONCURRENCY

- 事件迴圈；stdio 子行程以 `asyncio.create_subprocess_exec` 管理。
- 每個 server 一次只處理一個 `call`（部分 server 不支援並發）；其餘排隊。
- 重連與 `call` 以每個 server 的 `asyncio.Lock` 保護。

## RESOURCES

每 server 一個子行程（Python 約 30–60 MB）；stdio 緩衝 64 KB。

## 安全註記

stdio server 與 daemon 同信任域，不是沙箱（`research/mcp-facts.md` §4）。真正的限制寫在 server 內：`toolshell` 只接受白名單 argv，不經 shell。工具描述本身是注入面，故快取雜湊並在變更時強制 `ask`。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 多 server 命名空間 | 整合（兩個 mock server） | T-MCP-01 |
| 單一 server 失敗不影響其他 | 整合 | T-MCP-02 |
| 定義變更觸發重新詢問 | 整合 | T-MCP-03 |
| 逾時可取消 | 整合 | T-MCP-04 |
| 不假設伺服器發起請求 | 檢視 | T-MCP-05 |
