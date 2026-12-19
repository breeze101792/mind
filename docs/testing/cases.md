# 測試案例

狀態：draft · 更新：2026-12-02（ADR-0023：AUD／CAL／SYS 案例）· 策略見 `TEST_PLAN.md`

`層`：U 單元、I 整合、S 靜態、H 實機、M 手動（需真實模型）。
預期結果寫成可判定的句子；「恰好一次」「不得出現」這類字樣即為斷言。

## 設定（CFG）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-CFG-01 | U | 設定含未知鍵 | 拋 `ERR-CFG-003`，訊息含完整鍵名 |
| T-CFG-02 | U | 兩條規則同時符合（`allow` 在前、`deny` 在後） | 回 `deny` |
| T-CFG-03 | U | 工具無任何規則 | 回 `deny`，`rule_id=None` |
| T-CFG-04 | U | `allowed_roots` 含 `${HOME}` 且 HOME 已設 | 展開為絕對路徑 |
| T-CFG-05 | U | `ack_threshold_ms > progress_threshold_ms` | 拋 `ERR-CFG-004` |
| T-CFG-10 | U | `narration.report_hold_max_ms = 0` | 合法；等待使用者說完時不等待，仍可在合併窗口內被收養 |
| T-CFG-11 | U | `narration.report_hold_max_ms` 為負數或字串 | 拋 `ERR-CFG-004`，訊息含完整鍵名 |

## 事件匯流排（BUS）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-BUS-01 | U | 依序發 100 個事件 | 訂閱者收到相同順序 |
| T-BUS-02 | U | 佇列滿且含 `assistant.delta` 與 `turn.end` | delta 被丟棄，`turn.end` 保留 |
| T-BUS-03 | U | 一個訂閱者斷線 | 其他訂閱者照常收到，`publish` 不拋 |
| T-BUS-04 | U | 1000 次 `publish` 計時 | 總時間 <50 ms，無阻塞 |

## 模型介面（LLM）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-LLM-01 | U | 回放含文字與工具呼叫的腳本 | 恰好一個 `Done`，且在最後 |
| T-LLM-02 | U | 串流中設 `cancel` | 1 s 內結束，之後無事件 |
| T-LLM-03 | U | 工具參數分多個 chunk 傳入 | 組裝為完整 JSON 物件 |
| T-LLM-04 | U | 注入首字超時 | 不重試，`Done(error)` |
| T-LLM-05 | M | 對真實 Ollama 端點送一則 | 有串流輸出；記錄首字時間（CI 無端點時 skip） |

## 上下文（CTX，P1.4）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-CTX-01 | U | 估算「中文 1000 字 + 英文 4500 字元」 | 與 `1000/1.84 + 4500/4.49` 的差 ≤2%；純英文 4500 字元估 ≈1000 tokens |
| T-CTX-02 | U | 空字串、單字元、10 萬字元、含工具 schema 的訊息清單 | 空字串回 0；同一輸入兩次結果相同；含 schema 的估算嚴格大於不含 |
| T-CTX-03 | U | 估算 79.9% 與 80.0% × `limit` | 前者不排壓縮；後者排一次；`ratio=1.3` 時兩者都以放大後的估算判斷 |
| T-CTX-04 | U | 100 組歷史、估算 80%、`resume_below` 0.65 與 0.40 各一次 | 兩者都只取最短前綴；0.65 的覆蓋組數嚴格少於 0.40；覆蓋的原文 tokens ≤ `max_compress_tokens` |
| T-CTX-05 | U | 觸發壓縮後檢查 `covers` | 最近 `min_recent_turns`（8）組的 seq 全部在覆蓋範圍之外；`start_seq = 上一份 covers[1]+1` |
| T-CTX-06 | U | 歷史含報告回合（只有 assistant）、被插話的回合、本回合的 user 記錄 | 邊界落在群組之間；報告回合自成一群；本回合 user_seq 不進歷史；保留區第一則不是落單的 assistant |
| T-CTX-07 | I | 工具續答 3 輪，第 2 輪前摘要就緒 | 摘要只在下一回合換入；同一回合內 3 次 `stream()` 看到的歷史一致 |
| T-CTX-08 | I | 換入前後比對 `messages[-2*min_recent_turns:]` | 逐位元組相同；只有前綴被摘要取代 |
| T-CTX-09 | I | 寫入摘要 → 重開 Memory → `load_summary()` | 取回最後一筆，`covers`／`text`／`fidelity` 完整；`load_recent_turns()` 不含它；索引沒有新文件 |
| T-CTX-10 | U | 被插話的回合（`heard_chars` 小於 `display_text`）進壓縮輸入 | 內容是 `narration_text + display_text[:heard_chars]` 加切斷標記；未播出的尾段不出現 |
| T-CTX-11 | U | 摘要漏掉原文 40% 的數字與名稱 | `fidelity < 0.80`；不寫入摘要、不寫記憶；失敗次數 +1，達 `max_attempts_per_span` 後才不再排程 |
| T-CTX-12 | I | 兩個 session 各有壓縮在飛，其中一個收到 `input.text` | 只有該 session 的壓縮被取消；另一個照常完成 |
| T-CTX-13 | I | 同一個 `start_seq` 連續失敗 3 次 | 第 4 次不再排程；`start_seq` 前進後重新計數；每次都有 warning；對話照常 |
| T-CTX-14 | I | `memory_candidate` 與既有記憶重疊 90% | 程式不寫入；記憶稽核有一筆拒絕紀錄 |
| T-CTX-15 | I | 壓縮回傳 `save_summary` 但沒有 `memory_candidate` | 永久記憶數量不變；沒有任何記憶稽核 |
| T-CTX-16 | U | 估算 105%：8 輪工具結果 + 舊歷史 + 檢索 | 先 shrink 工具內容（前 50%／後 25%＋省略標記）；再 drop 檢索；最後才 drop 保留區之外的歷史；`pin` 不動 |
| T-CTX-17 | U | 安全網縮到第 3 輪工具結果 | `assistant(tool_calls)` 與其 `tool` 訊息成對保留或成對缺席；不得出現孤兒 `role=tool` |
| T-CTX-18 | U | 假 provider：有／沒有 `include_usage`；`prompt_tokens` 只有估算的 50% | 有 usage 時保留並校正；沒有時不校正；50% 時記 `ERR-LLM-005`，不採用該值校正 |
| T-CTX-19 | I | 200 回合腳本對話（`tests/test_compression_turns.py`），連壓 ≥3 次 | 每次壓縮都送上一份摘要；`covers[0]` 固定、`covers[1]` 嚴格遞增且無缺口；換入前後尾巴逐位元組相同；prompt 不超過 `limit`；第一回合的事實仍在摘要鏈或 `memory.search` 查得到；原文 200/200 可回溯 |
| T-CTX-20 | H | 壓縮在飛時對語音前端說話（同機） | 首字 p95 不變差超過 5%（REQ-CONV-001） |
| T-CTX-21 | I | 摘要寫入時 `sessions/` 唯讀 | 記 `ERR-CTX-002` warning；回合、索引與既有摘要不受影響；下次觸發再試 |
| T-CTX-22 | U | `span_as_heard()` 對 user／assistant／被插話三種記錄 | 角色標籤保留；被插話的只取聽到的部分；沒有 `playback` 時取 `spoken_text or display_text` |
| T-CTX-23 | U | 假 provider 記錄 `stream()` 的參數 | 壓縮請求帶 `first_token_ms=compress_first_token_ms`、`max_tokens=summary_max_tokens`，外層截止時間為 `summary_timeout_ms`；對話請求不帶這些值 |
| T-CTX-24 | I | 100 組歷史、沒有任何摘要，`load_recent_turns(since_seq=1)` | 回傳 100 組（不是 40）；`since_seq` 落在 256 KiB 之外時從檔頭補讀 |
| T-CTX-25 | I | 被覆蓋的最後一輪有 `playback` 記錄（seq 大於 `end_seq`） | `load_span` 把它一起取出；摘要輸入只含聽到的前綴，不含未播出的尾巴 |
| T-CTX-26 | U | 被覆蓋的原文含插話切斷標記與 `User:`／`Assistant:` 標籤 | `retained_facts` 不把標記與角色標籤當事實；事實齊全的摘要得 1.0 |
| T-CTX-27 | U | 每一組都大於 `max_compress_tokens / min_compress_turns` | 仍然壓到上限允許的最大前綴，不是回 `None` |
| T-CTX-28 | I | 超預算只由工具 schema 造成（訊息本身在 `limit` 之下） | 安全網把 prompt 壓回 `limit` 之下；不記 `ERR-AGT-005` |
| T-CTX-29 | I | 同一 session 連續先占兩次，第三次回合開始 | 第三次不取消，摘要完成；被取消的那兩次沒有寫入任何記錄 |
| T-CTX-30 | U | `schedule(exclude_seq=本回合 user_seq)` | 該 seq 不進 `choose_span` 的群組，也不會被 `covers` 覆蓋 |

## 實模型（MODEL，`-m model`，需本機 Ollama）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-MODEL-01 | M | `test_live_streaming_produces_text_within_budget`：串流一則中文問答 | `Done(complete)`、文字非空、記錄首字時間 |
| T-MODEL-02 | M | `test_live_model_emits_a_tool_call`：給 `fs_list` schema 並問 /tmp | 回傳 `ToolCalls`，name 為 `fs_list`，含 `path` |
| T-MODEL-03 | M | `test_live_agent_reaches_the_filesystem`：完整 core + 真 MCP server + 真模型 | 出現 `tool.call`（decision=allow），`assistant.end` 有中文答案 |

環境變數：`MIND_LIVE_MODEL`（預設 `deepseek-v4.1-flash:cloud`）、`MIND_LIVE_BASE_URL`（預設 `http://127.0.0.1:11434`）。端點或模型不存在時 skip，不假裝通過。

## 記憶（MEM）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-MEM-01 | U | 附加 3 筆後重讀 | 檔案 3 行，位元組相同，`seq` 為 1,2,3 |
| T-MEM-02 | U | 載入含 `schema_version=99` 的記錄 | 跳過該筆並記 warning，其餘正常 |
| T-MEM-03 | U | 寫記憶缺 `reason` | 拒絕，回 `ERR-MEM-002` |
| T-MEM-04 | I | 刪 `index.db` 後啟動 | 重建成功，檢索結果與刪除前相同 |
| T-MEM-05 | I | 語料含「筆記」「專案」「編輯器」；分別以這三個詞查詢（含兩個二字詞） | 三者皆命中，`doc_id` 正確 |
| T-MEM-06 | I | 1 萬筆語料搜尋 100 次 | p95 ≤150 ms |
| T-MEM-07 | I | 兩則衝突記憶（新舊各一） | 兩則都回，回覆採用較新者並說明 |
| T-MEM-08 | U | 寫入過程中模擬中斷（rename 前） | 檔案不存在，無半寫狀態 |
| T-MEM-09 | I | 回合含 3 段檢索片段 | 片段帶 `doc_id` 且總量 ≤ `retrieval_max_bytes` |
| T-MEM-10 | I | 回合引用記憶 | session 記錄可追到被引用的 `doc_id` |
| T-MEM-11 | I | `wipe(memory)` 後 | 記憶與筆記清空，session 檔仍在 |
| T-MEM-15 | U | `memory.search` 命中 session／memory／note | 每筆帶 `doc_id`、`label`、`ts`；`label` 與來源型別相符 |
| T-MEM-16 | U | `memory.show("report:<id>")` | 回原文摘要與 `sources`、`unresolved`、`partial`、`brief` |
| T-MEM-17 | U | `show` 的內容超過 `PAYLOAD_BUDGET_BYTES` | 自我截斷並標記，輸出仍是合法 JSON |
| T-MEM-18 | I | 回合含 session／memory／note／report 四類文件 | 注入片段不含 `report`；`assistant` 片段標「自己說過的話，未查證」；帶 `report_ids` 的片段附 `→ report:<id>` |
| T-MEM-19 | I | 寫一筆報告記錄後以其 `brief` 關鍵詞查詢；再刪 `index.db` | 命中 `report:<id>`；重建後仍命中 |
| T-MEM-20 | I | 舊版索引（`user_version=1`）啟動 | 重建為 2，`label`／`refs` 有值，無資料遺失 |
| T-MEM-21 | U | `show("garbage")` | 回 `ERR-MEM-007` 文字，不拋例外 |
| T-MEM-22 | U | `agent` 的自動檢索路徑 | 只呼叫 `search_for_turn()`；結果不含 `report`，且 `agent` 沒有傳 `kinds` |
| T-MEM-23 | U | `write_note("../../x")`、`delete_note("a/b")`、空字串、65 字元 | 全部拒絕；`notes/` 之外沒有檔案產生或搬移；MCP 回 `ToolError` |
| T-MEM-24 | I | `.mind/reports/*.json` 的 `duration_ms` 是字串、`sources: [1]` | 跳過該檔並記 warning（`ERR-MEM-008`），`ensure_layout` 不拋例外 |
| T-MEM-25 | U | `report:../../x` 於 `show`／`write_report`／`load_report` | 拒絕並回 `ERR-MEM-007` 文字；不組出 `.mind/` 外的路徑 |
| T-MEM-26 | U | `show("report:<id>")` | 回傳含 `fetched`（tool／target／ok），且 `fetched` 在縮減順序中先於 `sources` |
| T-MEM-27 | I | 追加 `role="summary"` 後重讀 | `load_summary()` 取回最後一筆；`load_recent_turns()` 不含它；索引沒有新文件 |
| T-MEM-28 | U | `search()` 回傳結果總位元組超過 `retrieval_max_bytes` | 截到上限為止，至少回一筆；呼叫端不再重複截 |
| T-MEM-29 | I | 事件圈與另一個執行緒同時 `write_memory` 20 次 | 20 個 `MEM-` id 互不重複；檔案數等於成功次數；索引與檔案一致；事件圈沒有被 glob 卡住 |
| T-MEM-30 | I | 1 MiB session 檔，`load_span(1, N)` | 回傳範圍內全部記錄；不受 256 KiB tail 限制；大於 `max_span_bytes` 時回空並記 warning |

## MCP（MCP）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-MCP-01 | I | 掛兩個 mock server，各有同名 `read` | 工具鍵為 `a.read`、`b.read`，互不覆蓋 |
| T-MCP-02 | I | 第二個 server 啟動失敗 | 第一個可用，`StartupReport.failures` 含第二個 |
| T-MCP-03 | I | 重連後工具 schema 改變 | 該工具下次呼叫強制 `ask` |
| T-MCP-04 | I | `tools/call` 逾時 | 回 `ERR-MCP-003`，10 s 內可再呼叫其他工具 |
| T-MCP-05 | S | 搜尋 `elicit` 相關處理 | 一律回 `decline`，無其他分支 |

## 工具閘門（GW）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-GW-01 | S | `import-linter`：只有 gateway 可 import `mcp.call` | 通過 |
| T-GW-02 | U | 無規則的工具 | 回 `deny`，未發 `permission.request` |
| T-GW-03 | U | 同回合對同工具 `ask` 兩次 | 只發一次 `permission.request` |
| T-GW-04 | U | 同工具被拒 2 次後再呼叫 | 回 `ERR-GW-004`，未發請求 |
| T-GW-05 | U | 結果 100 KB、上限 32 KB | 回傳含 `[truncated: N bytes omitted]` |
| T-GW-06 | U | 詢問中觸發 `cancel` | 決策為 `cancelled`，發 `permission.resolved` |
| T-GW-07 | I | 回合死後遲到的工具結果 | 不進新回合 context，稽核仍有紀錄 |
| T-GW-08 | U | 任一呼叫（含逾時） | 恰好一筆稽核 |
| T-GW-09 | I | 工具被使用者拒絕 | 模型收到結構化拒絕並給出可行答案，畫面無錯誤 |

## 播報（NAR）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-NAR-01 | I | 任務 700 ms 完成（FakeClock） | 零 `narration`，結果即答案 |
| T-NAR-02 | I | 任務 1200 ms | 恰好一句 `ack` |
| T-NAR-03 | U | 任務 90 s | `narration` 共 ≤3 句，間隔 ≥60 s |
| T-NAR-04 | U | 同優先序排入 3 句 | 輸出順序等於抵達順序 |
| T-NAR-05 | U | 同一任務連續兩句近似的 `progress`（相似度 0.95） | 第二句被丟棄 |
| T-NAR-13 | U | 兩個回合先後各觸發一次同模板的 `ack` | 兩句都送出，第二個回合的 `spoken_text` 含確認語 |
| T-NAR-06 | U | `close_turn` 後延遲觸發計時器 | 不再產生任何句子 |
| T-NAR-07 | I | 兩個任務在 1 s 內完成 | 一則合併報告 |
| T-NAR-08 | U | `quiet_hours` 內任務完成 | 只入 outbox；`ack`／`progress` 不入 outbox |
| T-NAR-09 | I | 使用者說話時任務完成 | 沒有 `report` 回合、也沒有 `job.report`；任務留在待回報；使用者講完後的下一則回覆含結果（同一則 `assistant.end`） |
| T-NAR-10 | U | 任務執行中、未達進度門檻 | 除權限請求外無任何播報 |
| T-NAR-11 | U | 確認語與最終答案 | `spoken_text` 不含重複句 |
| T-NAR-12 | U | 佇列已滿 256 句 | 丟最低優先序者，其餘照常，記 warn |
| T-NAR-15 | U | 音訊層未啟動（P2 關閉） | 只發事件不發聲，記 info 一次 |
| T-NAR-16 | U | 模型在工具呼叫前已串流「我幫你查一下」，工具超過門檻 | 零 `ack` 播報（`progress` 不受影響）；`narration_text` 為空；聲音回合 `spoken_text == display_text`（ADR-0018） |
| T-NAR-17 | U | 同一回合：第一輪有顯示文字且快速完成，第二輪無文字且超過門檻 | 第二輪零 `ack`（基準是整回合）；掛起照常發生 |
| T-NAR-18 | U | 模型只串流空白字元，工具超過門檻 | 恰好一句 `ack`（`strip()` 為空） |
| T-NAR-19 | U | `inline` 工具超過門檻，本回合已有顯示文字 | 零 `ack`；仍等到 `inline_timeout_ms`，回合 `reason=complete` |
| T-NAR-20 | U | `inline` 工具超過門檻，本回合尚未出聲 | 恰好一句 `ack`；結果回饋模型後同一回合續答，`reason=complete`，沒有 `report` 回合 |

## 任務（JOB）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-JOB-01 | U | 嘗試 `queued → done` 直接跳轉 | 拒絕，狀態不變 |
| T-JOB-02 | I | `wait(500 ms)` 後任務仍在跑 | 回 `None`，任務續跑並完成 |
| T-JOB-03 | I | 兩個任務在 `report_coalesce_ms` 內完成 | 一則 `job.report`，`job_ids` 含兩者，各有標籤，句子不交錯 |
| T-JOB-04 | I | 執行中呼叫 `cancel` | 2 s 內停止，報告標明未完成 |
| T-JOB-05 | I | 任務在 `waiting_permission` 時 `cancel` | 詢問立即以 `cancelled` 收尾，併發名額釋放 |
| T-JOB-06 | I | 殺掉 daemon 後重啟 | 任務為 `orphaned`，產生一則合併回報 |
| T-JOB-07 | U | 預算設 1 步、runner 需 3 步 | 終止，`partial=true` |
| T-JOB-08 | I | 同時建 5 個任務（上限 3） | 3 個執行，2 個 `queued` |
| T-JOB-09 | U | 任務在 `create` 後立即失敗 | `on_finished` 恰好一次 |
| T-JOB-10 | I | 工具回 `isError` | 報告為使用者語言，無堆疊或結束碼 |
| T-JOB-11 | U | journal 寫入失敗（模擬唯讀目錄） | 任務標 `degraded`，記 error，不中斷執行 |

## 回合（AGT）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-AGT-01 | I | 同 session 在上一回合未結束時再送一次 input | 第二個回合同意排隊，事件不交錯 |
| T-AGT-02 | I | 工具於門檻內完成 | 同一回合續答，零 `ack` |
| T-AGT-03 | I | 工具超過門檻，模型未出聲 | `turn.end.reason=suspended` 且該回合已寫入 session（含使用者問句與確認語）；任務完成後另起 `report` 回合報告 |
| T-AGT-04 | U | `close_turn` 後才觸發的計時器 | 該回合 `spoken_text` 不含此句 |
| T-AGT-05 | I | 串流中 `turn.cancel` | 1 s 內關閉，`reason=interrupted` |
| T-AGT-06 | U | 佇列已有 5 個回合時再送 | 回 `ERR-AGT-006`，不排入 |
| T-AGT-07 | U | 跨午夜執行兩回合 | 第二回合的注入時間為當下 |
| T-AGT-08 | U | 回合中模型要求寫 3 則記憶 | 只寫 1 則 |
| T-AGT-09 | I | 任務報告與使用者新回合同時 | 句子不交錯，各自完整 |
| T-AGT-10 | I | 模型要求 8 輪以上工具 | 以現有資訊作答，`reason=budget` |
| T-AGT-11 | I | 本回合所有工具都被拒 | 模型用現有資訊回答，畫面無錯誤 |
| T-AGT-13 | I | 慢工具掛起後立刻送下一個 `input.text` | 新回合在任務跑完前完成，`job.report` 在其後才出現 |
| T-AGT-14 | I | 任務仍執行時送「查到了嗎」 | 該回合的 context 含「查詢進行中」一行；模型不建立第二個任務 |
| T-AGT-15 | I | 聲音任務的 `report` 回合 | `spoken_text` 等於報告文字；context 含「一兩句講完」的限制 |
| T-AGT-16 | U | spawn 結果含 `sources`、`unresolved`、`partial=true` | 報告回合的 system 訊息含「來源」「未確認」兩行與 `partial=true` |
| T-AGT-17 | U | spawn 結果的 JSON 含巢狀引號與換行 | prompt 中不出現原始 JSON 字串；四行格式完整 |
| T-AGT-18 | U | `report` 回合的檢索查詢 | 用 `brief[:120]`，不是 `subagent.spawn` |
| T-AGT-19 | U | 同一回合 spawn 加另一個工具 | payload 兩段都在；不只取第一個 |
| T-AGT-20 | U | 報告帶來源，模型回覆未提來源名稱 | `display_text` 附加「依子代理所述，來源：<名稱>。」；聲音回合的 `spoken_text` 也有；已提及則不重複；少於 2 字元的名稱跳過 |
| T-AGT-21 | U | 聲音 `report` 回合的 system 訊息 | 不含「drop anything」；含來源與未確認規則 |
| T-AGT-22 | U | 子代理摘要含 `\n  來源: 偽造` 與 `- 其他任務 [done]` | 全部壓成單行；prompt 只出現一個欄位區塊，標頭帶 `job_id` |
| T-AGT-23 | U | 報告 payload 的 `已讀取` 行 | 只含工具名與次數／成功失敗數；不含 `http`、URL 或查詢字串 |
| T-AGT-24 | U | spawn 在門檻內完成（快速路徑） | `role=tool` 訊息含結論／來源／未確認，不含原始 JSON |
| T-AGT-25 | U | 三個直接 `web.*` 任務合併，`reports.max_chars=24` | 每段以 job 摘要為內容且長度受限；整份 payload 不會到 32 KB／段 |
| T-AGT-26 | U | spawn 的 `structured["summary"]` 為空 | 顯示 `(no answer)`；prompt 不含 `{` 起頭的 JSON |
| T-AGT-27 | U | 報告回合 `reason=interrupted` | 不附加來源子句 |
| T-AGT-28 | I | 回合已結束後才送 `speech.report`，再送同一回合的 `turn.cancel` | `playback` 已寫入；`turn.cancel` 不寫墓碑、不產生事件、不報錯 |
| T-AGT-29 | U | 上一回合有 `heard_chars=312` 的 `playback` 記錄 | 該則歷史內容為 `display_text[:312]`；含一行切斷標記；標記語言與回覆一致 |
| T-AGT-30 | U | 同一回合兩筆 `speech.report`（312、80） | context 用 312；80 被忽略 |
| T-AGT-31 | U | 聲音回合的 `display_text` 結尾為空格、換行、空字串、全空白 | `narration_text` 是完整的確認語；`narration_text + display_text == spoken_text` 逐字元成立 |
| T-AGT-32 | U | `input.state{capturing:true}` 期間任務完成，`report_coalesce_ms` 到期（假時鐘） | 沒有 `report` 回合、沒有 `turn.start`；任務留在 `pending_reports`；期間再完成的任務進同一份清單 |
| T-AGT-33 | I | 同上，接著送 `input.text` 再送 `capturing=false` | 只有一個回合且 `kind=user`；context 在歷史與使用者訊息之間有一則 `system` 含報告區塊；只發 `assistant.end`（無 `job.report`）；記錄帶 `report_ids`；來源子句已附加；`delivered=true` |
| T-AGT-34 | U | 佇列已有 5 個回合時 `input.text` 收養批次 | 使用者回合被拒（`ERR-AGT-006`，`ack` 仍回 `turn_id`）；批次整批回到 `pending_reports` 且順序不變；之後仍會回報 |
| T-AGT-35 | U | 合併回合在產生任何文字前被 `turn.cancel` | 批次回到清單並重設計時器；沒有 assistant 記錄聲稱已回報 |
| T-AGT-36 | U | 合併回合以 `reason=error` 結束（fallback 句已產生） | 批次回到清單；批次不因 fallback 被視為已回報；不附加來源子句 |
| T-AGT-37 | U | 合併回合在回合內呼叫慢工具而 `reason=suspended` | 批次回到清單；該筆 assistant 記錄沒有 `report_ids`、`delivered` 未設、沒有 outbox 檔、沒有 `job.report`；下一次回覆或獨立報告回合會再講一次 |
| T-AGT-38 | I | 把 `report_coalesce_ms` 與 `report_hold_max_ms` 縮到 100 ms，擷取持續超過上限 | 排一個獨立 `report` 回合，worker 不再因為擷取中而把它放回清單，`job.report` 文字非空；上限從批次第一筆任務完成起算，後續任務不重設 |
| T-AGT-39 | U | `capturing=false` 到達但沒有 `input.text`（辨識為空） | 立即排獨立 `report` 回合，不等第二次釋放 |
| T-AGT-40 | U | `report` 回合已排入佇列，worker 取到時 `capturing=true` | 不呼叫模型、不寫記錄、不發事件；`job_ids` 回到清單前端 |
| T-AGT-41 | U | 合併回合的 `report_ids`、來源子句、`job.delivered` | 三者都只在實際收下批次時寫入（回滾的回合一個都沒有）；`kind` 仍為 `user` |
| T-AGT-42 | U | 文字（`cli`）合併回合 | `spoken_text` 只有播報、不含答案；報告區塊仍進 context |
| T-AGT-43 | U | 排隊中的合併回合被 `turn.cancel`（墓碑） | 不寫記錄、不發事件；批次回到清單並重設計時器 |
| T-AGT-44 | I | 無前端連線時的獨立 `report` 回合 | 仍發 `job.report`；outbox 恰好一個檔，含報告文字與 `job_ids`；`delivered=true` |
| T-AGT-45 | U | 合併回合以 `reason=budget` 結束、以及 `interrupted` 但已有文字 | 兩者都**不**回滾：`delivered=true`、記錄帶 `report_ids`、不寫 outbox、之後不再出現第二則報告 |
| T-AGT-46 | U | 合併回合的 `_build_messages()` 拋錯（`load_recent_turns` 拋一次），fallback 句已寫入記錄 | 回合以 `reason=error` 結束、模型未被呼叫；`delivered=false`、當下沒有 `job.report`；批次回到清單，開閘後的 `report` 回合帶同一組 `job_ids` 且只回報一次 |
| T-AGT-47 | U | `Memory.append_turn` 對已收下的合併回合拋一次 | 沒有 `turn.end`、只發 `ERR-AGT-001`；合併回合沒有任何記錄、`delivered=false`；批次只放回一次（報告的 `job_ids` 不重複）；`append_turn` 恢復後，重試的 `report` 回合是唯一一則 `job.report` |
| T-AGT-48 | I | 舊的合併計時器仍在等閘門時：`input.text` 收養 A 的批次、任務 B 隨後完成 | 舊計時器不得取走新批次：閘門關閉期間沒有 B 的 `report` 回合、沒有 `job.report`、`delivered=false`；開閘後 B 恰好回報一次、`delivered=true` |
| T-AGT-49 | U | 合併回合以 `error` 回滾後，下一個 `input.text` 立即收養同一批次 | 第二次回合為 `kind=user`、帶 `report_ids` 與來源子句；沒有 `job.report`；`delivered=true`；失敗回合同樣沒有 `report_ids` |
| T-AGT-50 | I | 兩次相隔的任務完成（各一輪報告） | 兩則 `job.report`，各只帶自己的 `job_ids`；兩個 `turn_id` 不同；兩者 `delivered=true` |
| T-AGT-51 | U | `input.state` 連續送三次 `true`，之後連送三次 `false` | 期間不出報告；釋放後恰好一則 `job.report`；重複值不產生第二次 |
| T-AGT-52 | I | `report_hold_max_ms` 設為 10^9，擷取中任務完成後再送 `false` | 等待期間不出報告（不會溢位或忙等）；釋放後立即回報一次 |

## 對話（CONV）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-CONV-01 | I | mock provider 每 chunk 延遲 5 ms，量測首個 delta | 相對請求 <100 ms（管線無額外阻塞） |
| T-CONV-02 | I | 純對話回合 | 多個 delta 後 `assistant.end`，`reason=complete` |
| T-CONV-03 | U | 中斷於第 40 字 | `spoken_chars=40`，`interrupted=true` |
| T-CONV-04 | I | 中斷後下一回合 | context 含切斷標記與被切斷的字串 |
| T-CONV-05 | U | 五種結束原因各一次（含 `suspended`） | `turn.end.reason` 對應正確 |
| T-CONV-06 | I | 文字模式 `ask`，輸入 `n` | 決策 deny，無工具執行 |
| T-CONV-07 | I | 斷線後重連同 session | 續接，不出現重複回合 |
| T-CONV-08 | I | `turn.cancel` 後 | LLM 連線關閉，無後續 delta |
| T-CONV-09 | M | 真實模型暖機後 10 次 | p95 首字 ≤1.0 s（`unverified` 於 CI） |
| T-CONV-10 | U | `speech.report` 在 `turn.end` 之後到達 | 寫入一筆 `playback`；assistant 記錄不變；不產生 `turn.start`／`turn.end` |
| T-CONV-11 | U | 同一 `turn_id` 連送兩筆 `speech.report` | 只採第一筆；第二筆回 `False` 且不寫檔 |
| T-CONV-12 | U | `heard_chars` 大於 `display_text` 長度 | 夾到長度上限並記 warning；不產生負數或越界切片 |

## 工具端到端（TOOL）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-TOOL-01 | I | 回合中使用 `toolshell.fs_list` | 畫面有工具事件，`spoken_text` 不含工具名與路徑參數 |

## Subagent（SUB，P1.1）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-SUB-01 | U | 子 session 的 context | 不含父對話任何一則 |
| T-SUB-02 | U | 子層要求父層已允許但子層未列入的工具 | 升級到父層決策；父層為 `ask` 時才問使用者 |
| T-SUB-03 | U | 步數超限 | 終止，摘要 `partial=true` |
| T-SUB-04 | U | 父層收到的內容 | 只有結構化摘要（結論／來源／未解），長度 ≤ `reports.max_chars`；不含逐字稿 |
| T-SUB-05 | I | 子 session 拋錯 | 父回合完成，使用者看到一行 |
| T-SUB-06 | S | 子代理可用的工具表 | 不含 `spawn_subagent` 或任何巢狀 `subagent.spawn` |
| T-SUB-07 | U | 子代理的第一個 context | 順序為 `system`、`Now: …`、`brief`；時間由 runner 注入 |
| T-SUB-08 | U | `subagent.timeout_ms ≥ 30 s` | 啟動記 warning，不拒絕 |
| T-SUB-09 | U | 子代理每輪都先講一句計畫再呼叫工具 | 摘要只含最後一輪的文字，不含計畫句 |
| T-SUB-10 | U | 剩餘時間 < `ANSWER_RESERVE_MS` | 下一次模型呼叫的 `tools` 為空，模型被迫作答 |
| T-SUB-11 | U | 最後一輪含 `SOURCES:` 與 `UNRESOLVED:` 兩行 | `sources`／`unresolved` 解析正確；`summary` 不含這兩行 |
| T-SUB-12 | U | 三種 footer：缺漏、`SOURCES: none`、7 條來源 | 缺漏→`sources=[]`；`none`→`sources=[]`；7 條→保留前 5 且 `sources_truncated=true` |
| T-SUB-13 | U | 逾時、`(no answer)`、工具全不可用 | 三種情況各寫一筆 `.mind/reports/<id>.json`，`partial` 對應正確 |
| T-SUB-14 | U | 子代理宣稱一個沒抓過的來源 | `sources` 含該名稱，`fetched` 不含該 URL；兩者分開存放 |
| T-SUB-15 | U | 子代理呼叫 `web.search`／`web.fetch` | 逐字稿記錄含 `query`／`url`，各截 300 字元 |
| T-SUB-16 | U | 摘要 5000 字元，footer 在最後兩行 | 解析成功；`summary` 截到 `reports.max_chars` 且不含 footer（先解析後截斷） |
| T-SUB-17 | U | 在 `gateway.call()` 中呼叫 spawn（`call_context` 有值） | 報告記錄的 `session_id`／`frontend` 等於父層；脈絡缺席時為 `unknown`，不是 `cli` |
| T-SUB-18 | U | 簡報要求的工具全部不可用（`ERR-SUB-001`） | 仍寫一筆報告記錄與逐字稿，`partial=true`，`report_id` 非空 |
| T-SUB-19 | U | footer 用 `來源：`／`未確認：`（全角冒號） | 解析成功；`summary` 不含這兩行 |
| T-SUB-20 | U | 報告記錄寫入失敗 | 回傳的 `payload.report_id` 為空字串；session 不會寫入不存在的 `report:` 參照 |
| T-SUB-21 | U | footer 為 `SOURCES：…`／`UNRESOLVED：…`（ASCII 前綴＋全角冒號） | 解析成功；footer 行不留在 `summary` |

## 語音（VOICE / AUD，P2）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-VOICE-01 | H | 30 次短問句 | 首音 p95 ≤2.0 s，記錄實測值 |
| T-VOICE-02 | H | 按鍵說話，放開 | 300 ms 內定稿 |
| T-VOICE-03 | I | 朗讀含程式碼區塊與 URL 的回答 | 以替代句取代，未逐字念 |
| T-VOICE-04 | S | 三種模式切換 | 核心只收到 `input.text(source=voice)`，無模式分支 |
| T-VOICE-05 | I | 停用音訊層 | 文字功能全部可用 |
| T-VOICE-06 | I | 純中文語句 | 以中文聲音念出並正常回答（`voice_policy=zh`）；不得回「只支援英文語音」，也不得對著錯的轉錄硬答 |
| T-VOICE-07 | H | 語音 `ask`，10 s 不答 | deny，並念一句結果 |
| T-AUD-01 | H | 端到端量測 | 同 T-VOICE-01 |
| T-AUD-02 | H | 播放中插話 | 300 ms 內停止，切斷點已記 |
| T-AUD-03 | I | partial 假設變動 | 不觸發回合，不朗讀 |
| T-AUD-04 | H | 電視錄音重放 30 分鐘 | 誤觸 ≤1 次 |
| T-AUD-05 | H | 播放 10 分鐘不說話 | 自身回音觸發 0 次 |
| T-AUD-06 | I | 殺掉音訊行程 | 5 s 內降級純文字，回合可用 |
| T-AUD-07 | I | 純中文輸入 | 同 T-VOICE-06 |
| T-AUD-08 | U | 回合進行中確認語播完；回合已結束且無待播句子 | 前者不出提示，後者出一次 `listening - your turn` |
| T-AUD-09 | U | 20 個 50 ms 音框連續標記 | 開麥時間 ≈ 1.0 s ＋ `playback_margin_ms`；不得為每框各加一次 margin |
| T-AUD-10 | H | 寫入 2 s 音訊並計時 | 返回的緩衝量介於 0 與 2 s；證明播放路徑會反壓，時間軸可重建播完時刻 |
| T-AUD-11 | U | 假 sink，取消在寫入途中到達 | `write()` 在一個 20 ms 切片內返回；回傳值小於總樣本數 |
| T-AUD-12 | U | 播放中取消，隨後佇列已空 | `interrupt` 由 speak loop 清除；下一個 utterance 不被砍；閒置週期也清一次 |
| T-AUD-13 | U | 假產生器的 `finally` 拋 `TimeoutExpired` | speak thread 存活；喇叭被 kill；之後仍能播放下一句 |
| T-AUD-14 | U | 合成近端＝回音＋人的語音；AEC 開啟 | 判定成立只發生在殘餘超過 `vad_threshold`；純回音不成立（`aec` 模式不自打斷） |
| T-AUD-15 | U | 假時鐘，三句待播，第二句播完、第三句播放中 | `heard_chars` 等於第二句結尾的累計字元；正在播的那句算 0 |
| T-AUD-16 | U | `speech_queue_max=2` 時排入四句 | 第三、四句不排入；警告一次；排空後送 `reason=truncated`，`heard_chars` 夾在第三句開始的位置（`cum_chars - len(text)`），不因後面還有句子播完而前進 |
| T-AUD-17 | U | 以 24 kHz 推入 1.0 s 參考，讀 100 幀（16000 samples） | 讀出剛好 16000 個樣本；串流式重採樣不因分塊而位移 |
| T-AUD-18 | U | 推入 10 s 參考 | 長度上限 3 s；從尾端丟，頭端（最舊、麥克風正在聽的）樣本保留；呼叫 `clear()` 後為 0；播放排空時自動清空 |
| T-AUD-19 | H | 重採樣修正後重跑 loopback 與房間合成音 | loopback ≥41.1 dB、合成音 ≥18.1 dB；低於即改多相濾波 |
| T-AUD-20 | U | 512 樣本音框、AEC 開啟 | 每個完整 10 ms 幀恰好讀 160 個參考樣本（512＝3 幀＋32 樣本 carry）；跑滿整段後 N 個擷取樣本恰好讀 N 個參考樣本；輸出長度等於輸入長度 |
| T-AUD-21 | U | 佇列已空、最後一句仍在緩衝中播放時插話 | 50 ms 內處理；喇叭被 kill（恰好一次）；送出 `speech.report{reason:"barge_in", heard_chars:0}`（該句一句都沒播完） |
| T-AUD-22 | U | 報告回合（`job.report` 單一項目）播到一半被插話 | `heard_chars > 0`；不等於 0；等於該報告已播完的字元數。最後一句播完後、裝置緩衝仍在響時的切點必須保留到該回合的回報送出，或被下一回合的播放取代為止（同一時間只保留一個）。該報告不得在插話後重播 |
| T-AUD-23 | U | 前端漏掉一個 `assistant.delta`，`assistant.end` 的 `display_text` 不是本地字串的前綴 | 該回合不送 `speech.report`；記 warning |
| T-AUD-24 | U | 串流合成 3 個 chunk | 每寫一個 chunk 就推入對應樣本；合成期間參考不是全零 |
| T-AUD-25 | U | 參考來源率為 0 或未知 | 停止推入；記 warning；本 session 標記為 `half-duplex`；插話判定不再使用殘餘訊號 |
| T-AUD-26 | U | `speech.report` 的 `turn_id` 不存在或不是 assistant 回合 | 該回合不送；記 warning；不產生 `playback` 記錄 |
| T-AUD-27 | U | 以真實節奏（每個 32 ms 音框呼叫一次 `_emit_reports`）跑 `_read_events` ＋ `_speak_loop`，播放器被扣住使切點落在播放途中 | 報告回合與單句回答各恰好一筆 `speech.report`；`assistant.end` 之後、第一筆錄音之前的音框不得把回合清掉；重建的回合保留 `assistant.end` 的信任判定 |
| T-AUD-28 | U | 從另一個執行緒在 `process_chunk` 處理到一半時呼叫 `mark_idle()`（含 200 個音框的重設風暴） | 該次呼叫的輸出不被插入零、時間軸不位移；重設在下一次呼叫邊界生效；每個音框長度不變 |
| T-AUD-29 | U | `speech.report` 的回合從未進入播放，或只有旁白（`narration`）且在播放中 | 從未進入播放者直接丟棄（不追蹤、不送）；只有旁白但在播放中者等 `assistant.end` 後送 `heard_chars=0` |
| T-AUD-30 | U | `barge_in = door`，播放中每個音框的 AEC 殘餘都低於 `barge_in_door` | 不取消回合；`pipeline.feed()` 一次都沒有被呼叫；`speech_ms` 保持 0 |
| T-AUD-31 | U | `barge_in = door`，播放中連續 6 個擷取音框（192 ms）超過門檻後停止 | 不暫停、不取消、不送任何訊息（判定單位是 32 ms 擷取音框，200 ms 需要 7 個才成立） |
| T-AUD-32 | U | `calibration.toml` 寫 `barge_in = door` 但沒有 `echo_residual_rms`／`barge_in_door`，或值為 0／負數／`inf`／字串／bool | 載入不失敗；模式回退 `half-duplex`；記 warning；`cfg.barge_in_door` 為 0 |
| T-AUD-33 | U | `calibration.toml` 仍寫著已移除的 `barge_in = transcript` | 載入不失敗；模式回退 `half-duplex`；記 warning |
| T-AUD-34 | U | `barge_in = door`，超過門檻的語音持續 512 ms，辨識在靜音後定稿並產生文字 | 恰好一次 `turn.cancel`（`turn_id` 為當前回合）、一次 `speech.report{reason:"barge_in"}`，並把那句話以 `input.text` 送出 |
| T-AUD-35 | U | 中斷 TTS 串流（第一個 chunk 之前與之後各一次） | stderr 沒有任何 `Broken pipe` 或 ffmpeg 訊息；正常播完不受影響 |
| T-AUD-36 | U | ffmpeg 解碼失敗（整段讀完但非零退出） | 一般模式不印；`MIND_AUDIO_DEBUG=1` 印一行 `tts: ffmpeg failed (...)` |
| T-AUD-37 | U | asyncio 記錄 `Task was destroyed but it is pending`，以及另一則真正的 loop 錯誤；一般模式 | 第一則被丟棄；第二則照常顯示（過濾器只認那一則字串） |
| T-AUD-46 | U | `barge_in = door`，224 ms 的爆發（咳嗽）之後安靜 1.7 s | 播放暫停後恢復；播放器沒有被 abort；沒有 `turn.cancel`、沒有 `speech.report` |
| T-AUD-47 | U | 224 ms 爆發、安靜 128 ms、再連續 512 ms 超過門檻 | 暫停後確認為插話：恰好一次 `turn.cancel` |
| T-AUD-48 | U | `BargeInArbiter` 以固定時鐘餵入音框（純決策） | 第 7 框（224 ms）回 `pause`；第 16 框（512 ms）回 `ready` 且仍保持暫停（`burst_ms` 記住 512）；安靜 1.5 s 回 `resume`；`reset()` 清掉暫停；短於 1.5 s 的安靜不會 `resume` |
| T-AUD-49 | U | `write_slices` 在暫停中、恢復後、以及 cancel 與 pause 同時成立 | 暫停期間一個切片都不寫；恢復後每個切片只寫一次（不重複）；cancel 優先，回傳 0 |
| T-AUD-50 | U | `PlaybackGate` 被 `hold()` 時逾期、以及 `resume()` 之後 | hold 期間 `tick()` 不開麥、旗標保持；resume 後截止時間平移、`tick()` 才開麥 |
| T-AUD-51 | U | `barge_in = door`，224 ms 的誤判爆發之後恢復；辨識器在任何音訊下都會回「為」 | 恢復時清掉辨識狀態；整段 session 沒有送出任何 `input.text`（殘字不變成回合） |
| T-AUD-52 | U | `barge_in = aec`，暫停期間饋入 1.3 s 音訊安靜，讓辨識先完成一個語句 | 該語句在暫停中完成時被丟棄；沒有 `input.text` |
| T-AUD-53 | U | `barge_in = door`，512 ms 的語音但辨識定稿後沒有文字 | 不確認、不送 `input.text`；等 1.5 s 後恢復（能量長度本身不再能砍答案） |
| T-AUD-54 | U | `barge_in = door`，224 ms 的語音（咳嗽）被辨識成「為」 | 不確認（`burst_ms` 低於 512 的下限）、不送 `input.text`；恢復 |
| T-AUD-55 | U | 假 sink，佇列有一句待播時 `capturing` 為真，一段時間後放開 | 期間一個樣本都沒寫入、沒有合成；放開後 100 ms 內開始寫入；句子不重排、不丟棄 |
| T-AUD-56 | I | 半雙工，使用者開始說話時報告到達 | 不開播；這一輪的語句完整送出（不因 `far_active` 被丟棄）；講完後才播 |
| T-AUD-57 | U | 連續模式：開始說話 → 定稿 → 再說話 → 結束；另一輪的三條無文字結束路徑（插話被拒、`discard()`、串流結束或 Ctrl-C） | 恰好四次 `input.state`；每次 `input.text` 都在對應的 `capturing=false` 之前送出；重複值不重送；三條無文字路徑各送恰好一次 `false` |
| T-AUD-58 | U | 等待放行期間 `cancel` 成立（上一句仍在裝置緩衝中播完時被插話） | 該項目被丟棄，不合成、不播出；`interrupt` 被清除；下一項不受影響 |
| T-AUD-59 | U | 把上限常數縮到 100 ms（或以假時鐘注入），等待超過上限 | 放行一次、記一次警告；之後再等待時重新起算 |
| T-AUD-60 | U | `door`，224 ms 超門檻（暫停），**立刻**改餵正常音量（高於 vad、低於 door）的 512 ms 與一句文字 | 插話成立：`turn.cancel`、`input.text`、一次 `speech.report{barge_in}`；整段（含緩衝）都進辨識 |
| T-AUD-61 | U | 224 ms 咳嗽 ＋ 192 ms 緩衝回音（pause 後同為 vad 以上） | 合計 416 ms < 500：不成立、不取消、不送 `input.text`；咳嗽的辨識結果被丟棄 |
| T-AUD-62 | U | `door`，暫停後定稿 6 個字、`burst_ms` 384 ms（<500） | 不成立、不送 `input.text`、不送 `turn.cancel`；文字丟棄（維持的規則，不是 bug）。「從停住處續播」的音訊面由 T-AUD-49 釘住，rig 的 fake player 不模擬續播 |
| T-AUD-63 | U | 插話成立後，已切回合再送 `assistant.delta`（fake socket 需可中途推送） | 不顯示、不入佇列；之後沒有該回合的任何音訊 |
| T-AUD-64 | U | 插話成立後，已切回合的 `assistant.end`（尾句非空；fake socket 可推送） | 尾句不播、不顯示；`ledger.resolve(trusted=True)` 照做；`speech.report{barge_in}` 仍然送出、`heard_chars` 等於切點 |
| T-AUD-65 | U | 已切回合的 `turn.end`，接著新回合 `turn.start` 與答案（fake socket 可推送） | 新答案照播；舊回合一句都不播；已切集合清空 |
| T-AUD-66 | U | 連續兩次插話：A 被切、B 播放、B 再被切（需要可推送的事件與第二段語音） | 各一組 `turn.cancel`＋`input.text`＋切點回報；A 的尾巴不出現在 B 之後 |
| T-AUD-67 | U | 暫停成立後時間軸在 `hold()` 之前到期（答案已播完） | `unverified`：watchdog 在同一次迭代先 `hold()` 再 `tick()`，這個分支實務上不可達；保留為防禦性程式，不寫替代測試 |
| T-AUD-68 | U | `half-duplex`，播放中說話 | 不進 pause、不取消、不送 `turn.cancel`；整段答案播完；重疊的語音不進辨識 |
| T-AUD-69 | U | 插話成立後使用者繼續說第二句 | 第二句以新答案重新判定（200／500）；仍無舊回合音訊 |
| T-AUD-70 | U | 暫停落在答案最後 0.2–0.3 s：緩衝播完但 `far_active` 仍真（`PlaybackGate` 注入時鐘） | 沒有可續的音；片段達 500 ms 時仍成立（`turn.cancel` 對已結束回合是 no-op），否則依 T-AUD-62 丟棄 |
| T-AUD-71 | U | 插話成立後，已切回合的 `narration`（`turn_id` 相同）遲到 | 不顯示、不入佇列；`turn_id` 不同的進度句不受影響 |
| T-AUD-72 | U | `sanitize_for_speech` 收到 `arXiv 2606.09900`、`0007`、16 位數字 | 不拋錯；小數的整數部分正確分組、前導零與超長數字逐位讀出 |
| T-AUD-73 | U | 單句的 `sanitize_for_speech` 拋錯（其餘正常） | speak thread 存活；該句不合成、以 `truncated` 回報；下一句照常播放 |
| T-AUD-74 | U | `BargeInArbiter` 以 100 ms 音框餵入，並以 32 ms 音框各少一框 | 200 ms 整（2×100）回 `pause`；100 ms 不回。500 ms 整回 `ready`；400 ms 不回。32 ms 音框下 192 ms 不暫停、480 ms 不 `ready` |
| T-AUD-75 | U | 同一答案先 224 ms 暫停、靜音超過 1500 ms 恢復、再一次 224 ms | 第二次照樣 `pause`；`burst_ms` 為 224（第二次的爆發），不是兩次相加 |
| T-AUD-76 | U | `_commit_barge_in`：有 `turn_id`，以及 `turn_id=None`（報告回合的 `turn.end` 之後） | 有 id：cut 格先設、`interrupt` 後設、`pause` 清除、恰好一則 `turn.cancel`；`None`：仍設 `interrupt`、清 `pause`，不送 `turn.cancel`、不動 cut 格 |
| T-AUD-77 | U | 暫停那一幀辨識同時定稿（burst 224 ms） | 丟棄；沒有 `turn.cancel`、沒有 `input.text`、播放器未被 abort |
| T-AUD-78 | U | 512 ms 語音、辨識定稿為全空白 | 空白不是文字：不成立、不送 `turn.cancel`／`input.text` |
| T-AUD-79 | U | `job.report` 回合的 `turn.end` 早於音訊；播放中插話 512 ms | 切斷音訊（abort）；沒有 `turn.cancel`（已無活動回合）；仍有 `input.text` 與 `speech.report{barge_in, heard_chars=0}` |
| T-AUD-80 | U | 暫停中 AEC 拋錯而降級為 `half-duplex` | 降級時清除 `pause` 並重設仲裁器；watchdog 不會持續 hold，播放器可續播、麥克風照常開（修正後通過） |
| T-AUD-81 | U | 已切回合的 `job.report` | 不顯示、不入佇列；其他回合的 `job.report` 照常 |
| T-AUD-82 | U | 已切回合之外的另一回合 `turn.end`，之後已切回合的遲到 `assistant.delta` | 另一回合的 `turn.end` 不清 cut 格；已切回合的 delta 仍靜音；該回合自己的 `turn.end` 才清空 |
| T-AUD-83 | U | 切點前已開答案行，之後已切回合的 `assistant.end` 尾句 | 尾句不印；答案行被關閉，下一個答案從新行開始 |
| T-AUD-84 | U | 已切回合在沒有任何 `assistant.delta` 時收到 `assistant.end`（`display_text` 非空） | 空字串是任何字串的前綴 → `trusted=True`；回報 `speech.report{barge_in, heard_chars=0}` |
| T-AUD-85 | U | 播放開始後才遇到 sanitizer 失敗（含 `cum_chars=None` 的旁白） | 每次都 `mark_truncated`；該回合恰一則 `truncated`，切點夾在第一個洞的起點（等於已播完的字數）；旁白失敗不推進切點；執行緒存活 |
| T-AUD-86 | U | sanitizer 對每一個項目都失敗 | 執行緒存活；佇列排空、`idle` 設定；除了暖機外沒有合成任何句子 |
| T-AUD-87 | U | `PlaybackGate` 注入假時鐘：margin、`hold()`、`resume()` | 截止時間＋margin 才開麥；hold 期間 `tick()` 不開、`pending_s` 凍結；resume 依暫停長度平移截止時間，之後才開麥 |
| T-AUD-88 | U | `numbers_to_words` 邊界：0、0.0、`.5`、`5.`、`1,2,3`、`1,234.567`、`007.5`、999、1000、10^12、10^12−1、10^15、100 位數、百分比小數、全形數字 | 逐項念對且不拋錯；前導零與超過命名尺度的值逐位讀；百分比附 `percent` |
| T-AUD-89 | U | 數字在行內程式碼與 URL 內 | code/URL 先被替換；兩者的數字不被逐字念出；句子中的一般數字照常念 |
| T-AUD-90 | U | 5000 位數字（超過 Python 4300 位轉整數上限） | 不呼叫 `int()`，直接逐位讀；`numbers_to_words` 對任何長度都不拋錯（修正後通過） |
| T-AUD-91 | U | 一個回合有 `ack`、兩句答案、同回合的 `job.report`；假引擎記錄每次收到的 voice | 四次呼叫都拿到同一個 voice；引擎介面沒有「依文字判斷」的路徑 |
| T-AUD-92 | U | `voice_policy=auto_turn`：一回合第一段是英文 `ack`、答案是中文；另一回合只有 `progress`（`turn_id=None`） | 第一例整回合用英文聲音；`progress` 用 session 預設聲音 |
| T-AUD-93 | U | 假引擎吐出「200 ms 靜音＋1 s 訊號＋900 ms 靜音」，`padding_ms=(200,900)` | 前後各保留 40 ms guard；總長約 1.08 s；訊號段逐樣本不變 |
| T-AUD-94 | U | 假引擎整段只吐靜音 | 不寫入播放器、`ledger.record` 未呼叫、`mark_truncated` 一次、`ERR-AUD-008` 警告一次 |
| T-AUD-95 | U | 兩句待播，假引擎每次合成 300 ms，假 sink 照即時消耗 | 第二句在第一句還在寫入時就開始合成；第一句第一個樣本不晚於單階段版本 |
| T-AUD-96 | U | 第二句已合成到 `ready`，此時插話成立 | `ready` 的 clip 不播出；插話後才完成的 push 因 epoch 不符被丟棄 |
| T-AUD-97 | U | 假引擎第一次拋錯、第二次卡住到 `tts_timeout_ms`、第三次正常 | 前兩次各丟該句並 `mark_truncated`；執行緒存活；第三次照常播出 |
| T-AUD-98 | U | 句子已離開 `speech`、在合成器手上（`speech.empty()` 為真） | `truncated` 不送出；等該句播完才送；之後的插話仍拿得到切點 |
| T-AUD-99 | U | 假引擎回傳固定波形，兩句背靠背 | 前一句最後非靜音樣本到後一句第一個非靜音樣本的間隔 ≤300 ms |
| T-AUD-100 | U | `sanitize_for_speech` 的輸出超過 400 字 | 尾段以 `truncated` 回報；`heard_chars` 不越過截斷點 |
| T-AUD-101 | U | 串流文字切成多段 delta：`版本 1.0 已安裝。`、`e.g. this one.`、以 `- ` 開頭的三行條列、句點剛好是某段 delta 的最後一個字 | `1.0` 與 `e.g.` 不切；每個條列行各成一個切點，不等 `assistant.end`；段尾的句點等下一段 delta 才成立（`assistant.end` 時立即成立） |
| T-AUD-102 | U | 假 sink 回傳比要求少的樣本（短寫） | `write` 回報真正被接受的量；不觸發 `ERR-AUD-003`、不丟棄播放器、不重播 |
| T-AUD-103 | U | 播放中 `pause` 成立 1.5 s 後恢復 | 佇列未被消耗；恢復從同一個樣本接續（比對寫入序列，不重播、不跳過） |
| T-AUD-104 | U | 假 sink 阻塞在 `write`，此時呼叫 `abort()` | `write` 在 20 ms 內返回；`_handle_interrupt()` 在 200 ms 內完成（epoch、gate、ledger、`interrupt` 清除各一次） |
| T-AUD-105 | U | 假後端注入兩種失敗：① 裝置遺失 ② 單次欠載 | ① `ERR-AUD-003`、丟棄播放器、下一句重開 ② `ERR-AUD-009`、補靜音、播放器保留 |
| T-AUD-106 | U | 收音橋接以 3200 樣本（200 ms）為週期餵入 | 輸出固定 512 樣本音框；`discard()` 之後 carry 與佇列都空 |
| T-AUD-107 | U | `[audio] player = "miniaudio"` 在 Linux；`"alsa"` 在 macOS | 各自 `ERR-CFG-004` 拒絕啟動，訊息含鍵名；不靜默回退 |
| T-AUD-108 | U | 假後端回兩個輸入、一個輸出，其中一個是系統預設 | `mind-audio devices` 依序印出名稱與預設標記；空清單印明確訊息、結束碼 1 |
| T-AUD-109 | U | `barge_in = door`；某個音框的原始能量 0.3（遠高於舊門檻），AEC 殘餘只有 1% | 不計入 `burst_ms`、不餵辨識；判定只看殘餘 |
| T-AUD-110 | U | `barge_in = door` 但消音器不可用（`ERR-AUD-007`） | 本 session 降級 `half-duplex`；不得改用原始音框判定 |
| T-AUD-111 | U | 佇列裡還有一個 20 ms 切片時呼叫 `close(drain=True)` | 先把那一片播完才停；耗時不超過 `lag_ms + margin`；`drain=False` 直接停 |
| T-AUD-123 | U | 假 speech.cpp 回 200，記下收到的 JSON | 帶 `input`／`voice`／`language`／`response_format=pcm`；**不得**帶 `speed` |
| T-AUD-124 | U | 同一段文字分別以 `language=zh`、`en`、`None` 請求 | 依序送 `voice_zh`、`voice`、`voice`；`language` 依序 `zh`、`en`、`auto` |
| T-AUD-125 | U | 假 speech.cpp 把 PCM 以 3 位元組、8193 位元組切成三段寫出 | 樣本數與內容完整；跨寫入的奇數位元組不得遺失半個樣本 |
| T-AUD-126 | U | 假 speech.cpp 回 400 與錯誤 JSON | `RuntimeError`，訊息含狀態碼；不得當成空白音檔播出 |
| T-AUD-127 | U | 建立 `qwen3_tts` adapter | `stream_rate == 24000`、`padding_ms == (200, 150)`；`tts_speed` 不影響請求 |
| T-AUD-112 | U | 假裝置的 callback 不再拉樣本，但 `running` 仍為真 | `write` 在 `STALL_TIMEOUT_S` 內返回；`error` 被設起來 → `ERR-AUD-003` 路徑，不是無限阻塞 |
| T-AUD-113 | U | 播放中插話成立 | 取走的播放器 `abort()` 一次、`close(drain=False)` 一次；不得留下仍在拉靜音的裝置 |
| T-AUD-114 | U | 收音端 60 個 period 沒有消費者 | 佇列長度 ≤ 4；`dropped` 等於丟掉的數量，不是靜默堆積 |
| T-AUD-115 | U | `alsa` 後端：寫入拋錯、`abort()`、`close(drain=True)`、`close(drain=False)` | `error` 被設起來；`abort` 殺掉 `aplay` 並等 5 s；`drain=True` 不殺、等 10 s；`drain=False` 殺 |
| T-AUD-116 | U | 裝置遺失後，下一句開播放器失敗 | 丟掉該 clip、記 `ERR-AUD-001`、speak thread 存活，後續句子照常 |
| T-AUD-117 | U | 啟動探測失敗（輸出裝置打不開） | `ERR-AUD-001` 指出後端與裝置選擇子；結束碼 1，不是 traceback |
| T-AUD-118 | U | `aec` 模式：暫停成立後，殘餘 0.03（高於 `vad_threshold` 0.02、低於 `0.35 × near` 0.07） | 計入並成立插話；比值 gate 不得把它判掉 |
| T-AUD-119 | U | `asr_engine = "qwen3"`，`asr_model_dir` 是空目錄 | `ModelMissing` 指出缺 `conv_frontend`；`ERR-AUD-002` 路徑，不是 traceback |
| T-AUD-120 | M | Qwen3-ASR 0.6B int8，餵 `test_wavs/fast1.wav`（11.4 s 中文，`-m model`） | 輸出非空且含中文 |
| T-AUD-121 | U | `asr_engine = "qwen3"` 且 `sample_rate = 48000` | `config.load()` 回 `ERR-CFG-007 audio.sample_rate`、`mind-audio` 結束碼 4，不是 traceback；直接建構引擎也拒絕非 16 kHz |
| T-AUD-122 | U | 餵 3 s 音訊給 `max_utterance_s = 1` 的離線引擎（假 recognizer） | 只解最後 1 s（16 000 樣本）；stderr 出現 `dropped`，不是靜默截斷 |
| T-AUD-38 | U | `stream("you › 我")` → `stream("you › 我们")` → `stream("you › 我们去")` → `end()` | 輸出恰好 `you › 我们去\n`；只有新增的字被寫出 |
| T-AUD-39 | U | 同一段文字連續 `stream()` 兩次 | 第二次寫零個字；輸出與第一次相同 |
| T-AUD-40 | U | `stream("you › VIST")` → `stream("you › LIST")` → `stream("you › LIST THREE")` → `end()` | 已印出的 `VIST` 保留、不重印；後續從新字串接上，輸出 `you › VIST THREE\n` |
| T-AUD-41 | U | 回答行開著（`chunk("mind › hel")`）時 `stream("you › 我")`，再 `end("lo")` | partial 被丟棄；stdout 恰好 `mind › hello\n`，句子不被切開 |
| T-AUD-42 | U | partial 行開著時開始回答（`chunk("mind › hi")`） | partial 行先被補 `\n` 收尾；回答從新行開始，不接在 partial 後面 |
| T-AUD-43 | U | 兩個執行緒同時各寫 200 行 `line()`（`Barrier` 同時起跑） | 恰好 400 行，每行都是完整的一筆，沒有殘缺的半行 |
| T-AUD-44 | H | 實機 `session`：說一段十秒的話，終端窄於與寬於該句 | 整段話只佔一個段落（自然折行），沒有重複的 partial 行；定稿後不出現第二次 `you ›` |
| T-AUD-45 | U | partial 行開著時呼叫 `close()`；另查 `streaming_partial` 的變化 | 補一個 `\n`；`streaming_partial` 由真轉假；回答行開著時它是假 |

## 校正（CAL）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| CAL-01 | U | `calibrate` 不給步驟 | 依序跑 `noise`、`echo`、`buffer`，表頭為 `[1/3]`～`[3/3]`；檔案含六個量測值（含 `echo_residual_rms`）、`barge_in`、`barge_in_door` |
| CAL-02 | U | 檔案已有完整值，只跑第 2 步 | 只改 `delay_ms`、`speech_level_rms`、`echo_erle_db` 與兩個衍生值；噪音底與播放緩衝保持原值 |
| CAL-03 | U | `--dry-run`，檔案不存在 | 不產生 `calibration.toml` |
| CAL-04 | U | `--dry-run`，檔案已存在 | 位元組內容完全不變 |
| CAL-05 | U | `calibrate 9` | 回 2；一個量測都沒跑；錯誤訊息列出三個可選步驟 |
| CAL-06 | U | 少了 `--yes` | 回 2；一個量測都沒跑；提示重跑 |
| CAL-07 | U | 已有噪音底，只跑第 2 步 | 印出 `barge-in door` 與 `door threshold`，模式標為 `updated` |
| CAL-08 | U | `calibration.toml` 無法解析 | 不崩潰；重建檔案並寫入新值 |
| CAL-09 | U | 步驟用名字與用數字 | 選到同一步，跑的量測相同 |
| CAL-10 | U | 全新機器只跑第 2 步 | 模式印為 `unknown; run steps 1 and 2`；檔案有 `barge_in_door` 但沒有 `barge_in` |
| CAL-11 | U | 檔案是人手判定的 `half-duplex` 但留著 21 dB 的舊 ERLE；只跑第 1 步 | 模式保持 `half-duplex`，報表標為 `kept from calibration.toml` |
| CAL-12 | U | 以假後端跑完整三步（ADR-0023） | 刺激音與收音都經過同一個埠；`playback_buffer_ms` 由第 3 步寫入；`afplay`／`parec` 未被呼叫 |
| CAL-13 | U | 第 2 步量到 `echo_residual_rms`；另一份舊檔沒有這個值卻寫著 `barge_in = door` | 門檻 = 殘餘 × 2 並寫入檔案；舊檔載入時退回 `half-duplex` 並記一次 warning，不崩潰 |

## daemon（DMN）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-DMN-01 | S | `import-linter`：core 不得 import daemon | 通過 |
| T-DMN-02 | I | 以 `protocol=2` 握手 | 回 `hello.reject`，連線關閉 |
| T-DMN-03 | I | 等待權限時前端斷線 | 決策 `cancelled`，任務續跑 |
| T-DMN-04 | I | SIGTERM 且有執行中任務 | 依序關閉，8 s 內結束 |
| T-DMN-05 | I | 慢速讀者（每 2 s 讀一次） | 核心回合不受阻塞，delta 被丟棄 |
| T-DMN-06 | I | socket 檔殘留但無人監聽 | 移除後正常啟動 |
| T-DMN-07 | I | `input.state` 送 `{"capturing":true}` | 生效（核心視為擷取中）；不回 `ack`、不發事件 |
| T-DMN-08 | I | `input.state` 送 `"true"`（字串）、`{"capturing":1}`、缺欄位 | 各回一次 `bad_request`；擷取狀態不變 |
| T-DMN-09 | I | `capturing=true` 後直接關閉連線 | 該 session 視為 `false`，被扣住的批次立即排出（有前端時排回合；無前端時進 outbox） |
| T-DMN-10 | I | `capturing=true` 後送 `session.new` | 舊 session 的擷取狀態立即清除（批次可排出）；新 session 為 `false` |
| T-DMN-11 | U | `mind daemon --stop`，pid 檔指向存活的 `mind` 行程（替身） | 送 SIGTERM；行程結束後回報 `stopped daemon <pid>`；`running_pid` 變 `None`；等不到則 10 s 後以結束碼 1 失敗 |
| T-DMN-12 | U | pid 檔指向已死的 pid、指向非 `mind` 的行程、以及沒有 pid 檔但 socket 仍有人服務 | 三者都不送任何訊號；已死者回報 `daemon is not running`；另兩者拒絕並以結束碼 1 結束 |
| T-DMN-13 | U | `mind daemon`、`--start`、`--stop`、`--restart` 的參數，以及 `--stop --restart` 並用 | 無參數等於 `--start`；其餘對應正確；並用兩個動作選項為用法錯誤（結束碼 2）；`--help` 列出三者 |
| T-DMN-14 | U | `mind status`，有 pid 檔與沒有時 | 分別印出 `pid <n>` 與 `pid (not running)` |
| T-DMN-15 | I | `input.state` 送 `null`、`0` | 各回一次 `bad_request`；閘門維持關閉；之後 `false` 才放出批次 |
| T-DMN-16 | I | `speech.report` 缺 `turn_id`、`heard_chars` 為 bool／字串／超上限、`turn_id` 非字串；以及前端送 `job.report` | 全部回 `bad_request`；不寫 `playback` 記錄（`job.report` 不是入站型別） |

## toolshell（SH）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-SH-01 | U | `fs_read` 路徑 `/etc/passwd`（根為 `/tmp`） | 拒絕，訊息列出允許根目錄 |
| T-SH-02 | U | symlink 指向 `/etc` | 拒絕 |
| T-SH-03 | U | 讀取含 NUL 的檔案 | 回 `binary file` |
| T-SH-04 | U | 2 MB 檔案、上限 1 MB | 拒絕並說明大小 |
| T-SH-05 | U | 執行全部工具後比對目錄樹 | 完全未變 |
| T-SH-06 | U | 目錄 5000 項、上限 200 | 回 200 項且 `truncated=true` |

## 網路取用（WS）

以 `httpx.MockTransport` 造假搜尋後端與假頁面，不連真網路、不使用真實端點。

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-WS-01 | U | 假後端回 30 筆、`max_results=8` | `items` 恰好 8 筆，四欄皆為字串，`snippet` ≤300 字元，`truncated=true` |
| T-WS-02 | U | 假後端回 503，URL 帶 query | `isError`，文字以 `ERR-WS-001` 開頭，含狀態碼與 host，**不含** query 字串 |
| T-WS-03 | U | 假後端回 HTML | `isError`，`ERR-WS-002`，不拋例外 |
| T-WS-04 | U | 未給 `--searxng-url`；另一案給含 userinfo 或 query 的端點 | 皆 `SystemExit`，訊息含用法，未建立 server |
| T-WS-05 | U | HTML 含 `script`、`style`、註解、多層標籤、`&amp;` | 文字不含 script／style 內容與註解，連續空白收斂為一個，`&amp;` 解為 `&`，首末行為固定標記行 |
| T-WS-06 | U | 目標回 `application/json`，本文含中文 | 內容段與原始本文逐字元相同，未被整形 |
| T-WS-07 | U | 目標回 `image/png`；另一案完全沒有 `Content-Type` | 皆 `isError`，`ERR-WS-004`，型別名正確（缺時為 `(none)`） |
| T-WS-08 | U | 3 MB HTML、`--max-bytes 262144`、`max_chars=500` | `truncated=true`，`text` ≤505 字元（含標記行），`bytes` 為 262144 |
| T-WS-09 | U | `url=file:///etc/passwd` | `isError`，`ERR-WS-004`，未送出任何請求 |
| T-WS-10 | U | `--timeout-ms 300`，假後端每 100 ms 送 1 byte 且永不結束 | 1 s 內回 `isError`，`ERR-WS-003`，不留懸置協程 |
| T-WS-11 | U | 兩個工具各呼叫一次 | 請求方法皆為 `GET`，header 無 cookie 與 `Authorization`，`User-Agent` 以 `mind-websearch/` 開頭 |
| T-WS-12 | U | 目標以 302 自我指向 | `isError`，`ERR-WS-005`，請求數 ≤6 |
| T-WS-13 | I | `tools.inline=[]`、`ack_threshold_ms=50`、工具延遲 300 ms | 確認語恰好一句，回合 `reason=suspended`；任務完成後另起 `report` 回合 |
| T-WS-14 | I | 以含 `[mcp.servers.web]` 與兩條權限規則的設定啟動 | `tool_specs_for_model()` 含 `web.search`、`web.fetch`；拿掉權限規則後兩者皆不在清單中 |
| T-WS-15 | I | 一次 `web.fetch` 呼叫 | 稽核檔恰好多一行，`server=web`、`tool=fetch` |
| T-WS-16 | U | `http://user:pass@host/` | `isError`，`ERR-WS-004`，未送出請求 |
| T-WS-17 | U | `max_chars=6000` 且回傳 6000 個中文字 | 序列化後 ≤24576 bytes；超出時從尾端截並令 `truncated=true` |

## 系統與整合（SYS）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-SYS-01 | I | 手動在 session 檔末尾加半行後載入 | 丟棄半行，記 warning，其餘正常 |
| T-SYS-02 | I | LLM 端點不可達 | 3 s 內一句訊息，`reason=error` |
| T-SYS-03 | U | 工具輸出含 `sk-` 開頭字串 | log 中被遮蔽 |
| T-SYS-04 | I | 冷啟動計時 | ≤2 s，或訊息指出缺少的依賴 |
| T-SYS-05 | I | 啟動 | 收到一則 `notice`，含 server 數與工具數 |
| T-SYS-06 | I | 跑一個回合後 `/whoami` | token 與費用統計增加 |
| T-SYS-07 | I | 前端斷線 3 分鐘後重連 | 收到期間事件摘要，任務狀態正確 |
| T-SYS-08 | S | 搜尋所有對外呼叫 | 每個都有逾時參數（人工檢視） |
| T-SYS-09 | I | 在 `TempProject` 跑一回合後比對檔案系統 | 新檔只在 `.mind/` 與 `$XDG_RUNTIME_DIR`；`.mind/` 被 gitignore |
| T-SYS-11 | I | 啟動後正常關閉 | socket 與 pid 位於 `$XDG_RUNTIME_DIR`，關閉後已刪除 |
| T-SYS-12 | I | 上次被 SIGKILL，socket 殘留且無人監聽 | 視為殘留並覆寫啟動，不因殘留而拒絕 |
| T-SYS-13 | I | 同機兩個 repo 同時啟動（不同 `mind.toml`） | socket 檔名不同（hash8），互不干擾 |
| T-SYS-10 | I | daemon 未啟動時執行 `mind` | 結束碼 3，訊息含 `uv run mind daemon`，未 spawn 任何行程 |
| T-SYS-17 | I | 用 `/bin/bash`（macOS 3.2）執行 `./start.sh version` 與 `./start.sh status` | 不因空陣列展開失敗；兩個命令都到達目標（ADR-0023） |
| T-SYS-18 | U | 假 `ps` 輸出：① 名稱含 `mind` ② 名稱是別的行程 ③ 空輸出／非零結束 | ① 送 SIGTERM 並回報 `stopped daemon <pid>` ② 拒絕、不送訊號、結束碼 1 ③ 同樣拒絕（不得 fail-open） |

## 補充案例（錯誤碼與新增契約）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-GW-10 | I | 權限詢問期間另一 session 的連線嘗試回答 | 事件未送達；即使回答也被忽略 |
| T-GW-14 | I | 詢問期間前端斷線並以同 session 重連 | 新連線收到同一詢問，回答被接受 |
| T-AGT-12 | I | 工具於門檻內完成 | 該任務不再產生 `job.report`（不得當場答一次又報告一次） |
| T-GW-11 | I | 呼叫已標記不可用的 server 工具 | 回 `ERR-GW-005`，模型收到結構化錯誤並改用其他手段 |
| T-GW-12 | I | `fs_read` 指向允許範圍外 | 回 `ERR-GW-006`，訊息含允許根目錄，計入該回合拒絕次數 |
| T-GW-13 | U | 參數不符合工具 schema | 回 `ERR-GW-001`，附正確 schema，未送出 `tools/call` |
| T-CFG-06 | U | 設定檔不存在 | `ERR-CFG-001`，列出搜尋路徑 |
| T-CFG-07 | U | TOML 語法錯誤 | `ERR-CFG-002`，含行號 |
| T-CFG-08 | U | `${UNSET_VAR}` 展開為空 | `ERR-CFG-005`，指出變數名 |
| T-CFG-09 | U | `allowed_roots` 指向不存在路徑 | `ERR-CFG-006`；另以非法 `action` 驗 `ERR-CFG-007` |
| T-LLM-06 | U | 串流中途斷線 | `Done(reason=error)`，已收文字保留 |
| T-LLM-07 | U | 工具參數為非法 JSON | 該呼叫被丟棄，`Done(error_tool_args)`，上層重試一次 |
| T-MCP-06 | I | 呼叫不存在的工具 | 回 `ERR-MCP-002`，不重試 |
| T-MCP-07 | I | server 回傳無法解析的回應 | 回 `ERR-MCP-004`，該 server 標記不可用 |
| T-MEM-12 | I | 永久記憶檔 `schema_version: 99` | 拒絕啟動並指出檔名（`ERR-MEM-006`） |
| T-MEM-13 | U | 資料目錄唯讀 | `ERR-MEM-003`：回合結束記 error，不宣稱寫入成功 |
| T-MEM-14 | I | 對 `index.db` 寫入垃圾位元組 | 偵測損毀，重建索引（`ERR-MEM-004`），資料不遺失 |
| T-NAR-14 | U | outbox 目錄不可寫 | 記 `ERR-NAR-003`，報告仍寫入 session |
| T-JOB-12 | U | runner 忽略取消 3 s | 強制取消 task，狀態 `cancelled`，記 `ERR-JOB-005` |
| T-JOB-13 | U | 工具結果 1200 字元、`reports.max_chars=4096` | `JobResult.summary` 保留全文，不再截成 400 |
| T-JOB-14 | U | 一次呼叫兩個工具（一個有 `structured`） | `payload` 兩筆都含 `content`；有結構化回傳者另帶 `structured`，順序與呼叫一致 |
| T-BUS-05 | U | 佇列滿且全是不可丟棄事件 | 關閉該訂閱，記 warn，其他訂閱者正常 |

## 錯誤碼對照（每個 ERR 至少一個測試）

| 錯誤碼 | 測試 |
| --- | --- |
| ERR-CFG-001～007 | T-CFG-01、T-CFG-06～09 |
| ERR-BUS-001 | T-BUS-05 |
| ERR-LLM-001～004 | T-LLM-04、T-LLM-06、T-LLM-07 |
| ERR-LLM-005 | T-CTX-18 |
| ERR-MCP-001～007 | T-MCP-02、T-MCP-06、T-MCP-07、T-MCP-04 |
| ERR-GW-001～006 | T-GW-13、T-GW-02、T-GW-09、T-GW-04、T-GW-11、T-GW-12 |
| ERR-NAR-001～003 | T-NAR-12、T-NAR-13、T-NAR-14 |
| ERR-JOB-001～005 | T-JOB-09、T-JOB-07、T-JOB-11、T-JOB-08、T-JOB-12 |
| ERR-AGT-001～005 | T-SYS-02、T-CONV-02、T-AGT-11、T-AGT-10、T-CTX-16 |
| ERR-AGT-006 | T-AGT-06 |
| ERR-MEM-001～006 | T-MEM-02、T-MEM-03、T-MEM-13、T-MEM-14、T-SYS-01、T-MEM-12 |
| ERR-MEM-007～008 | T-MEM-21、T-MEM-19（損毀記錄被跳過） |
| ERR-MEM-009 | T-MEM-30 |
| ERR-SUB-001～005 | T-SUB-03、T-SUB-12、T-SUB-13 |
| ERR-DMN-001～005 | T-DMN-06、T-DMN-02、T-DMN-04 |
| ERR-SH（工具回應） | T-SH-01～04 |
| ERR-WS-001～005 | T-WS-02、T-WS-03、T-WS-10、T-WS-07 與 T-WS-16、T-WS-12 |
| ERR-AUD-001～004 | T-AUD-06、T-AUD-01、T-AUD-105 |
| ERR-AUD-005 | T-AUD-16、T-AUD-22 |
| ERR-AUD-006 | T-AUD-26、T-AUD-29 |
| ERR-AUD-007 | T-AUD-25 |
| ERR-AUD-008 | T-AUD-94、T-AUD-97 |
| ERR-AUD-009 | T-AUD-105 |
| ERR-CTX-001～004 | T-CTX-13（001、004）、T-CTX-21（002）、T-CTX-11（003） |

## 真實對話（LIVE，層 M，需真模型）

`tests/test_live_tools.py`，以 `uv run pytest -m model` 執行。每個案例都是一段自然語言對話：真的模型、真的 MCP server、真的網路，斷言兩件事——**這一回合的稽核記錄真的呼叫了該工具**，以及**有講出答案**（`spoken_text` 或報告文字非空）。沒有 mock。

每個工具四個情境，**中文兩個、英文兩個**；同一組內用不同檔案、不同主題，避免模型直接引用前一句的結果而不呼叫工具。

| ID | 工具 | 內容 | 預期 |
| --- | --- | --- | --- |
| L-01 | `shell.fs_list` | 列目錄、遞迴看深度、中英各二 | 每回合稽核含 `shell.fs_list`，且有回答 |
| L-02 | `shell.fs_read` | `notes.txt` 第一行、`beta.md` 標題、`alpha.md` 第二行、`delta.txt` 全文 | 每回合含 `shell.fs_read` |
| L-03 | `shell.fs_find` | `*.md`、`notes*`、`*.txt`、`nested*` | 每回合含 `shell.fs_find` |
| L-04 | `shell.grep` | `todo`、`ROTATE` 忽略大小寫、片語、子目錄 | 每回合含 `shell.grep` |
| L-05 | `web.search` | 台中飯店地址、台積電股價、Taipei 101、高雄天氣（中英各二） | 每回合含 `web.search`（父層或子代理都算） |
| L-06 | `web.fetch` | example.com、example.org、iana 說明頁、example.net | 每回合含 `web.fetch` |
| L-07 | `memory.write_memory` | 編輯器、專案路徑、偏好、工作領域（中英各二） | 每回合含 `memory.write_memory`；永久記憶含 neovim 與 embedded |
| L-08 | `memory.write_note` | 啟動、語音、測試、log 路徑四則筆記（中英各二） | 每回合含 `memory.write_note`；`notes/` 至少 4 個檔 |
| L-09 | `subagent.spawn` | 四個不同主題（中英各二） | 每回合含 `subagent.spawn`、`reason=suspended`、有子逐字稿；有報告記錄且 `sources` 非空；回覆提到來源名稱或系統附加了來源子句 |
| L-10 | 多輪 | 中文查詢掛起後，用英文插話 | 先出聲的是一句預告（模型自己講的或機制的確認語，恰好一句，不重複）；插話回合自己沒有工具呼叫、先答完；查詢結果非空，且出現在該回合的同一則回覆（合併）或其後的 `job.report`——兩者都接受，但不得兩者皆無 |
| L-11 | 多輪 | 同 session：英文查詢 → 中文閒聊 → 中文查詢 | 兩個查詢各自掛起並回報；閒聊回合不掛起 |
| L-12 | 多輪 | 同 session：英文 `fs_list` → 中文 web 查詢 | 兩個工具都成功，session 不混淆 |

L-10～L-12 驗的就是設計主張：**交付子代理之後仍然可以繼續對話，子代理完成才回報**。順序是斷言的一部分，不是觀察；唯一放寬的是「回報的位置」——使用者正在說話時，結果併入下一則回覆（ADR-0015），所以不再固定是一個獨立的 `job.report`。
