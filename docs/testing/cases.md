# 測試案例

狀態：draft · 更新：2026-11-19 · 策略見 `TEST_PLAN.md`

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
| T-NAR-09 | H | 使用者說話時任務完成 | 播放延後至使用者停止 |
| T-NAR-10 | U | 任務執行中、未達進度門檻 | 除權限請求外無任何播報 |
| T-NAR-11 | U | 確認語與最終答案 | `spoken_text` 不含重複句 |
| T-NAR-12 | U | 佇列已滿 256 句 | 丟最低優先序者，其餘照常，記 warn |
| T-NAR-13 | U | 音訊層未啟動（P2 關閉） | 只發事件不發聲，記 info 一次 |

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
| T-AGT-03 | I | 工具超過門檻 | `turn.end.reason=suspended` 且該回合已寫入 session（含使用者問句與確認語）；任務完成後另起 `report` 回合報告 |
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
| T-SUB-04 | U | 父層收到的內容 | 只有結構化摘要，長度 ≤ 上限 |
| T-SUB-05 | I | 子 session 拋錯 | 父回合完成，使用者看到一行 |
| T-SUB-06 | S | P1 建置的工具表 | 無 `spawn_subagent` |
| T-SUB-07 | U | 子代理的第一個 context | 順序為 `system`、`Now: …`、`brief`；時間由 runner 注入 |
| T-SUB-08 | U | `subagent.timeout_ms ≥ 30 s` | 啟動記 warning，不拒絕 |
| T-SUB-09 | U | 子代理每輪都先講一句計畫再呼叫工具 | 摘要只含最後一輪的文字，不含計畫句 |
| T-SUB-10 | U | 剩餘時間 < `ANSWER_RESERVE_MS` | 下一次模型呼叫的 `tools` 為空，模型被迫作答 |

## 語音（VOICE / AUD，P2）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-VOICE-01 | H | 30 次短問句 | 首音 p95 ≤2.0 s，記錄實測值 |
| T-VOICE-02 | H | 按鍵說話，放開 | 300 ms 內定稿 |
| T-VOICE-03 | I | 朗讀含程式碼區塊與 URL 的回答 | 以替代句取代，未逐字念 |
| T-VOICE-04 | S | 三種模式切換 | 核心只收到 `asr.final`，無模式分支 |
| T-VOICE-05 | I | 停用音訊層 | 文字功能全部可用 |
| T-VOICE-06 | I | 純中文語句 | 明確回覆只支援英文語音，不回答內容 |
| T-VOICE-07 | H | 語音 `ask`，10 s 不答 | deny，並念一句結果 |
| T-AUD-01 | H | 端到端量測 | 同 T-VOICE-01 |
| T-AUD-02 | H | 播放中插話 | 300 ms 內停止，切斷點已記 |
| T-AUD-03 | I | partial 假設變動 | 不觸發回合，不朗讀 |
| T-AUD-04 | H | 電視錄音重放 30 分鐘 | 誤觸 ≤1 次 |
| T-AUD-05 | H | 播放 10 分鐘不說話 | 自身回音觸發 0 次 |
| T-AUD-06 | I | 殺掉音訊行程 | 5 s 內降級純文字，回合可用 |
| T-AUD-07 | I | 純中文輸入 | 同 T-VOICE-06 |
| T-AUD-08 | U | 回合進行中確認語播完；回合已結束且無待播句子 | 前者不出提示，後者出一次「可以說話 ▸」 |
| T-AUD-09 | U | 20 個 50 ms 音框連續標記 | 開麥時間 ≈ 1.0 s ＋ `playback_margin_ms`；不得為每框各加一次 margin |
| T-AUD-10 | H | 寫入 2 s 音訊並計時 | 返回的緩衝量介於 0 與 2 s；證明播放路徑會反壓，時間軸可重建播完時刻 |

## daemon（DMN）

| ID | 層 | 內容 | 預期 |
| --- | --- | --- | --- |
| T-DMN-01 | S | `import-linter`：core 不得 import daemon | 通過 |
| T-DMN-02 | I | 以 `protocol=2` 握手 | 回 `hello.reject`，連線關閉 |
| T-DMN-03 | I | 等待權限時前端斷線 | 決策 `cancelled`，任務續跑 |
| T-DMN-04 | I | SIGTERM 且有執行中任務 | 依序關閉，8 s 內結束 |
| T-DMN-05 | I | 慢速讀者（每 2 s 讀一次） | 核心回合不受阻塞，delta 被丟棄 |
| T-DMN-06 | I | socket 檔殘留但無人監聽 | 移除後正常啟動 |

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
| T-BUS-05 | U | 佇列滿且全是不可丟棄事件 | 關閉該訂閱，記 warn，其他訂閱者正常 |

## 錯誤碼對照（每個 ERR 至少一個測試）

| 錯誤碼 | 測試 |
| --- | --- |
| ERR-CFG-001～007 | T-CFG-01、T-CFG-06～09 |
| ERR-BUS-001 | T-BUS-05 |
| ERR-LLM-001～004 | T-LLM-04、T-LLM-06、T-LLM-07 |
| ERR-MCP-001～007 | T-MCP-02、T-MCP-06、T-MCP-07、T-MCP-04 |
| ERR-GW-001～006 | T-GW-13、T-GW-02、T-GW-09、T-GW-04、T-GW-11、T-GW-12 |
| ERR-NAR-001～003 | T-NAR-12、T-NAR-13、T-NAR-14 |
| ERR-JOB-001～005 | T-JOB-09、T-JOB-07、T-JOB-11、T-JOB-08、T-JOB-12 |
| ERR-AGT-001～006 | T-SYS-02、T-CONV-02、T-AGT-11、T-AGT-10、T-AGT-01、T-AGT-06 |
| ERR-MEM-001～006 | T-MEM-02、T-MEM-03、T-MEM-13、T-MEM-14、T-SYS-01、T-MEM-12 |
| ERR-DMN-001～005 | T-DMN-06、T-DMN-02、T-DMN-04 |
| ERR-SH（工具回應） | T-SH-01～04 |
| ERR-WS-001～005 | T-WS-02、T-WS-03、T-WS-10、T-WS-07 與 T-WS-16、T-WS-12 |
| ERR-AUD-001～004 | T-AUD-06、T-AUD-01 |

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
| L-09 | `subagent.spawn` | 四個不同主題（中英各二） | 每回合含 `subagent.spawn`、`reason=suspended`、有子逐字稿 |
| L-10 | 多輪 | 中文查詢掛起後，用英文插話 | 確認語先出；插話回合自己沒有工具呼叫、先答完；`job.report` 在其後且非空 |
| L-11 | 多輪 | 同 session：英文查詢 → 中文閒聊 → 中文查詢 | 兩個查詢各自掛起並回報；閒聊回合不掛起 |
| L-12 | 多輪 | 同 session：英文 `fs_list` → 中文 web 查詢 | 兩個工具都成功，session 不混淆 |

L-10～L-12 驗的就是設計主張：**交付子代理之後仍然可以繼續對話，子代理完成才回報**。順序是斷言的一部分，不是觀察。
