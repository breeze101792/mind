# MOD-0013 `core/subagents/`

**用途**：把一個自成一體的任務交給子代理，子代理有自己的 context、受限的工具集與預算，只回一段摘要。
**不得做**：不繼承父對話；不直接寫 session；不對使用者說話；不自行決定權限。
**依賴方向**：`config`、`llm`、`jobs`（型別）、`gateway`、`memory`、`bus`。被 `daemon` 組裝。
**擁有的狀態**：子逐字稿（`.mind/subagents/<job_id>.jsonl`）。生命週期 = 一次呼叫。
**可見性**：公開模組（以 MCP server 的形式被組裝）。

## 為什麼是 MCP server

模型只能透過工具取得能力。`subagent.spawn` 是一個 in-process MCP server 的工具，因此與其他工具走同一條路徑：gateway 的策略、schema 驗證、逾時、稽核。

## 主要用途：查資料

需要查證當下事實（地址、營業時間、價格、天氣、新聞）時，模型呼叫 `spawn`，`tools` 指定 `web.search`／`web.fetch`。理由：

1. 子代理能在自己的 agent loop 裡跑完「先搜尋、再抓頁」的多輪流程，父層只看到一段摘要（MOD-0014）。
2. 這是一個普通工具呼叫，超過 `ack_threshold_ms` 就掛起回合：先播一句「我查一下。」，使用者可以立刻繼續說話，子代理跑完後以 `report` 回合回報（MOD-0003）。

`subagent.timeout_ms` 預設 25000，必須小於 MCP 呼叫逾時（30 s）。子代理自己先停，回得出 `partial=true` 的部分摘要；若顛倒，client 會先回 `ERR-MCP-003`，摘要就沒了。

## 與 jobs 的關係（重要）

父層的每一個工具呼叫本身就是一個 job（`ToolRunner`）。`spawn` 是一個工具呼叫，所以子代理執行時，外層已經有一個 job。因此 **`SubagentRunner` 不再另外註冊 job**，它直接在同一個工具呼叫內執行。

理由：`jobs` 的併發上限是 3。若 `spawn` 再建一個 job 並等待它，三個 `spawn` 同時發生就會互相等死。少一層 job，也少一層 journal 與取消的傳遞。

代價：子代理的取消來自外層 job 的 `cancel`，`jobs.cancel` 看到的仍是外層那一個 job。

## PROVIDES

### `spawn`（MCP 工具）

```json
{"brief": "string", "tools": ["string"]}
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 執行一個簡報，回傳結構化摘要 |
| `brief` | 自成一體；子代理看不到對話，缺資訊就是缺 |
| `tools` | 子代理可用的工具名（`server.tool`），預設唯讀 fs 四個 |
| 回傳 | `{"summary": string, "partial": bool}` |
| 前條件 | `brief` 非空；`tools` 至少一個可用，否則回報並中止 |
| 後條件 | 子逐字稿已寫入；summary ≤ 4096 bytes |

### `SubagentRunner.run`

```python
async def run(self, job: Job, ctx: RunContext) -> JobResult
```

子代理的 agent loop：串流 → 工具 → 續答，最多 `subagent.max_steps` 輪、`subagent.timeout_ms`、`subagent.token_budget`。context 的順序是 `CHILD_PROMPT`、一行 `Now: <ISO 時間>`、`brief`。時間由 runner 自己注入，不依賴父層寫進簡報，否則模型得記得帶。

**摘要只取最後一輪。** 每一輪的文字只屬於該輪，最後一次「沒有工具呼叫」的輸出才是摘要；中途的「我先查一下」不進摘要。這條是必要的：模型在工具輪常會先講計畫，把各輪接起來當摘要，父層收到的就是一段自言自語（實際發生過：子代理跑滿 25 s，回傳「我將查中央氣象署…」）。

**預算尾段留給答案。** 剩餘時間不足 `ANSWER_RESERVE_MS`（6 s）時，下一次模型呼叫不帶工具，模型只能作答。`CHILD_PROMPT` 另要求最多兩次搜尋與兩次抓頁、失敗的網站不重試，時間不夠就用已有的 snippet 作答。

## REQUIRES

| 模組 | 用途 |
| --- | --- |
| `llm.stream()` | 子代理的模型呼叫 |
| `gateway.tool_specs_for_model()`、`gateway.call()` | 受限工具集與呼叫 |
| `config.subagent.*` | 預算 |
| `memory.active_session` | 來源 session（父層回合開始時設定） |

## INVARIANTS

1. 子代理的 context 只含 system prompt、當下時間一行與 `brief`；不含父層任何一則訊息。
2. 子代理可用的工具是父層可用工具的子集；交集為空即中止並回報，不偷偷放寬。
3. 步數、時間、token 任一超限即結束，回傳 `partial=true`。
4. 父層只收到 `summary`；完整逐字稿只寫在 `.mind/subagents/` 供人查看。
5. `summary` 不超過 4096 bytes，超長截斷。
6. 子代理不得呼叫 `subagent.spawn`（預設工具集不含它；即使指定，`tool_specs_for_model` 也不回傳巢狀 spawn，避免無限遞迴）。
7. `summary` 只取最後一輪（無工具呼叫）的文字；耗盡步數而未作答時為 `(no answer)`，不得拼接中途各輪的解說。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-SUB-001` | 請求的工具全部不可用 | 回報並中止，不執行簡報 |
| `ERR-SUB-002` | 預算耗盡 | 回傳部分摘要，`partial=true` |
| `ERR-SUB-003` | 模型或工具拋錯 | 例外傳回 gateway，父層收到工具錯誤；父回合繼續 |

## CONCURRENCY

- 在事件迴圈執行；工具呼叫經 gateway，因此也受 gateway 的拒絕計數約束（以 `sub-<job_id>` 為 turn id 隔離）。
- 取消事件由外層 job 傳入。

## RESOURCES

- 逐字稿每子代理 <100 KB（工具輸出截到 2 KB）。
- 常駐記憶體與父層共用模型 client。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 只含 brief | 單元 | `test_child_answers_without_parent_history` |
| 工具子集 | 單元 | `test_unavailable_tool_set_is_reported` |
| 預算標記 partial | 單元 | `test_step_budget_marks_the_result_partial` |
| 逐字稿另存 | 單元 | `test_child_can_use_a_tool_and_transcript_is_kept` |
| 失敗不殺父層 | 單元 | `test_child_failure_is_reported_without_killing_the_parent` |
| 子層 `ask` 仍問到使用者 | 單元 | `test_permission_ask_from_a_child_still_reaches_the_user` |
