# 流程

狀態：draft · 更新：2026-11-27

每個流程列出：觸發、主路徑、分支與失敗、寫入哪些記錄。需求編號對應 `requirements.md`。標「P2」者屬語音階段。

## F-01 直接回答

| 項目 | 內容 |
| --- | --- |
| 觸發 | `input.text`，模型判定不需工具 |
| 主路徑 | 建回合 → 注入環境與記憶 → LLM 串流 → `assistant.delta` → `assistant.end` |
| 分支 | 使用者 `turn.cancel` → 關閉串流，`reason=interrupted`；LLM 不可達 → 一句話，`reason=error` |
| 失敗 | 首字逾時且未重試成功 → 停止並告知，不輸出半句 |
| 寫入 | session 記錄（`display_text`、`spoken_text`、`reason`）、token 統計 |

## F-02 快速工具（門檻內完成）

| 項目 | 內容 |
| --- | --- |
| 觸發 | 模型第一事件為 `tool_calls` |
| 主路徑 | 建任務（`runner=ToolRunner`）→ `jobs.wait(job_id, ack_threshold_ms)` → 在門檻內完成 → 結果以 `role=tool` 回饋模型 → 續答 → 顯示 |
| 分支 | 完成時間小於門檻 → **不播報**，結果直接進入答案 |
| 失敗 | 工具回錯 → 結構化錯誤回模型，重試上限 2 次 |
| 寫入 | 工具稽核、session 工具記錄、回合記錄 |

## F-03 慢任務（超過門檻）

| 項目 | 內容 |
| --- | --- |
| 觸發 | `jobs.wait()` 逾時，任務仍在執行 |
| 主路徑 | `narration.acknowledge()` 產生一句確認（僅本回合尚未產生顯示文字；ADR-0018）→ `close_turn()` 封住 `spoken_text` → `assistant.end` → `turn.end(reason=suspended)` → 回到 IDLE；任務在背景續跑 |
| 分支 | 20 s 未完成 → 一句進度；之後每 60 s 最多一句；需要權限 → 暫停並詢問 |
| 失敗 | 逾時或預算耗盡 → 部分結果報告；崩潰 → 重啟後標 `orphaned` 並合併回報 |
| 寫入 | job journal（每次狀態變化）、session 播報記錄、任務完成後的新回合 |

**沒有「先判斷快慢再決定背景執行」這一步。** 所有工具呼叫都是任務；快慢由等待結果決定。掛起後的使用者體驗是連續的：他先聽到一句「我查一下」（模型自己預告過就是那一句，不會再有第二句），之後另一個回合帶著結果回來。

## F-04 權限詢問（文字）

| 項目 | 內容 |
| --- | --- |
| 觸發 | 策略為 `ask`，前端為 `cli` |
| 主路徑 | `permission.request` → CLI 顯示工具與參數摘要 → 使用者 `y` → `permission.answer` → 續行 |
| 分支 | 其他輸入 → deny；`timeout_text_ms`（120 s）到 → deny（`source=timeout`） |
| 失敗 | 前端斷線 → deny（`source=cancelled`）；同一回合重問上限 1 次 |
| 寫入 | 稽核、session 工具記錄（含決策來源） |

## F-05 權限詢問（語音，P2）

| 項目 | 內容 |
| --- | --- |
| 主路徑 | 朗讀問題 → ASR 收 yes/no → 決策 → 朗讀結果 |
| 分支 | 10 s 未答 → deny，朗讀一句「那我先跳過」 |
| 失敗 | 使用者答「yes」但已逾時 → 不再自動執行；模型可於同一回合重問一次 |
| 寫入 | 同 F-04，`source=timeout` |

## F-06 插話（P2）

| 項目 | 內容 |
| --- | --- |
| 觸發 | 播放中 VAD 偵測到使用者語音且通過 AEC 判定 |
| 主路徑 | 300 ms 內停 TTS → 記錄切斷點 → ASR 開始 → 定稿後建新回合 |
| 分支 | 模型判斷任務繼續 → 任務照跑，結果稍後報告（使用者還在說話時併入下一句回覆，見 F-13）；判斷取消 → `job.cancel`；判斷改題 → 取消並建新任務 |
| 失敗 | AEC 失效導致自己觸發自己 → 回退為按鍵觸發，並記一筆診斷 |
| 寫入 | 上一回合的 `spoken_chars`、`interrupted`；新回合記錄 |

## F-07 記憶檢索與寫入

| 項目 | 內容 |
| --- | --- |
| 觸發 | 每回合開始（注入）、回合結束（寫入） |
| 主路徑 | 注入環境、永久記憶（`preference`／`routing` 全量）、檢索片段（top-k）→ 模型使用 → 回合結束由模型決定是否寫入一則永久記憶或筆記 |
| 分支 | 檢索無結果 → 不注入，回覆中不得假裝記得 |
| 失敗 | 寫入時缺 `reason` 或 `source_session` → 拒絕，記 warning，回合照常結束 |
| 寫入 | `memory/permanent/*.md`、`notes/*.md`、索引 upsert、session 記錄 |

## F-08 Subagent（P1.1）

| 項目 | 內容 |
| --- | --- |
| 觸發 | 模型呼叫 `subagent.spawn` 工具（in-process MCP server） |
| 主路徑 | `spawn` 成為父回合的 ToolRunner job → 子代理（只有簡報、受限工具、預算）→ footer 解析出 `sources`／`unresolved` → 結構化摘要 → 父回合（超時則父回合掛起、稍後報告） |
| 分支 | 預算耗盡 → 部分摘要，標記 `partial`；footer 壞掉 → `sources=[]`，報告必須說明沒有附來源；在使用者說話期間完成 → 併入下一句回覆（F-13），不另起 `report` 回合 |
| 失敗 | 子 session 出錯 → 一行回報，父回合繼續 |
| 寫入 | 子逐字稿、報告記錄（`.mind/reports/`）、索引（`kind=report`）；父 session 的 assistant 記錄帶 `report_ids` |

## F-09 重啟

| 項目 | 內容 |
| --- | --- |
| 觸發 | daemon 啟動 |
| 主路徑 | 讀設定 → 開索引 → 載記憶 → 啟 MCP → 開 socket → 掃 job journal → 標記 `orphaned` → `notice` 回報 |
| 分支 | 索引損毀 → 重建；session 記錄出現未知版本 → 跳過該筆並記 warning；永久記憶／筆記出現未知版本 → 拒絕啟動並指出檔案 |
| 失敗 | MCP server 起不來 → 標記不可用，繼續啟動（工具能力降級） |
| 寫入 | job journal 更新、`notice` |

## F-10 使用者離開時的任務完成（N1 註記）

| 項目 | 內容 |
| --- | --- |
| 觸發 | 任務完成且無前端連線 |
| 主路徑 | 報告寫入 session 與 outbox → 下次連線時以 `notice` 回報 |
| 分支 | `quiet_hours` 內 → 不發聲，只入 outbox；文字前端 → 桌面通知（N1） |
| 失敗 | outbox 寫入失敗 → 記 error，不得丟棄結果 |
| 寫入 | `outbox/<id>.json` |

## F-11 網路取用（P1.2）

| 項目 | 內容 |
| --- | --- |
| 觸發 | 模型呼叫 `web.search` 或 `web.fetch` |
| 主路徑 | 模型呼叫 `subagent.spawn`，`tools` 指定 `web.search`／`web.fetch`。子代理在自己的 context 裡「先搜尋、再抓頁」，回傳一段摘要。這是一個普通工具呼叫：超過 `ack_threshold_ms` 且本回合尚未出聲時先播「我查一下。」，回合掛起（REQ-TOOL-015），使用者可以繼續說話；子代理跑完後另起 `report` 回合報告摘要 |
| 分支 | 搜尋 0 筆 → 空結果回子代理，子代理須說明查不到，不得編造；`fetch` 遇到非 HTML → 文字型別原樣回，二進位拒絕並回報型別；子代理逾時 → `partial=true` 的部分摘要仍照常報告；模型直接呼叫 `web.*` → 一樣掛起，報告回合以 `結果:` 列出 `job.result.summary`（非 spawn 的工具不走 spawn renderer） |
| 失敗 | 搜尋服務不可達、逾時或回非 JSON → 錯誤文字以 `ERR-WS-*` 開頭（模型看得到的就是這段文字）回模型，回合照常結束；被 `deny` → 同 F-04 |
| 寫入 | 工具稽核（`args` 原樣入檔，含查詢字串與 URL；URL 可能帶 token，見 OPEN-9）、session 工具記錄 |

## F-12 回溯查詢（P1.3）

| 項目 | 內容 |
| --- | --- |
| 觸發 | 使用者問到過去的事（「我們去年聊過的那個」「你剛剛是在哪裡看到的」），或模型自己判斷需要查 |
| 主路徑 | 模型呼叫 `memory.search(query, scope)` → 每筆帶 `label`、時間、`doc_id` → 需要全文時 `memory.show(doc_id)`。`report` 類回來源與未解項目；`assistant` 片段標為「自己說過的話，未查證」 |
| 分支 | 查無結果 → 模型說明查不到，不得用相近片段冒充；`doc_id` 格式錯誤 → `ERR-MEM-007` 的文字回給模型；`show` 超過位元組上限 → 自我截斷並標記 |
| 失敗 | 索引損毀 → 重建（`ERR-MEM-004`），結果可能短少但不阻擋回合 |
| 寫入 | 無（純讀）。工具稽核照常記一次呼叫 |

## F-13 說話期間任務完成（P2）

| 項目 | 內容 |
| --- | --- |
| 觸發 | 任務（`subagent.spawn`、`web.*`、任何掛起後轉背景的呼叫）在使用者擷取語句期間完成 |
| 主路徑 | `jobs.on_finished` → `agent.job_finished()` 記入 `pending_reports`；合併計時器到期時仍在擷取 → 等待。使用者講完：前端先送 `input.text`、再送 `input.state{capturing:false}` → `handle_input()` 收養待回報任務 → 組 context（問題＋報告區塊）→ 一次回覆：先答問題，再一句講結果（含來源、未確認項目）→ 寫入一則 `kind=user`、帶 `report_ids` 的 assistant 記錄 |
| 分支 | 這一句被前端判定為空（咳嗽、誤觸，沒有 `input.text`）→ `capturing=false` 直接放行，另起 `report` 回合；等待超過 `report_hold_max_ms`（60 s）→ 同上（降級，不遺失）；合併回合在產生任何文字前被取消、以 `error` 結束、或自己又掛起 → 任務回到待回報並重排；`quiet_hours` 只抑制播報（既有規則），不改變這條路徑 |
| 失敗 | 報告記錄寫入失敗 → 摘要仍可用（`ERR-SUB-005`），合併照常；`input.state` 遺失或格式錯誤 → 核心視為沒有在說話，回到原本的獨立報告回合，不阻塞 |
| 寫入 | 一則 assistant 記錄（`kind=user`、`report_ids`）、`report_ids` 產生的索引 refs；沒有 `job.report` 事件 |
| 需求 | REQ-NARR-006、REQ-NARR-008、REQ-CONV-010、REQ-SUB-013、REQ-VOICE-015 |

## 錯誤行為對照

| 情況 | 使用者看到什麼 | 系統做什麼 |
| --- | --- | --- |
| LLM 不可達 | 「我這邊連不上模型，先這樣。」 | 3 s 內結束回合，`reason=error`，不重試迴圈 |
| 工具被拒 | 正常答案，不提權限 | 結構化拒絕回模型 |
| 工具路徑越界 | 一句說明權限範圍 | 拒絕，附允許根目錄，計入拒絕次數 |
| MCP server 掛掉 | 啟動時一句；執行中不吵 | 標記不可用，30 s 後重試 |
| 搜尋服務不可達 | 「我現在查不到網路資料。」 | 回傳文字為 `ERR-WS-003: …`，回合照常結束，不重試迴圈 |
| 子代理沒附來源 | 回覆不含來源片語，或明說「沒查到可驗證的資料」 | `sources=[]`，`ERR-SUB-004` warning；報告規則禁止複述無來源的數字 |
| 子代理標了未確認 | 回覆含一個「這是推估」的子句 | `unresolved` 進報告 payload；規則要求說明哪一項未確認 |
| 回合中途斷線 | 重連後看到摘要 | 任務續跑，事件寫入 session |
| 記憶寫入失敗 | 無感 | warning，回合照常結束 |

## 明確的體驗取捨

- 790 ms 與 850 ms 的任務（模型都沒出聲），前者無確認語、後者有。這是刻意的斷差，換取可預測的行為；模型自己預告過的回合兩者都沒有。
- 靜默期間 20 秒才給第一句進度，是為了不像進度條；代價是使用者可能以為當掉。
- 權限詢問是「不報工具細節」規則的唯一例外，因為必須讓使用者知道要授權什麼。
