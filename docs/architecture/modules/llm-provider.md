# MOD-0008 `core/llm/`

**用途**：把「一個模型」抽象成串流事件來源，讓上層不需要知道是哪一家。
**不得做**：不知道工具怎麼執行（只回傳 `ToolCalls`）；不重試業務錯誤；不裁剪 context（由 `agent` 依預算裁剪）。
**依賴方向**：`config`。被 `agent`、`jobs` 依賴。
**擁有的狀態**：每個 provider 的 HTTP client（可重用連線）。生命週期 = 行程。
**可見性**：公開模組。

## PROVIDES

### `Provider.stream`

```python
async def stream(
    messages: list[Message],
    tools: list[ToolSpec] | None = None,
    *,
    temperature: float = 0.7,
    max_tokens: int | None = None,
    cancel: asyncio.Event | None = None,
    first_token_ms: int | None = None,
    expected_prompt_tokens: int | None = None,
) -> AsyncIterator[LLMEvent]
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 送出一次對話請求，逐事件回傳 |
| 參數 | `messages`：角色序列（`system`/`user`/`assistant`/`tool`）；`tools`：可選工具 schema；`cancel`：設即停止；`first_token_ms`：本次的 prefill 上限，`None` 用 `llm.first_token_budget_ms`（壓縮另傳 `context.compress_first_token_ms`）；`expected_prompt_tokens`：呼叫端的估算值，只用於校正與截斷偵測，不進 payload |
| 回傳 | 非同步迭代器，元素為 `TextDelta(text)`、`ToolCalls(calls)`、`Usage(prompt_tokens, completion_tokens)`、`Done(reason)` |
| 前條件 | `messages` 非空；最後一則非 `assistant` |
| 後條件 | 迭代結束必定出現且僅出現一次 `Done`；`cancel` 設定後 1 s 內結束；payload 必定含 `stream_options.include_usage` |
| 副作用 | 網路請求；更新 `Usage` 計數與校正倍率 |
| 上下文 | 事件迴圈；不得在 `publish` 或 gateway 內呼叫 |
| 計時 | 首事件受 `first_token_ms` 約束；整體受 `request_timeout_ms` |

### `create`

```python
def create(cfg: Config) -> Provider
```

回傳依 `cfg.llm.provider` 建立的 provider，例如 `OllamaProvider`、`OpenAICompatProvider`、`MockProvider`（測試用）。

## REQUIRES

`config.load()` 的結果。

## OWNS

HTTP client、連線池、每回合的 token 計數。

## INVARIANTS

1. 一次 `stream()` 恰好一個 `Done`。
2. `ToolCalls` 可能在 `TextDelta` 之間或之後出現，但 `calls[*].arguments` 必為已完整組裝的 JSON 物件。
3. 任何例外都以 `Done(reason="error")` 收尾，不向上拋（上層只需看 `Done`）。
4. 取消後不再產生事件。
5. payload 必定帶 `stream_options.include_usage`：沒有它，OpenAI 相容端點不會在串流送出 `usage`，`prompt_tokens` 永遠是 0（實測 2026-11-28）。`Usage` 事件無論如何都會產生（拿不到時為 0），上層可依此判斷有沒有校正值。
6. 校正倍率屬於 provider 實例：`measured / expected_prompt_tokens` 的 EWMA（α=0.3），clamp `[0.7, 1.5]`。估算由呼叫端（MOD-0015）以 `expected_prompt_tokens` 傳入；provider 不自行估算。`expected_prompt_tokens=None` 時不算校正（壓縮請求仍算，因為它也要偵測截斷）。
7. 實測 `prompt_tokens` < `expected_prompt_tokens` ×0.7 時視為伺服器端截斷（`ERR-LLM-005`）：記 warning、**不更新**校正倍率。被截斷的計數若拿來校正，會把倍率一路拉向 0.7，讓真正的超預算永遠看起來「剛好」。`prompt_tokens` 本身不能當成「有沒有超過視窗」的證據。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-LLM-001` | 連線失敗／5xx | 重試一次（退避 500 ms），再失敗則 `Done(error)` |
| `ERR-LLM-002` | 首字超時 | 不重試，`Done(error)` |
| `ERR-LLM-003` | 串流中斷 | `Done(error)`，已收到的文字保留給上層決定 |
| `ERR-LLM-004` | 工具參數非合法 JSON | 丟棄該呼叫，`Done(error_tool_args)`，由上層要求模型重試一次 |
| `ERR-LLM-005` | 伺服器端截斷懷疑：`prompt_tokens` < 估算 ×0.7 | 記 warning（含模型、預算、估算與實測），不改變請求；校正不採用該值。見 `operations/deploy.md` |

## CONCURRENCY

單一 provider 實例可同時服務多個協程（httpx 支援）；每個 `stream` 有獨立狀態。

## RESOURCES

每請求 <10 MB 暫存；連線池上限 8。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 恰好一個 `Done` | 單元（MockProvider） | T-LLM-01 |
| 取消 1 s 內結束 | 單元 | T-LLM-02 |
| 工具呼叫完整組裝 | 單元 | T-LLM-03 |
| 首字超時不重試 | 單元 | T-LLM-04 |
| Ollama adapter 對真實端點 | 整合（需端點） | T-LLM-05（`unverified` 若 CI 無端點） |
