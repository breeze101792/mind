# 需求

狀態：draft · 更新：2026-12-02（ADR-0023：REQ-SYS-014、REQ-VOICE-027）· 編號一旦發布不再重用
每條需求必須可被單獨驗證。`V` 欄為驗證方法：`U` 單元測試、`I` 整合測試、`H` 實機／硬體測試、`R` 人工檢視。測試編號見 `../testing/cases.md`。

## 對話（CONV）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-CONV-001 | 使用者輸入一段文字後，daemon 在 1.0 s 內送出第一個 `assistant.delta`（暖機、p95、參考工作站）。冷啟動另計，不得算作通過。 | I |
| REQ-CONV-002 | 純對話回合（無工具）逐字串流顯示，結束時送出 `assistant.end`。 | I |
| REQ-CONV-003 | 每回合同時寫入 `display_text` 與 `spoken_text`（後者為「打算講的」文字，定稿後不可改）；播放實際到達的位置另以 `playback` 記錄保存 `heard_chars` 與 `reason`。被插話的回合不得改寫既有記錄。 | U |
| REQ-CONV-004 | 下一回合的 context 對有 `playback` 記錄的 assistant 回合只取 `display_text[:heard_chars]`，並附一行切斷標記；模型可據此避免重複。 | I |
| REQ-CONV-005 | session 記錄 append-only；同一筆記錄重讀時位元組相同。 | U |
| REQ-CONV-006 | 每筆記錄帶 `schema_version`；未知的主要版本跳過並記 warning，不崩潰。 | U |
| REQ-CONV-007 | 使用者可取消進行中的回合（`turn.cancel`），LLM 串流在 1 s 內關閉。 | I |
| REQ-CONV-008 | 回合結束事件帶 `reason`：`complete`／`interrupted`／`error`／`budget`／`suspended`。`suspended` 表示工具已轉為背景任務，結果稍後以新回合報告。 | I |
| REQ-CONV-009 | 本 session 有任務仍在執行時，回合的 context 帶一行「查詢進行中」；使用者問起時要說還在查，且不得為同一個問題再啟動一次查詢。 | I |
| REQ-CONV-010 | 併入背景結果的 `user` 回合：assistant 記錄的 `kind` 仍為 `user`，並帶 `report_ids`；該回合不發 `job.report`。`report_ids` 產生的索引 refs 與獨立報告回合相同（「你是在哪裡看到的」在下一回合追得到）。 | I |

## 工具與權限（TOOL）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-TOOL-001 | 每個工具呼叫在送出 `tools/call` 前經過同一個 gateway；無其他路徑可呼叫工具。 | U |
| REQ-TOOL-002 | 無符合規則的呼叫回 `deny`，且不向使用者顯示任何提示。 | U |
| REQ-TOOL-003 | 文字模式的 `ask` 顯示一次提示；非肯定輸入即 deny。 | I |
| REQ-TOOL-004 | 語音模式的 `ask` 以口語提問，10 s 內未答即 deny，並講一句結果。 | H |
| REQ-TOOL-005 | 每次決策寫入稽核：工具、決策、來源（`rule`／`user`／`timeout`／`cancelled`）。 | U |
| REQ-TOOL-006 | 被拒絕的呼叫以結構化結果回給模型，模型仍須給使用者可行答案。 | I |
| REQ-TOOL-007 | 同一回合內對同一工具的重複 `ask` 不再提示；首次決策沿用；重問上限 `reask_max_per_turn`。 | U |
| REQ-TOOL-008 | 工具參數可出現在畫面，永不進入 `spoken_text`。 | I |
| REQ-TOOL-009 | 同一工具在同一回合被拒 `denial_max_per_turn` 次後，本回合一律 deny 並告知模型停止嘗試。 | U |
| REQ-TOOL-010 | shell 工具以 argv 陣列執行，不經 shell；路徑須落在 `allowed_roots` 內，拒絕 `..` 與 symlink 逃逸。 | U |
| REQ-TOOL-011 | 工具結果超過 `result_max_bytes` 即截斷，並在回給模型的內容中標記截斷。 | U |
| REQ-TOOL-012 | 工具定義變更（`tools/list` 雜湊改變）後，該工具下次呼叫強制 `ask`。 | U |
| REQ-TOOL-013 | 權限詢問只送給發起該回合的連線；其他連線看不到也無法回答。無前端連線時的文字模式直接 `deny`。 | I |
| REQ-TOOL-014 | 名稱符合 `tools.inline` 的工具不掛起回合：超過 `ack_threshold_ms` 且本回合尚未產生顯示文字時播一句確認語，然後等到完成（上限 `tools.inline_timeout_ms`），結果在同一回合回饋模型。`inline` 預設為空；需要查資料的工具不得列入，因為它會讓使用者在等待期間無法接話。 | I |
| REQ-TOOL-015 | 超過 `ack_threshold_ms` 的工具呼叫掛起回合；本回合尚未產生顯示文字時，掛起前先播恰好一句確認語，否則不播（ADR-0018）。掛起後同一個 session 的下一個 `input.text` 必須立刻開新回合，不得排在原任務之後。 | I |

## 網路取用（WEB）

契約見 `../architecture/modules/websearch.md`（MOD-0014）。

| ID | 需求 | V |
| --- | --- | --- |
| REQ-WEB-001 | `web.search` 以 `format=json` 呼叫使用者設定的搜尋服務，回傳結構化結果；每筆含 `title`、`url`、`snippet`、`engine`，不把後端原始 JSON 交給模型。 | U |
| REQ-WEB-002 | `web.fetch` 只接受 `http`／`https`，且拒絕含 userinfo 的 URL；只發 `GET`，請求不帶 cookie 或 `Authorization`。 | U |
| REQ-WEB-003 | `web.fetch` 依 `Content-Type` 分流：HTML 剥為純文字，文字型別原樣回，其他型別拒絕並回報型別。 | U |
| REQ-WEB-004 | 兩個工具的輸出都有上限（結果筆數、文字字元數、下載位元組）；超過即截斷並在結果中標記。序列化後的載荷必須 ≤ `tools.result_max_bytes` 的 3/4，讓 gateway 的位元組裁切在正常情況下不會觸發。 | U |
| REQ-WEB-005 | 程式碼內無預設搜尋端點、無個人服務位址；未提供 `--searxng-url` 即拒絕啟動，且版控檔案不含真實端點。 | U |
| REQ-WEB-006 | 每次對外呼叫有單一總期限（涵蓋連線、重寫與讀完本文），且小於 MCP 呼叫逾時；後端不可達、逾時、回非 JSON、回 4xx／5xx，一律以 `isError` 回傳，文字含 `ERR-WS-*` 錯誤碼，不得拋出未捕捉例外。 | U |
| REQ-WEB-007 | 兩個工具與其他 MCP 工具走同一條路徑：經 gateway 的權限決策、結果截斷與稽核，無旁路。 | S |

## 任務（JOB）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-JOB-001 | 任務有 id、標題、狀態；狀態只能 `queued → running → {done,failed,cancelled,orphaned}`，`waiting_permission` 可往返 `running`。 | U |
| REQ-JOB-002 | 任務在背景執行，不阻塞對話回合；同時最多 `max_concurrent_jobs`（預設 3）。 | I |
| REQ-JOB-003 | 每個任務恰好被回報一次：一則合併報告，或併入一則使用者回合（ADR-0015）。同一報告可涵蓋多個同時完成的任務。 | I |
| REQ-JOB-004 | 取消任務在 2 s 內停止執行，最終報告標明未完成並說明已產出什麼。 | I |
| REQ-JOB-005 | 任務狀態變化即寫入 `jobs/<job_id>.json`；重啟後執行中的任務標記 `orphaned` 並回報一次，不得無聲消失。 | I |
| REQ-JOB-006 | 任務失敗時以使用者語言報告原因與一個可行的下一步，不含堆疊或結束碼。 | I |
| REQ-JOB-007 | 超過 `timeout_ms` 或 token 預算即終止並回報部分結果。 | U |
| REQ-JOB-008 | 兩個任務同時完成時，報告中各自有獨立標籤並依完成順序排列；可在同一則報告內，但句子不得交錯。 | I |
| REQ-JOB-009 | `JobResult.summary` 的長度上限是 `reports.max_chars`（字元），不再是固定 400 字元；超長時截斷並在尾端標記。`summary` 只約束該欄位，不約束工具結果的結構化載荷。`payload` 每筆帶原始 `content` 與 `structured`（若工具提供），報告合成必須列出同回合每一個工具結果，不得整段丟棄任何任務。 | U |

## 播報（NARR）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-NARR-001 | 動作在 `ack_threshold_ms`（800 ms）內完成者，不產生任何確認語，直接給結果。 | U |
| REQ-NARR-002 | 超過門檻者，每個（回合，工具）至多一句確認，由任務類型決定措辭模板；該回合已產生顯示文字時為零句（ADR-0018）。不同回合用同一句模板時仍須出聲；去重只作用在 `progress`。 | U |
| REQ-NARR-003 | 執行中除非權限請求或進度門檻，否則不發聲。 | U |
| REQ-NARR-004 | 進度播報在 `progress_threshold_ms`（20 s）後首次，之後至少間隔 `progress_interval_ms`（60 s）；90 s 的任務最多三句。 | U |
| REQ-NARR-005 | 播報文字由模板產生，經同一條朗讀佇列輸出；不得與最終答案重複，也不得與同回合已產生的顯示文字重複（ADR-0018）。 | U |
| REQ-NARR-006 | 使用者正在擷取語句時（`input.state` 的 `capturing=true`），任何播報句與報告都不得開始播放或開始生成；語音前端在每一句開始播放之前檢查，核心不得在此期間開始 `report` 回合。釋放後 100 ms 內開始合成佇列中的第一句（首音延遲另計）。等待有 120 s 的防呆上限，超過即放行並記一次警告（狀態恢復後重新計）；等待中的句子遇到插話即丟棄，不得延後播出。 | H |
| REQ-NARR-007 | `quiet_hours` 內不發聲，改寫入 outbox 並於下次啟動回報。 | I |
| REQ-NARR-008 | 在使用者擷取語句期間完成的任務不另起 `report` 回合；下一則 `input.text` 併入該回合，使用者收到恰好一則回覆：先回答問題，再以一句講出結果（含來源與未確認項目）。等待上限 `report_hold_max_ms`（60 s）；到期或連線中斷即改排獨立報告回合，結果不得遺失。合併回合在任何文字產生之前被取消、以 `error` 結束、自己掛起（`suspended`）、或在排隊中被取消時，該任務回到待回報並另排報告回合；合併回合不寫 outbox。 | I |

## 記憶（MEM）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-MEM-001 | 三個儲存實體分離：session JSONL（append-only）、永久記憶 markdown、筆記 markdown。 | U |
| REQ-MEM-002 | 檢索回傳有上限的片段，每段帶記錄 id；回合中引用記憶時須帶 id。 | I |
| REQ-MEM-003 | 永久記憶衝突時，兩則都檢索，採時間較新者，並在回覆中用一個子句說明採用哪一則。 | U |
| REQ-MEM-004 | 永久記憶與筆記可整批刪除；session 記錄需另一個指令才刪。兩者都不可由工具呼叫在無 `ask` 情況下觸及。 | I |
| REQ-MEM-005 | 記憶寫入只在回合結束發生，單筆原子；回合崩潰則不寫入。 | U |
| REQ-MEM-006 | 檢索對首字延遲的增量 ≤150 ms（p95）。 | I |
| REQ-MEM-007 | 永久記憶每則必帶 `reason` 與 `source_session`；缺任一者拒絕寫入。 | U |
| REQ-MEM-008 | 索引可由檔案完整重建；索引損毀不得導致資料遺失。 | I |
| REQ-MEM-009 | 中文檢索可用：以「筆記」「專案」等**兩字詞**與「編輯器」等三字詞查詢，皆能命中對應記錄。實作以單字＋二字組斷詞索引，不得依賴 `unicode61` 或 `trigram` 的字詞切分。 | I |
| REQ-MEM-010 | 永久記憶或筆記的 schema 版本未知時拒絕啟動並指出檔案；session 記錄則跳過該筆並記 warning。兩者政策不同，不得混用。 | I |
| REQ-MEM-011 | 模型可經 `memory.search(query, scope, limit)` 主動檢索；回傳每筆帶 `doc_id`、`label`、`ts`，`scope` 為 `session`／`memory`／`note`／`report` 的任意子集，預設全部。 | U |
| REQ-MEM-012 | `memory.show(doc_id)` 回傳該文件的完整內容；`session` 類由索引的 `body`（原文）提供，`report` 類另由檔案讀 `sources`、`unresolved`、`partial`、`brief`。輸出序列化後 ≤ `PAYLOAD_BUDGET_BYTES`：依序縮短 `body`、丟 `fetched`、`sources`、`unresolved`、縮 `brief` 並標記 `truncated`；仍超額時回錯誤物件，不得交給 gateway 從中切斷。 | U |
| REQ-MEM-013 | 報告記錄以 `doc_id = report:<report_id>`、`kind = report` 進索引，可由 `brief` 的關鍵詞命中；`rebuild_index()` 由 `.mind/reports/*.json` 完整重建，`label` 由 `kind`／角色推導，不依賴舊索引。 | I |
| REQ-MEM-014 | 自動檢索（回合開始注入）不含 `report`；政策由 `memory.search_for_turn()` 執行，呼叫端不得自行傳 `kinds`。命中片段每筆帶 `label` 與時間，`assistant` 標為「自己說過的話，未查證」。帶 `report_ids` 的 assistant 記錄在該行附 `→ report:<report_id>`。 | I |
| REQ-MEM-015 | 筆記的 `slug` 只接受 `[a-z0-9-]{1,64}`；含 `/`、`\`、`..`、空字串或超長者拒絕寫入與刪除，回結構化錯誤，不得在 `notes/` 之外產生或搬移檔案。報告 id 只接受 26 位 ULID 字元（`[0-9A-Z]{26}`），不合法即拒絕讀寫。 | U |

## Subagent（SUB，P1.1）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-SUB-001 | 子 session 的 context 只含任務簡報，不含父對話。 | U |
| REQ-SUB-002 | 子 session 的有效權限為父 session 的子集；子層 `ask` 向上呈報。 | U |
| REQ-SUB-003 | 步數、時間、token 任一超限即終止，回傳標記為部分結果的摘要。摘要只取最後一輪（沒有工具呼叫的那一輪）的文字，不含中途的解說；預算尾段保留 `ANSWER_RESERVE_MS` 讓子代理一定講得出結論。 | U |
| REQ-SUB-004 | 父層只收到結構化摘要（結論／來源／未解問題），`summary` 欄位 ≤ `reports.max_chars`（預設 4096 字元）；原始逐字稿不進入父 context。傳遞走工具的結構化欄位，不得以字串長度截斷整個工具結果（截斷會讓 JSON 不可解析）。 | U |
| REQ-SUB-005 | 子 session 失敗只產生一行回報，不終止父回合。 | I |
| REQ-SUB-006 | P1 建置不含任何 subagent 入口。 | R |
| REQ-SUB-007 | 需要查證當下事實的問題由父層交 `subagent.spawn` 處理，`tools` 至少含 `web.search`／`web.fetch`；子代理的 context 帶當下時間。父層不得憑印象回答這類問題。 | I |
| REQ-SUB-008 | `subagent.timeout_ms` 必須小於 MCP 呼叫逾時（30 s），讓子代理在客戶端放棄前回得出部分摘要；違反只記 warning。 | U |
| REQ-SUB-009 | 子代理的最後一輪文字可帶結尾 footer：`SOURCES:`／`來源:` 與 `UNRESOLVED:`／`未確認:`，各最多一次，只能是答案尾端最多四行的區塊。runner 解析為 `sources[{name,url}]` 與 `unresolved[]` 後剝除，**先解析再套長度上限**。`none`／`n/a`／`無`／`沒有` 視為空；上限 5 條來源、3 條未解，超出即截斷並標記。解析不出來源時 `sources=[]`，不得由程式猜測。 | U |
| REQ-SUB-010 | 每次子代理執行（含逾時、失敗、`(no answer)`、工具全不可用）都寫入一筆 `.mind/reports/<report_id>.json`，欄位見 `architecture/data-model.md` §10。記錄由 runner 寫，不經模型。 | U |
| REQ-SUB-011 | 報告回合的輸入含結論、來源、未解項目與「已讀取」統計（工具名與成功／失敗次數，不含 URL 或查詢字串）。`partial=true` 或 `unresolved` 非空時，使用者看到的回覆必須說明哪一項未確認；不得把推估講成事實。快速路徑（工具在 `ack_threshold_ms` 內完成）與掛起路徑使用同一個 renderer，模型不得看到原始 JSON。 | I |
| REQ-SUB-012 | 子逐字稿的每筆工具記錄帶呼叫參數（`web.search` 的 `query`、`web.fetch` 的 `url`，各截 300 字元），使「實際讀了哪些頁面」可由檔案重建，不必讀稽核。 | U |
| REQ-SUB-013 | 報告帶 `sources` 而最終回覆沒有提到任何一個來源名稱時，`agent` 在定稿前附加一個來源子句（中文「依子代理所述，來源：<名稱>。」／英文「According to the subagent, source: <name>.」）。只在 `reason=complete` 的報告回合，或帶背景結果的 `user` 回合（合併路徑，ADR-0015）時附加；子句進入 `display_text`，並僅在聲音回合進入 `spoken_text`；名稱少於 2 字元時跳過；已提及任何名稱時不加；不含 URL。措辭必須標明是子代理宣稱，不是程式查證。 | I |

## 語音（VOICE，P2）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-VOICE-001 | 端到端首音延遲 ≤2.0 s（p95、CPU 參考機、暖機、開場句 ≤12 詞）。1.2 s 為理想值，達不到不算失敗，但須記錄實測。 | H |
| REQ-VOICE-002 | 插話成立後 300 ms 內喇叭實際靜音（在揚聲器端量測）；切斷點依 REQ-CONV-003 以 `playback` 記錄回報。 | H |
| REQ-VOICE-003 | 串流中的部分辨識結果只顯示，不觸發回合、不被朗讀。 | I |
| REQ-VOICE-004 | 按鍵說話：放開後 300 ms 內產生定稿。 | H |
| REQ-VOICE-005 | 持續監聽：電視／廣播播放測試下，誤觸 ≤1 次／30 分鐘。 | H |
| REQ-VOICE-006 | 朗讀只念核心給的文字；程式碼區塊、表格、URL 以替代句說明，不逐字念。 | I |
| REQ-VOICE-007 | 中文語音是預設：中文句子由中文 TTS 念出，純中文語句不得被拒答，也不得對著錯的轉錄自信回答。 | I |
| REQ-VOICE-008 | 播放中 AEC 生效；10 分鐘播放測試中，自身聲音觸發回合次數為 0。 | H |
| REQ-VOICE-009 | 三種觸發模式共用同一輸入介面；切換不需改核心。 | R |
| REQ-VOICE-010 | 語音層可整層停用，文字功能不受影響。 | I |
| REQ-VOICE-011 | `aec` 模式的插話判定使用 AEC 之後的殘餘訊號，不得使用未經 AEC 的原始音框；`aec` 模式下播放 10 分鐘不得自觸發插話。 | H |
| REQ-VOICE-012 | 待播句子有上限（`speech_queue_max`，預設 8）；超過即丟棄新句並在播放排空時回報 `truncated`，不得無界堆積延遲。 | U |
| REQ-VOICE-013 | AEC 的遠端參考與擷取同取樣率，時間軸代表麥克風接下來會聽到的內容；參考緩衝有上限且於播放排空或中斷時清空。 | U |
| REQ-VOICE-014 | `door` 模式以 `barge_in_door`（校正第 2 步量到的「AEC 殘餘回音 × 2」，+6 dB）為**起音**門檻，判定只用 AEC 之後的殘餘；播放中、尚未暫停時低於門檻的音框不得進入辨識，因此播放 10 分鐘不得自觸發插話，也不得把播報內容寫成使用者訊息。門檻缺值或非正數時回退 `half-duplex`。 | H |
| REQ-VOICE-015 | 語音前端在擷取開始與結束各送一次 `input.state`（只送邊緣，重複值忽略）；對應的 `input.text`（若有）必先於 `capturing=false` 送出。三條沒有 `input.text` 的結束路徑（插話判定被拒、`pipeline.discard()`、串流結束或 Ctrl-C）同樣要送 `false`。核心回 `bad_request` 的情況不得使前端停止收音或停止送後續狀態。 | U |
| REQ-VOICE-016 | 播放中的門檻只管起音：插話暫停成立的那一刻起，`door` 與 `aec` 的計數都改用 `vad_threshold`（`door` 的餵入也一樣），不再用播放中的 gate；緩衝裡約 0.2 s 的助理聲音會一起被計入並進入辨識（刻意接受）。正常音量的整段語音因此可以成立插話（連續 500 ms 即可），不需要持續提高音量。 | H |
| REQ-VOICE-017 | 插話成立後，被切斷的回合（`active_turn`，即 `turn.cancel` 送出的 id）不得再播出任何句子：之後到達的 `assistant.delta`、`assistant.end` 尾句與 `turn_id` 相同的 `narration`（`progress` 沒有 `turn_id`，不在範圍）都不得進入待播佇列或顯示；該回合的 `turn.end` 之後解除。前端的記帳（`shown`／`pending`／`consumed`／`first_delta` 的更新與重設、prefix 檢查、`ledger.resolve()`）不得因此停止，切點回報仍須送出。 | U |
| REQ-VOICE-018 | 插話成立需要已辨識文字 **且** `burst_ms` ≥ 500 ms；只有文字不成立。低於下限的已辨識文字直接丟棄、不送核心，播放從停住的樣本續上（刻意接受「糾正遺失」）。ADR-0016 只改變餵進計數器的訊號，不改變這條下限。 | U |
| REQ-VOICE-019 | `sanitize_for_speech` 對任何輸入都不得拋錯；數字（含四位數以上的整數部分與小數、前導零的識別碼、超過命名尺度的值）一律轉成可念的詞或逐位讀出。任何單句的處理失敗都不得終止播放執行緒：該句丟棄、以 `truncated` 回報、下一句照常播放。超過 `MAX_SPEECH_CHARS` 的截斷也是同一種洞：截掉的尾段以 `truncated` 回報，`heard_chars` 不得越過截斷點，不得靜默丟棄。 | U |
| REQ-VOICE-020 | 聲音在**回合**層級決定一次：同一回合的 `ack`、答案、尾句與同回合的 `job.report` 用同一個聲音；`voice_policy=zh` 全部用中文聲音，`voice_policy=auto_turn` 以該回合第一段非空白的顯示文字（含確認語）判斷。引擎與 `synthesize()`／`stream()` 不得自行看文字換聲音；`turn_id` 為 `null` 的 `progress` 用 session 預設聲音。 | U |
| REQ-VOICE-021 | 每段合成音檔的頭尾靜音依 provider 宣告的 `padding_ms` 修剪：只移除低於 `TRIM_SILENCE_RMS` 的樣本，並保留至少 `TRIM_GUARD_MS` 的靜音。`lead_ms` 是等待語音時的保留窗，不是移除上限：多墊的靜音一律不播，但也不得剪到語音。修剪必須發生在 `reference.push`、`gate.mark` 與寫入播放器**之前**，三者看到的樣本序列必須一致。整段被判為靜音時視為合成失敗，不得寫入、不得記錄切點。 | U |
| REQ-VOICE-022 | 合成與播放不得互相阻塞：第 N 句在播放時，第 N+1 句已在合成；`ready` 佇列深度為 1 且是程式常數（不是設定鍵）；`gate.mark`、`reference.push`、`ledger.record`、播放器的開啟與寫入全部留在播放側。插話成立後 300 ms 內喇叭靜音的預算不變（REQ-VOICE-002），`ready` 裡未播的 clip 一律丟棄。 | U |
| REQ-VOICE-023 | 每次合成有截止時間（`[audio] tts_timeout_ms`，預設 15000）；逾時或任何例外只丟棄該句、`mark_truncated()`、記一次 warning（`ERR-AUD-008`），不得終止合成或播放執行緒，後續句子照常播出。 | U |
| REQ-VOICE-024 | 「播放排空」的定義是：待播佇列空、`ready` 空、合成器手上沒有項目，三者同時成立。`speech.report{reason=truncated}` 只在此時送出；答案仍欠一句時不得送出，否則該回合之後的插話拿不到切點。 | U |
| REQ-VOICE-025 | 句界死寂（前一句最後一個非靜音樣本，到下一句第一個非靜音樣本）≤300 ms（主機以固定假引擎量測；不含端點與 LLM 思考時間）。今天的實測是 0.9–1.5 s。 | U |
| REQ-VOICE-026 | 切句只在不屬於小數、版本號或縮寫的句點與 `。！？` 切；`\n` 一律是一個切點（條列式回答不得等到 `assistant.end` 才出聲）。句點落在 delta 尾端時，只有「前一個 token 是數字或縮寫」才等下一段 delta（最多一個 delta 間隔），其餘立即成立。`turn.end` 視同 `assistant.end`，不得丟掉未送出的尾句。縮寫清單放在資料檔（`src/mind/data/abbreviations.toml`），不得散落在程式裡。 | U |
| REQ-VOICE-027 | 播放與收音只經一個裝置埠（ADR-0023）。埠的契約：`write` 阻塞到被接受並回報真正被接受的樣本數，短寫不得被解讀成裝置遺失；`pause` 不消耗佇列，恢復時從同一個樣本繼續；`abort` 清佇列並讓被阻塞的 `write` 返回；`close(drain)` 區分「播完再關」與「立刻關」；`lag_ms` 由校正量測。埠的實作不得在裝置回呼內做重採樣、浮點轉整數或 sanitize。每個後端跑同一組契約測試；沒有在該平台跑過的後端標 `unverified`。 | U |

## 上下文（CTX，P1.4）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-CTX-001 | 每一份送到 provider 的請求都先估算 prompt token：CJK 1.84 字元/token、其他 4.49 字元/token、每則訊息 +4、工具 schema 計入。估算不得依賴 tokenizer 套件，也不得依賴跨回合的行程狀態（重啟後第一回合必須正確）。 | U |
| REQ-CTX-002 | 可用預算 `limit = context_budget_tokens − completion_reserve_tokens`。估算 ≥ `compress_at`（0.80）× `limit` 時排一次背景壓縮；`resume_below`（0.65）× `limit` 是壓縮目標。provider 校正倍率只能讓估算更保守，不得把 `limit` 放大。違反 `0 < resume_below < compress_at ≤ 1` 時拒絕啟動。 | U |
| REQ-CTX-003 | 壓縮範圍由程式計算：從上一份摘要的尾端 +1 開始，取「壓完預測值 ≤ `resume_below` × `limit`」的**最短**前綴；單次上限 `max_compress_tokens`，到上限仍不夠就下一回合再壓（漸進）。固定開銷本身已超過目標時，取保留區之外的最大前綴。保留區之外不足 `min_compress_turns` 時不壓。模型提供的範圍一律忽略。 | U |
| REQ-CTX-004 | 壓縮邊界對齊回合群組：`user`＋`assistant`＋`playback` 成群，`report` 回合自成一群；不得從群組中間切。`end_seq` 必須在最新 `min_recent_turns`（8）組之前，且在**寫入前**重新驗證（排程後可能又多了幾回合）。本回合的 `user` 記錄不得計入歷史或群組邊界。 | U |
| REQ-CTX-005 | 壓縮在背景執行，不阻塞任何回合：`schedule()` 不 await；回合開始時 `preempt(session_id)`，只取消同一個 session 的請求。每個 session 同時至多一個壓縮；失敗次數以 `start_seq` 為鍵，達 `max_attempts_per_span` 即放棄直到 `start_seq` 前進。壓縮失敗不得改變回合的 `reason`。 | I |
| REQ-CTX-006 | 摘要以 `role="summary"` 記錄追加到 session：`covers`（由程式計算的連續前綴）、`text`、`model`、`fidelity`、`schema_version`。原始 user／assistant 記錄永不刪改，仍留在 FTS 索引；摘要本身不進索引。重啟後由 `load_summary()` 讀回。 | I |
| REQ-CTX-007 | 摘要只在回合邊界換入：被 `covers` 涵蓋的 seq 不進歷史（`load_recent_turns(since_seq=…)`），摘要以 `system` 插在歷史之前並標明「自己先前寫的、未經查證」與 `[earlier turns omitted]`。換入前後，保留區的訊息必須逐位元組相同；工具續答之間不得換入。 | I |
| REQ-CTX-008 | 摘要的輸入是「使用者聽到的版本」：`user` 與 `assistant` 角色必須保留；assistant 記錄套用 `narration_text + display_text[:heard_chars]` 與切斷標記，不得把被插話切掉、使用者沒聽到的內容寫成摘要事實。 | U |
| REQ-CTX-009 | 摘要必須通過保真檢查：從被覆蓋原文抽出的數字、latin 名稱（≥4 字元）與 `sess:`／`mem:`／`note:`／`report:` id，至少 80% 出現在摘要中（`fidelity_min`）；未達即作廢、不寫入，並計入該 `start_seq` 的失敗次數（達 `max_attempts_per_span` 才停）。上一份摘要會一起送進壓縮請求，但固定的摘要上限可能讓較舊的細節淡出：只有新區段是硬性要求，舊細節靠原文保留（仍可檢索）。 | U |
| REQ-CTX-010 | 壓縮可以產生永久記憶，但只能新增，且由程式執行：模型在 `save_summary` 附帶一筆 `memory_candidate`（`kind`／`body`／`reason`），程式通過 gate 後才呼叫 `write_memory`。與既有記憶正規化重疊 ≥80% 即拒絕；每次壓縮最多 `memory_ops_max`（1）筆；`source_session` 由程式帶入；`reason` 前置 `compression <summary seq>: `；每次套用寫一筆記憶稽核。不得 `update`／`merge`／`forget`。 | I |
| REQ-CTX-011 | 安全網只在估算 ≥ `limit` 時動作，依序：① 縮舊工具結果的 `content`（保留最新一輪；保留前 50% 與後 25%，中間標 `[... N chars omitted]`）② 移除檢索片段 ③ 移除保留區之外的舊歷史。保留區與工具組永不整組刪除（`assistant(tool_calls)` 與 `tool` 訊息同進同出）；精簡後仍超 → 照常送出並記 `ERR-AGT-005`。 | U |
| REQ-CTX-012 | Provider 必須送出 `stream_options.include_usage` 並保留 `Usage` 事件。實測 `prompt_tokens` 小於估算的 70% 時視為伺服器端截斷，記 warning 且不得用該值校正；其餘情況以 `measured/expected` 的 EWMA 校正。 | U |
| REQ-CTX-013 | 壓縮請求有獨立的 prefill 上限（`compress_first_token_ms`）、輸出上限（`summary_max_tokens`）與總截止時間（`summary_timeout_ms`），且前兩者分別以 `first_token_ms`／`max_tokens` 傳入；不得套用對話的 `first_token_budget_ms`。逾時以總截止時間為準。 | U |
| REQ-CTX-014 | 歷史不得有第二個隱形上限：`load_recent_turns(since_seq)` 回傳該 seq 之後的全部 user／assistant 記錄，不套用 40 回合切片；超出 256 KiB tail 時從檔頭補讀。 | I |

## 系統（SYS）

| ID | 需求 | V |
| --- | --- | --- |
| REQ-SYS-001 | daemon 正常結束後重啟，session 無遺失；載入時遇到被截斷的最後一行即丟棄並記 warning。 | I |
| REQ-SYS-002 | LLM 不可達時 3 s 內給出一句明確訊息，不重試迴圈、不無聲懸置。 | I |
| REQ-SYS-003 | 預設 log 不含音訊與工具內容本文；工具輸出中的疑似秘密在寫入 log 前遮蔽。 | U |
| REQ-SYS-004 | 啟動 ≤2 s，否則指出缺少哪個依賴與原因。 | I |
| REQ-SYS-005 | 啟動自檢以 `notice` 回報：server 數、工具數、失敗項、待回報事項。 | I |
| REQ-SYS-006 | 每次 LLM 請求注入環境：時間、日期、時區、工作目錄、OS、使用者名稱。 | U |
| REQ-SYS-007 | 每 session 統計 token 與估計費用，可由 `/whoami` 查詢。 | I |
| REQ-SYS-008 | 設定不合法時拒絕啟動，指出鍵名；未知鍵視為錯誤。 | U |
| REQ-SYS-009 | 前端斷線不影響任務；重連後可看到期間產生的事件摘要。 | I |
| REQ-SYS-010 | 所有對外呼叫（LLM、MCP）有明確逾時；無任何無限等待的路徑。 | R |
| REQ-SYS-011 | 持久資料只寫入 `.mind/`；刪除 `.mind/` 後不留下任何使用者資料。socket 與 pid 等執行期檔案放 `$XDG_RUNTIME_DIR`（未設則 `/tmp`），正常關閉時刪除。 | I |
| REQ-SYS-012 | 不安裝 systemd unit、不寫入 `~/.local/bin`、不做自動背景啟動；CLI 連不上 daemon 時以結束碼 3 結束並印出啟動指令。 | I |
| REQ-SYS-013 | `mind daemon` 預設等於 `start`；`stop` 以 socket 旁的 pid 檔送 SIGTERM 並等行程結束（上限 10 s，逾時不送 SIGKILL）；`restart` 先停再於同一行程接手，不留背景行程。pid 檔已死、指向非 `mind` 行程、或缺少而 socket 仍被服務時不得送訊號，須回報並以結束碼 1 結束。行程身分的查法依平台：Linux 讀 `/proc/<pid>/cmdline`，macOS 用 `ps -p <pid> -o command=`；查不到名稱時視為「無法確認」，不得送訊號。 | U |
| REQ-SYS-014 | 支援平台為 x86_64 Linux 與 arm64 macOS，**語音能力對等**：收音、播放、暫停後續播、三種插話模式、三步校正都要在兩個平台成立。播放與收音後端由 `[audio] player` 選（`auto`／`miniaudio`／`alsa`）；指名本平台沒有的後端即拒絕啟動（`ERR-CFG-004`），不得靜默回退。安裝腳本在 macOS 上不得嘗試安裝 GPT-SoVITS（上游只有 CUDA 與 CPU 建置）；引擎本身仍可指向另一台機器的 `gpt_sovits_url`。 | U |

## 待決與已知不足

| # | 事項 | 影響 | 處置 |
| --- | --- | --- | --- |
| OPEN-1 | 持續監聽缺說話者辨識，無法區分使用者與電視 | REQ-VOICE-005 可能無法達標；緩解為喚醒詞或按鍵 | — |
| OPEN-2 | ~~中英混說的第一版 TTS 只做英文~~ | 已解決：聲音改為回合層級、中文為預設（ADR-0020）。剩下的待決是「中文聲音念英文片段的腔調是否可接受」（只能由人耳判定），以及「agent 在執行中自己切換聲音」列為後續（需要新增核心→前端的控制訊息，另立 ADR） | — |
| OPEN-3 | 永久記憶無人工審核，會漂移 | REQ-MEM-003 只解衝突，不解錯誤；需定期自我整理，尚未設計。ADR-0022 只允許壓縮「新增」記憶、不改寫，因此漂移風險不變 | — |
| OPEN-11 | `memory.permanent_budget_tokens` 仍沒有消費者：永久記憶全量注入 | 目前只有 3 則、約 1 KB，不構成問題；它已計入 prompt 估算，總量由壓縮守住。等真的逼近上限再做「整則取捨＋可見的省略標記」，不得靜默丟 | — |
| OPEN-4 | 800 ms 門檻造成 790／850 ms 的體驗斷差 | 接受；以實測決定是否改為自適應 | — |
| OPEN-5 | 子代理報告的來源可被捏造，尚無自動比對 | 已緩解：報告記錄含 `sources` 與 `fetched`（runner 記錄的實際 URL），可由人比對；自動比對（footer URL ∈ `fetched`）列為下一步。子代理內容另有 `.mind/reports/` 可查，見 REQ-SUB-010、REQ-MEM-011 | — |
| OPEN-7 | ~~語音擷取管線在加入 AEC 後無聲~~ | 已解決：原因是能量 VAD 的 hangover 把句子切斷，與 AEC 無關。改以「辨識文字停止變動」判定結束 | — |
| OPEN-8 | 寬頻回音的 AEC 不足 | 合成音 36–42 dB，真人語句只有 3.0–3.4 dB（20·log10）；soundbar 的等化讓回音非線性 | `aec` 模式在耳機與高 ERLE 環境可用（REQ-VOICE-011）。本機房間量到 1.5–1.7 dB，因此校正會選 `door`：播放中只收超過「AEC 殘餘回音 × 2」的音框（REQ-VOICE-014），要壓過喇叭才插得斷；這不是程式問題，是回音路徑 |
| OPEN-9 | `web.fetch` 的 URL 與 `web.search` 的查詢字串原樣寫入 `.mind/audit/` 與 `tool.result` 事件；URL 帶 token 時憑證落盤。REQ-SYS-003 只涵蓋工具輸出，未涵蓋參數 | 接受：單人本機。緩解為 `mind.toml` 的 `"web.fetch" = "deny"`；要根治需在 gateway 對 `args` 做查詢值遮蔽，另立需求 | — |
| OPEN-10 | ~~`tools.inline` 讓回合停在工具上，使用者下一句只能排隊~~ | 已解決：查資料改由 `subagent.spawn` 執行，父層回合掛起，使用者可繼續說話；`inline` 預設空，只留給確定短的同步工具 | — |
| OPEN-6 | 檢索把問句本身與答案同權 | 已緩解：與查詢完全相同的片段降權到最後（當前問句在檢索前已入索引，必然命中）。仍有排序調校空間，例如回合級聚合 | — |
