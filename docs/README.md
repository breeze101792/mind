# mind — 設計文件

狀態：draft（P1、P1.1、P1.2、P1.3、P1.4 已實作；P2 進行中；ADR-0023 已實作、macOS 實機未驗）· 更新：2026-12-02

## 這是什麼

一個常駐的個人助理，跑在使用者自己的 macOS（arm64）或 Linux 工作站上，兩者能力對等。用中文對話，程式與註解用英文。它要像助理一樣工作：能立刻回話、能離開去把事做完、該開口時開口、不該開口時閉嘴，並且自己累積記憶。工具全部經 MCP，語音在第二階段接上。

## 不可動的約束

1. 溝通與文件中文；程式、註解、識別字英文。
2. 文字先行，音訊後接；共用同一個核心。
3. 工具只有一個入口：MCP；權限在自己的 gateway 攔（協議沒有審批機制）。
4. 播報是機制，不是提示詞。
5. 每回合存兩份：顯示的、講出來的；打斷點要回饋給模型。
6. 三層記憶，agent 自主寫，有 schema 版本，檢索從 FTS5 起。
7. Subagent 不繼承父對話，只拿簡報、只回摘要、有預算。
8. 延遲：文字首字 1 s；語音端到端 1.2–2.0 s。
9. 單使用者、本機、無認證。不做 web UI、向量資料庫、多使用者。
10. 不安裝到系統。`uv run` 從 repo 執行，持久資料在 `./.mind/`，刪除即完全移除；socket 與 pid 放 runtime 目錄（ADR-0010）。

## 閱讀順序

1. `requirements/scope.md` — 做什麼、不做什麼、MVP 線、風險。
2. `requirements/requirements.md` — 132 條可驗證需求。
3. `requirements/flows.md` — 十二條流程與錯誤行為。
4. `architecture/overview.md` — 模組、依賴方向、併發、五個最危險的正確性問題。
5. `architecture/conversation-state-machine.md` — 對話狀態機的權威圖；改動執行緒、閘門、插話或報告路徑前先看它。
6. `architecture/modules/` — 每個模組的 PROVIDES／REQUIRES／不變量／錯誤碼／驗證。
7. `contracts/` — 事件協議、訊息 schema、CLI、傳輸。
8. `testing/` — 策略、431 個測試案例、追溯矩陣。
9. `operations/` — 建置、佈署、依賴與授權。
10. `architecture/decisions/` — 二十三個決策與被否決的替代方案。
11. `research/` — 語音與 MCP 的事實查證（含來源）。

## 文件索引

| ID | 檔案 | 內容 | 狀態 |
| --- | --- | --- | --- |
| — | `requirements/scope.md` | 範圍、分期、MVP、假設、風險 | draft |
| REQ | `requirements/requirements.md` | 132 條需求（CONV／TOOL／WEB／JOB／NARR／MEM／SUB／VOICE／CTX／SYS） | draft |
| — | `requirements/flows.md` | F-01～F-12 流程與錯誤對照 | draft |
| — | `requirements/features/README.md` | 功能索引與每項功能的邊界 | draft |
| — | `architecture/overview.md` | 系統形狀、模組清單、依賴、併發、資料流 | draft |
| MOD-0001 | `architecture/modules/daemon.md` | 生命週期、socket 轉接、關閉順序 | draft |
| MOD-0002 | `architecture/modules/event-bus.md` | 事件匯流排、丟棄規則 | draft |
| MOD-0003 | `architecture/modules/agent-loop.md` | 回合狀態機、context 組裝、定稿 | draft |
| MOD-0004 | `architecture/modules/narration.md` | 播報決策與朗讀佇列 | draft |
| MOD-0005 | `architecture/modules/jobs.md` | 任務、runner、預算、取消、journal | draft |
| MOD-0006 | `architecture/modules/tool-gateway.md` | 權限、驗證、截斷、稽核 | draft |
| MOD-0007 | `architecture/modules/mcp-manager.md` | server 生命週期、命名空間、健康 | draft |
| MOD-0008 | `architecture/modules/llm-provider.md` | provider 介面與串流事件 | draft |
| MOD-0009 | `architecture/modules/memory.md` | 三層記憶、索引、檢索 | draft |
| MOD-0010 | `architecture/modules/config.md` | 設定與權限策略 | draft |
| MOD-0011 | `architecture/modules/audio-pipeline.md` | 音訊管線（P2） | draft |
| MOD-0012 | `architecture/modules/toolshell.md` | 自家唯讀 shell MCP server | draft |
| MOD-0013 | `architecture/modules/subagents.md` | 子代理：獨立 context、受限工具、預算、摘要 | draft |
| MOD-0014 | `architecture/modules/websearch.md` | 自家網頁取用 MCP server：搜尋與抓取 | draft |
| MOD-0015 | `architecture/modules/compression.md` | prompt 估算、安全網精簡、背景壓縮與記憶 gate | draft |
| — | `architecture/data-model.md` | 實體、欄位、儲存、生命週期、遷移 | draft |
| — | `architecture/conversation-state-machine.md` | 對話狀態機的權威圖（Mermaid）：執行緒、擷取、插話、播放、報告；**改動狀態機或常數時必須同步** | current |
| ADR-0001 | `architecture/decisions/ADR-0001-cascade-voice.md` | 串接式語音而非即時音訊模型 | accepted |
| ADR-0002 | `architecture/decisions/ADR-0002-daemon-frontend.md` | 常駐 daemon，前端只顯示 | accepted |
| ADR-0003 | `architecture/decisions/ADR-0003-mcp-only-tools.md` | 工具只走 MCP，權限在自家 gateway | accepted |
| ADR-0004 | `architecture/decisions/ADR-0004-single-brain.md` | 單一大腦，無前置意圖分類 | accepted |
| ADR-0005 | `architecture/decisions/ADR-0005-memory-layers.md` | 三層記憶，FTS5 起 | accepted |
| ADR-0006 | `architecture/decisions/ADR-0006-narration-as-mechanism.md` | 播報是機制不是提示詞 | accepted |
| ADR-0007 | `architecture/decisions/ADR-0007-dual-transcript.md` | 雙軌對話紀錄 | accepted |
| ADR-0008 | `architecture/decisions/ADR-0008-restart-policy.md` | 重啟不續跑任務，但回報 | accepted |
| ADR-0009 | `architecture/decisions/ADR-0009-english-first-voice.md` | 語音第一版只做英文 | superseded（ADR-0020） |
| ADR-0010 | `architecture/decisions/ADR-0010-no-system-install.md` | 不落地到系統 | accepted |
| ADR-0011 | `architecture/decisions/ADR-0011-report-provenance-and-recall.md` | 報告帶引註，舊記錄用拉的 | accepted |
| ADR-0012 | `architecture/decisions/ADR-0012-playback-cut-report.md` | 播放切點由前端回報位置，文字仍由核心定稿 | accepted |
| ADR-0013 | `architecture/decisions/ADR-0013-door-barge-in.md` | `door` 模式：門檻取自自身回音，判定用原始音框，低於門檻不進辨識 | accepted |
| ADR-0014 | `architecture/decisions/ADR-0014-pause-then-resume.md` | 插話先暫停（停止寫入）再確認或恢復；播放管線縮到 4 KiB | accepted |
| ADR-0015 | `architecture/decisions/ADR-0015-hold-report-until-you-stop.md` | 使用者說話時不出聲；背景結果併入下一句的回答 | accepted |
| ADR-0016 | `architecture/decisions/ADR-0016-door-only-for-the-onset.md` | `door` 只管起音；`pause` 成立就改用一般 VAD（計數與餵入） | accepted |
| ADR-0017 | `architecture/decisions/ADR-0017-mute-the-rest-of-a-cut-turn.md` | 插話成立後，已切回合的其餘輸出全部靜音；記帳保留 | accepted（已實作） |
| ADR-0018 | `architecture/decisions/ADR-0018-one-owner-for-the-ack.md` | 確認語只在該回合尚未出聲時播；模型不得預告工具呼叫 | accepted（已實作） |
| ADR-0019 | `architecture/decisions/ADR-0019-synthesis-and-playback-are-two-stages.md` | 合成與播放是兩個階段，中間一個 clip；epoch 擋遲到的音訊 | accepted（已實作） |
| ADR-0020 | `architecture/decisions/ADR-0020-one-voice-per-turn.md` | 聲音在回合層級決定；取代 ADR-0009 | accepted（已實作） |
| ADR-0021 | `architecture/decisions/ADR-0021-trim-provider-padding.md` | 頭尾靜音由 provider 宣告、播放側修剪 | accepted（已實作） |
| ADR-0022 | `architecture/decisions/ADR-0022-context-compression.md` | 上下文以壓縮為主，丟棄只當安全網；80% 觸發、保留最近 8 組、記憶只新增 | accepted（已實作） |
| ADR-0023 | `architecture/decisions/ADR-0023-platform-audio-backend.md` | 播放與收音抽成裝置埠；macOS 用 miniaudio、Linux 保留 aplay；ffmpeg 後端否決（實測 2.2 s 超前） | accepted（已實作，實機未驗） |
| ADR-0024 | `architecture/decisions/ADR-0024-local-qwen3-tts.md` | 本機 Qwen3-TTS（speech.cpp + Vulkan）作為第三個合成引擎 | accepted（已實作） |
| IF-0001 | `contracts/protocols.md` | 傳輸、MCP 傳輸、LLM 串流、時間單位 | draft |
| IF-0002 | `contracts/schemas.md` | 事件 schema、設定 schema、事件不變量 | draft |
| IF-0003 | `contracts/cli.md` | 命令語法、互動指令、結束碼 | draft |
| — | `testing/TEST_PLAN.md` | 策略、替身、非確定性、實機測試台 | draft |
| T | `testing/cases.md` | 431 個測試案例（含 12 個需真模型的對話案例、13 個校正案例、30 個 CTX 案例） | draft |
| — | `testing/trace.md` | REQ ↔ T 追溯矩陣 | draft |
| — | `operations/build.md` | 工具鏈、目錄、命令、測試替身 | draft |
| — | `operations/calibration.md` | 音訊與 AEC 的校正程序 | draft |
| — | `operations/deploy.md` | 兩個終端啟動、路徑、升級、診斷、解除安裝 | draft |
| — | `operations/repos.md` | 依賴、授權、排除清單 | draft |
| — | `operations/agent-config.md` | 要貼進 AGENTS.md／CLAUDE.md 的條文 | draft |
| — | `research/voice-agent-cpu-zh-en.md` | 語音模型與延遲的事實 | 完成 |
| — | `research/whisper-cpp-context-prompt.md` | whisper.cpp 的上下文提示、串流、CPU 成本 | 完成 |
| — | `research/mcp-facts.md` | MCP 2026-07-28 的規格事實 | 完成 |
| — | `research/kokoro-naturalness-2026.md` | 串流 TTS 與 Kokoro 音色、參數、缺陷 | 完成 |
| — | `research/barge-in.md` | 打斷（barge-in）機制、AEC 門檻與 soundbar 事實 | draft |
| — | `research/kokoro-naturalness-2026.md` | Kokoro 2.0.1 自然度、分塊與替代模型事實 | draft |
| — | `research/tts-gpu-2026.md` | GPU TTS 替代 Kokoro：授權、VRAM、RTF、盲測排名、CUDA wheel | draft |
| — | `research/agent-memory-provenance.md` | Letta／Mem0／Zep／LangMem／OpenAI 的記憶來源、原文、檢索、失效與自我輸出污染 | draft |
| — | `research/emotion-aware-asr-cpu-2026.md` | ≤3B 情緒感知 ASR 的參數量、標籤集、CPU 成本、授權與中文證據 | draft |
| — | `research/asr-options-2026-12.md` | 2026-12 本地中英串流 ASR 選項：X-ASR、CPU RTF、定稿預算、音訊 LLM、語意端點 | draft |
| — | `research/qwen-asr-2026.md` | Qwen3-ASR 的四條路徑：託管即時、0.6B／1.7B 開放權重、Omni、端點能力 | draft |
| — | `research/hosted-asr-zh-en-2026.md` | 託管中英 STT 的延遲、價格、資料保留與 code-switch 支援 | draft |

未建立：`ui/`（唯一介面是純文字 CLI，其契約在 `contracts/cli.md`；無視覺設計需求）、`security/`（併入 `architecture/modules/tool-gateway.md` 與 `toolshell.md` 的路徑與權限章節）、`reference/`（尚無程式碼）、`hardware/`（跑既有工作站，無自製板卡）。

## 關鍵決定摘要

| 問題 | 答案 | 理由 |
| --- | --- | --- |
| 語音架構 | 串接式 ASR→LLM→TTS | 工具呼叫可靠、可除錯、可換模型（ADR-0001） |
| 行程形狀 | 常駐 daemon + 笨前端 | 任務與音訊要跨終端存活（ADR-0002） |
| 工具機制 | 全部 MCP，權限在 gateway | 協議無審批機制（ADR-0003） |
| 意圖分類 | 不做，單一大腦 | 少一次往返（ADR-0004） |
| 記憶 | 三層、FTS5、agent 自主寫 | 三種語意不同的資料（ADR-0005） |
| 何時出聲 | 800 ms／20 s／60 s 門檻 | 可測、可預期（ADR-0006） |
| 講過什麼 | display／spoken 雙軌 | 模型必須知道自己實際說了什麼（ADR-0007） |
| 重啟 | 不續跑，標 orphaned 並回報 | 副作用不可重複（ADR-0008） |
| 語音語言 | 中文聲音為主，`voice_policy` 選 `zh`／`auto_turn` | 中英同句合成無可信證據；Edge 沒有 `zh-*` multilingual 聲音（ADR-0020） |
| 安裝方式 | 不安裝，`uv run` + 專案內 `.mind/` | 使用者要求不動系統（ADR-0010） |
| 報告引註 | 子代理 footer 宣告來源，程式解析；報告回合說出來源 | 400 字元截斷把證據切掉，模型只能講結論（ADR-0011） |
| 舊記錄 | 存全部、索引分層、**不自動注入**；模型主動 `memory.search`／`show` | 使用者要求舊記錄不得每回合浮出，但追問時要查得到（ADR-0011） |
| 播放切點 | 前端回報 `heard_chars`，核心寫 `playback` 記錄 | 播放晚於回合收尾，核心無法觀測；文字仍由核心定稿（ADR-0012） |
| 平台 | macOS arm64 與 x86 Linux 能力對等；播放／收音經一個裝置埠 | ffmpeg 後端實測超前 2.2 s，做不到 ADR-0014 的暫停與 AEC 對齊；miniaudio 的 pull 模型直接對上切片語意（ADR-0023） |

## 現狀與下一步

- 設計文件完成。
- 垂直切片已實作並可跑：config、bus、llm（mock + Ollama）、memory（session／永久記憶／筆記／稽核／FTS5 索引與檢索）、MCP client、toolshell、gateway、narration、jobs、agent、daemon、CLI。主機測試 464 通過、1 個 skip（T-AUD-67 不可達分支）、25 個實模型案例未執行。
- P2 進行中：`audio/` 已有 VAD、端點、串流 ASR、TTS（Kokoro／Edge／GPT-SoVITS）、麥克風／喇叭前端與 AEC；**插話的機制已實作**（見下條）。
- 插話的四項設計已實作：切點回報（ADR-0012、`speech.report`、`playback` 記錄）、可搶佔播放（20 ms 切片）、待播佇列上限、AEC 參考重採樣。四項的契約在 `architecture/modules/audio-pipeline.md`、`agent-loop.md`、`contracts/schemas.md`；驗證案例 T-AUD-11～26、T-CONV-10～12、T-AGT-28～30。
- AEC 已接入並實測：loopback 82 dB、房間合成音 36–42 dB、房間真人語句僅 3.0–3.4 dB（OPEN-8；2026-12-03 起 ERLE 用 20·log10，舊文件是它的一半）。`mind-audio calibrate` 會自動量測並決定插話模式（`half-duplex`／`aec`／`door`，ADR-0013）；`door` 已實作，門檻是第 2 步量到的「AEC 殘餘回音 × 2」，實機 10 分鐘觀察尚未執行。尚未實作：Silero VAD、`asr.partial` 上報、ruff／mypy。
- ADR-0015 已實作：`input.state`（前端→daemon 的擷取狀態）、播放執行緒的擷取閘門、核心在擷取期間不排 `report` 回合、下一則 `input.text` 併入待回報的任務，`report_hold_max_ms`（60 s）到期則降級為獨立報告回合。驗證案例 T-AGT-32～48、T-AUD-55～59、T-DMN-07～10、T-CFG-10～11。
- 顯示層已實作：`audio/display.py`（MOD-0011「顯示層」，T-AUD-38～43、45 主機通過，T-AUD-44 實機未執行）。partial 只印新增的字，一句話佔一個段落；回答與 partial 不會互相插入；沒有游標控制。`frontends/cli.py` 的流式輸出不在此輪。
- 未解問題：`requirements.md` 的 OPEN-1（說話者辨識）、OPEN-3（記憶漂移）、OPEN-5（來源可被捏造，`sources`／`fetched` 已分開存放，尚無自動比對）與 OPEN-6（檢索排序）。
- P1.3（報告引註與回溯查詢）已實作：footer 解析、`.mind/reports/`、`memory.search`／`memory.show`、報告 renderer 與來源子句。`mind.toml` 已加 `[reports]` 與兩個工具權限，**daemon 需重啟**才生效。
- P1.4（上下文壓縮）已實作：ADR-0022 ＋ MOD-0015。80% 觸發、背景壓縮、保留最近 8 組原句、摘要只在回合邊界換入、原文永久保留；超預算時才走安全網（先縮工具輸出）。`compression.py`、provider 的 `include_usage` 與 per-call 首字上限、`summary` 記錄、記憶只新增與稽核都在同一次變更；`[context]` 十三鍵已進 `mind.toml.example`。主機測試 564 通過、1 個 skip；`compression.py` 行與分支覆蓋 100%（`pytest-cov`）；200 回合的多輪壓縮腳本驗證摘要鏈、尾巴不變、記憶 gate 與原文可回溯。T-CTX-20（壓縮在飛時的首字延遲）待實機。
- 下一步是語音確認（audio 前端不答 `permission.request`，語音回合遇到 `ask` 只能等 `timeout_voice_ms`）；按鍵／喚醒詞觸發排在 P2 尾端。P1.4 的實機驗證只剩 T-CTX-20。
- macOS 支援（ADR-0023，**已實作、實機未驗**）：文字模式在 macOS 已可跑（daemon、socket、CLI、`--stop` 實測通過）；裝置層換成一個埠（`audio/player.py`、`player_miniaudio.py`、`player_alsa.py`、`capture.py`），macOS 用 miniaudio、Linux 保留 `aplay`／`arecord` 但本次沒有機器重驗。`start.sh` 可在 bash 3.2 執行、`daemon --stop` 改用 `ps` 判身分（無法確認時不送訊號）、`setup.sh` 在 macOS 拒絕 GPT-SoVITS。主機測試 604 通過、1 skip。待實機：TCC 授權、`lag_ms`／`playback_buffer_ms`、插話到喇叭真正安靜的 300 ms、熱插拔、10 分鐘觀察。
- 實作後 `tester` 接手 `testing/`、`toolchain-engineer` 接手 `operations/`。

## 修訂記錄

| 日期 | 變更 |
| --- | --- |
| 2026-11-18 | 初稿。 |
| 2026-11-18 | challenger 第一輪（4 critical、10 major）：改為「每個工具呼叫都是任務」；加入每 session 回合佇列；`close_turn` 定稿順序；權限以 session 定址；中文改為單字＋二字組斷詞；補錯誤碼測試；合併報告以一則 `job.report` 帶多個 `job_ids`。 |
| 2026-11-18 | challenger 第二輪：修正快速路徑重複報告（`claimed_by_turn`）；掛起回合仍寫入 session；`close_turn` 改為先送出再封閉；`jobs` 呼叫 `narration.close_job`；報告合併歸 `agent`；outbox 呼叫點補上。 |
| 2026-11-20 | ADR-0011：報告帶引註（footer → `sources`／`unresolved`）、`JobResult.summary` 上限改為 `reports.max_chars` 並廢除 400 字元、`.mind/reports/` 與 `memory.search`／`memory.show`、檢索 `label` 與 `AUTO_RETRIEVAL_KINDS`。需求 86→96、測試 191→215（案例數以 `cases.md` 的 ID 為準，順帶修正 NARR 的舊誤差）。起因是一次天氣查詢：子代理標了推估，報告只講了結論。 |
| 2026-11-20 | ADR-0011 實作與兩輪審查修正：payload 補 `brief`（報告標題與檢索查詢不再落成工具名）；`ERR-SUB-001` 仍寫報告記錄；renderer 把插入值壓成單行、標頭帶 `job_id`、`已讀取` 只給次數；來源子句改為「依子代理所述」且只進聲音回合的 `spoken_text`；`report_id`／筆記 `slug` 驗證（修掉既有的路徑穿越）；索引啟動時真的重建。需求 96→97、測試 215→229。 |
| 2026-11-21 | ADR-0012 實作與兩輪審查：`speech.report`（切點凍結、洞口夾在丟棄句起點、narration 自帶回合）、可搶佔播放（20 ms 切片 + 50 ms 靜音看門狗）、佇列上限、AEC 幀對齊／重採樣／carry flush；核心側 `cancel` 四分支（suspended 不再被 `last_finalised` 遮蔽）、`narration_text` 入記錄、`speech.report` 讀取移出事件迴圈、session id 路徑限制與 socket `chmod 0600`。測試案例 229→242、測試函式 220→278；22＋4 個變異檢查。 |
| 2026-11-25 | 插話的確認改成看**文字**：能量到 500 ms 只代表「可以算數」，暫停持續到辨識定稿；有文字且這段話 ≥ 500 ms 才 `turn.cancel` 並把話送出，沒有文字就恢復。`door` 模式在暫停期間把真正的安靜（`< vad_threshold`）餵進管線，否則它看不到句子結束、永遠不會定稿；回音尾巴那一段仍然丟掉。三個數字不變。案例 T-AUD-34／48 改寫，新增 T-AUD-53～54；測試 339。 |
| 2026-11-25 | 修正誤判插話的殘字：暫停期間辨識完成的語句不送出，恢復時 `pipeline.discard()` 清掉 VAD／部分稿／pre-roll／辨識器。實測「為」一聲在答案講完後變成一個回合。案例 T-AUD-51～52；兩個測試都在沒有修正時失敗。 |
| 2026-11-25 | ADR-0014：插話兩階段。門檻成立（200 ms）先**暫停**——播放器停止寫入，佇列與回合全部留著；繼續講到 500 ms 才確認（`turn.cancel` + `speech.report`）；安靜 1500 ms 則恢復，從停住的樣本繼續，不重播。`Speaker` 把 OS 管線縮到 4 KiB、`aplay` 緩衝 150 ms，`playback_buffer_ms` 1.88 s → 0.17 s；`PlaybackGate.hold/resume` 凍結播放時間軸。案例 T-AUD-31／34 改寫，新增 T-AUD-46～50；測試 312→335。 |
| 2026-11-25 | 回歸防護：新增 `tests/test_calibrate_cli.py`（CAL-01～11：步驟選擇、部分覆蓋、dry-run、壞檔、報告與未量測輸入），`door` 的中斷補上「恰好一次 `turn.cancel` 與一次 `speech.report`」，`headphones` 覆寫與 `inf` 門檻補測，TTS stderr 三條規則各有測試（T-AUD-34～37）。測試 300→312，案例 242→274；順手修掉 `cases.md` 重複的 `T-NAR-13`（改為 T-NAR-15）與統計表的舊誤差。
| 2026-11-25 | 語音中斷的 stderr 噪音：`tts_edge.stream` 接管 ffmpeg 的 stderr，取消造成的 `Broken pipe` 永不印；真正的解碼失敗只在 `--debug` 印一行。`edge_tts` 的非同步產生器改在自己的事件迴圈內 `aclose()` 修掉洩漏，並在一般模式過濾 `Unclosed client session` 與 `Task was destroyed but it is pending` 這兩則（只濾這兩個字串，其他 asyncio 錯誤照常）。
| 2026-11-25 | ADR-0013：`door` 模式（`barge_in` 第三個值）。門檻 `barge_in_door = speech_level_rms × 2`，判定用原始音框、不用殘餘（本機 ERLE 0.6–1.7 dB，殘餘比值恆真）；低於門檻的音框不進辨識，否則等於把自己的句子錄成使用者的。`transcript` 移除（從來沒有行為）；6–15 dB 這一帶改落 `door`。REQ-VOICE-011 收斂為 `aec` 專屬，新增 REQ-VOICE-014；案例 T-AUD-30～33。 |
| 2026-11-25 | 校正拆成三個可獨立執行的步驟（`mind-audio calibrate [1-3\|名稱]`），只覆蓋該步量到的欄位；衍生值（`echo_path`、`vad_threshold`、`barge_in`）只在相關量測這次跑過時重算，避免過期 ERLE 把人工判定的 `half-duplex` 改回 `aec`。第 2 步多印 `barge-in door`＝原始回音 + 6 dB，也就是使用者要壓過才能插話的音量；用原始回音而非 AEC 殘餘，避免不穩定的 ERLE 進入門檻。`calibration.toml` 格式不變。 |
| 2026-11-25 | 修正語音中斷的崩潰：報告文字含 `arXiv 2606.09900`，`numbers_to_words()` 對小數的整數部分（2606 ≥ 1000）直接索引 `_ONES`，`IndexError` 殺掉 speak thread，整個 session 沒聲音。改成整數部分先分組（兆／十億／百萬／千），超過最大尺度改逐位讀；前導零的識別碼逐位；`_speak_loop` 另加容錯：單句 sanitize 失敗只丟棄該句並回報 `truncated`。需求 108→109（REQ-VOICE-019）、案例 324→326（T-AUD-72／73）；測試 393→398 通過。 |
| 2026-11-25 | ADR-0017：插話成立後，已切回合的其餘輸出全部靜音。`_handle_interrupt()` 只清一次佇列，但 `turn.cancel` 之後 daemon 最多還要 1 秒才關掉串流，期間的 delta 與 `assistant.end` 尾句會再被排入；播放閘門把它們扣到使用者講完，於是舊答案在糾正之後又播。改成記下已切的回合（單一格，`active_turn`）：不顯示、不排佇列，但 `shown` 與 `resolve()` 照做（切點回報不能斷）。同時把插話呼叫的狀態機與 20 個案例寫進 `conversation-state-machine.md`；維持「文字＋500 ms」的成立規則（REQ-VOICE-018）。需求 106→108、案例 314→324（T-AUD-62～71）；ADR-0017 已實作，主機測試 393 通過、1 個 `unverified`（T-AUD-67 防禦分支）。 |
| 2026-11-25 | ADR-0016：`door` 只管起音。插話暫停後，播放器停止寫入，`far_active` 卻仍為真，門檻繼續用「自身回音 × 2」；尾巴過去後正常音量（0.018）低於門檻（0.036），每一幀都把 `burst_ms` 歸零，1 秒 6 個字只累積到 384 ms，低於 500 ms 被丟棄。改成暫停後 `BARGE_IN_ECHO_TAIL_S`（0.3 s，管線＋`aplay` 緩衝）過去就切回 `vad_threshold` 並把音框餵進辨識；尾巴之內仍用 door 擋自己的回音。需求 105→106（REQ-VOICE-016）、案例 312→314（T-AUD-60／61）；`conversation-state-machine.md` 同步。 |
| 2026-11-25 | 新增 `architecture/conversation-state-machine.md`：把「你講話 → 端點 → 回合 → 工具／子代理 → 報告或合併 → 播放」整條路徑畫成 Mermaid，含擷取迴圈、仲裁器、播放執行緒、核心回合與回滾、以及一次 384 ms 被丟棄的真實時序；附生效常數與四個已知取捨。硬性規則：改動狀態機或常數必須在同一變更更新此檔。 |
| 2026-11-25 | `mind daemon` 加上 `--stop`／`--restart`，預設仍是 `--start`。pid 檔就在 socket 旁，`--stop` 先確認 pid 活著、cmdline 名稱是 `mind`，才送 SIGTERM 並等 10 s；`--restart` 由同一個指令行程先停舊的再接手，不留背景行程。起因是一次測試：daemon 從 11/19 跑著，不認識新前端的 `input.state`，把合併邏輯整個跳過，而 `bad_request` 只回到前端、被忽略。需求 104→105、案例 308→312（T-DMN-11～14）。 |
| 2026-11-25 | ADR-0015：使用者說話時不出聲，背景結果併入下一句回答。前端新增 `input.state`（擷取狀態，`input.text` 必先於 `capturing=false`）；播放執行緒在擷取期間不開播；核心在擷取期間不排 `report` 回合，下一則 `input.text` 收養整批任務、同一則回覆先答問題再講結果；等待上限 `report_hold_max_ms`（60 s）到期則降級為獨立報告回合。合併回合不發 `job.report`、不寫 outbox、`kind=user` 帶 `report_ids`；來源子句改以 `job_ids` 而非 `kind` 為條件。需求 101→104，案例總數 308（T-AGT-32～48、T-AUD-55～59、T-DMN-07～10、T-CFG-10～11）；主機測試 372 通過、25 個實模型案例未執行。 |
| 2026-11-25 | 邊界案例盤點與兩個缺陷修正：暫停中 AEC 失效降級為 `half-duplex` 時沒有清 `pause`，watchdog 會一直 hold，播放器不續播、麥克風不再開（session 卡死）；`numbers_to_words` 對超過 Python 4300 位上限的數字會在 `int()` 拋錯（違反「never raises」），改成長度超過 15 位就直接逐位讀。新增 23 個案例（T-AUD-74～90、T-AGT-49～52、T-DMN-15～16，共 35 個測試），6 個 mutant 檢查確認有鑑別力。案例 337→360；主機測試 435 通過、1 個 `unverified`（T-AUD-67 不可達分支）。 |
| 2026-11-25 | 顯示層：`audio/display.py` 的契約（`line`／`chunk`／`end`／`stream`／`streaming_partial`／`close`）寫進 MOD-0011。partial 只印新增的字，一句話佔一個段落；回答串流中 partial 讓位；不做游標控制。刪除 `CLEAR_LINE`、`PARTIAL_LINE_OPEN` 與寬度感知的 `live()`。案例 274→282（T-AUD-38～45）。起因是終端太窄時提示行殘字、partial 整段重印。 |
| 2026-11-25 | ADR-0016 改寫：`door` 只管起音，`pause` 成立的那一刻起計數與餵入都改用 `vad_threshold`，不再等 0.3 s 的回音尾巴。先前的尾巴版本會切掉短句（0.64 s 的「说中文」只剩 256 ms 計入）；現在整段都算，代價是每次暫停多算約 0.2 s 的緩衝回音（咳嗽 424 ms 仍低於 500，前提是緩衝 <276 ms），而且緩衝的助理聲音會混進辨識（已觀察多次，接受）。移除 `BARGE_IN_ECHO_TAIL_S`；T-AUD-60／61 改寫，狀態機 A/B/C/D 與常數表同步。 |
| 2026-11-27 | ADR-0018：一句話只能有一個主人。實測一次語音回合裡，模型先串流「我幫你查一下八G能跑的。」，數秒後機制又播「我查一下。」——`REQ-TOOL-015` 當時寫「一律先播確認語」，所以程式沒錯，是規格讓兩個寫入者都出聲。改成：工具超過門檻仍掛起回合，但只有在本回合尚未產生顯示文字（`"".join(context.display).strip()` 為空）時才播確認語；system prompt 同時禁止模型預告工具呼叫。`inline` 走同一條守門；`progress`、`spoken_text` 公式、報告與合併路徑不動。需求改寫 REQ-TOOL-014／015、REQ-NARR-002／005；案例 360→365（T-NAR-16～20）。 |
| 2026-11-27 | ADR-0019／0020／0021：使用者回報「中英文句子輪流換聲音」與「句與句之間停頓很長」。量到的事實：edge 每段音檔尾巴靜音 0.74–0.86 s、開頭 0.16–0.35 s（數位零），每句首音 0.5–1.2 s，而 OS 管線只剩 0.17 s，所以句界死寂 0.9–1.5 s。三個決策：合成與播放拆成兩個階段（`ready` 深度 1、clip 是 chunk 串流、插話靠 epoch、`idle` 由 `_StageQueues` 判斷、合成有 `tts_timeout_ms`）；聲音在回合層級決定一次（`voice_policy=zh`／`auto_turn`，取代 ADR-0009 與 REQ-VOICE-007）；頭尾靜音依 provider 宣告的上限修剪（只剪低於 −60 dBFS 的樣本、保留 40 ms guard）。合併相鄰句子的方案撤案（階段重疊之後買不到東西，卻讓切點變粗、400 字截斷賠整批）。需求 109→116（REQ-VOICE-020～026）、案例 365→376（T-AUD-91～101）；`conversation-state-machine.md` 的執行緒表、播放圖與常數同步，標為未實作。 |
| 2026-11-27 | ADR-0019／0020／0021 實作：`reader`／`synth`／`play` 三條執行緒，clip 是「標頭 + chunk 串流」（`_StageQueues` 統一擁有 `speech`／`ready`／`idle`／`epoch`，插話靠 epoch）；聲音在回合層級決定（`voice_policy`、引擎收 `language`）；`audio/trim.py` 依 `padding_ms` 修剪頭尾靜音，實測一句 2.06 s → 1.15 s；切句移到 `audio/split.py`（`1.0`／`e.g.` 不再被切，`turn.end` 也會 flush）；`sanitize_with_truncation` 讓 400 字截斷變成看得見的 `truncated`。主機測試 464 通過（新增 T-AUD-91～101、11 個迴歸案例）。 |
| 2026-11-27 | 狀態同步：P1.2（websearch）與 P1.3 標為已實作，ADR-0015／0017 改標已實作，「下一步」改為語音確認與 context 裁切；兩列 ADR-0019／0020／0021 的修訂記錄原本落在設計債之後，接回表格；設計債第 2 條改寫為 OPEN-2 的殘餘。 |
| 2026-11-28 | ADR-0022：上下文壓縮（P1.4）。使用者要求「滿了就壓縮、不要丟掉舊對話；80% 觸發；背景做；保留最近幾輪」。量到三個事實：串流不回 usage（要 `stream_options.include_usage`）、中文 1.84 字元/token 與英文 4.49（單一除數低估中文 2.4 倍）、payload 沒有 `num_ctx`（伺服器視窗不是我們的）。決策：純函式估算、80% 觸發／65% 目標／最短前綴、保留 8 組原句、背景 task 且 `turn.start` 先占、摘要用 tool call 回傳並做保真檢查、`summary` 記錄追加且原文不動、只在回合邊界換入、記憶只新增。三輪 challenger 打掉的點（第三輪針對寫好的規格）：`TurnView` 沒有 `seq` 使範圍無從計算、壓縮輸入可能 2 MiB、校正倍率把上限放大、摘要可能落進保留區、記憶寫入走不到工具、`RECENT_TURNS=40` 是第二個隱形裁切點；另外兩輪打掉的點：把壓縮做成 `jobs`（會變成使用者聽到的報告回合）、沿用 1 s 首字預算（19k prefill 必失敗）、用 `prompt_tokens` 當超預算證據（它是截斷後的計數）、安全網刪訊息造成孤兒 `tool`、`update` 記憶覆蓋 provenance。需求 116→130（REQ-CTX-001～014）、案例 376→410（T-CTX-01～30、T-MEM-27～30）；新增 `ERR-LLM-005`、`ERR-MEM-009`、`ERR-CTX-001～004`；`conversation-state-machine.md` 加 §5.5 與常數，`deploy.md` 加模型視窗前提。實作與三輪測試：主機 564 通過（新增 40 個案例，含 200 回合多輪腳本）；`compression.py` 100% 行／分支覆蓋；第三輪規格審查修掉 `retained_facts` 把切斷標記當事實、最後一輪的 `playback` 不進 span、上限造成永久不壓、`fixed_tokens` 重複計算摘要、`fit` 看不到工具 schema、先占餓死壓縮。T-CTX-20 待實機。 |

| 2026-12-02 | ADR-0023：macOS 對等支援。決策：播放與收音抽成裝置埠（`write`／`pause`／`abort`／`close(drain)`／`lag_ms`／`error`），macOS 用 miniaudio 1.73（pull generator、period 20 ms × 2、佇列 3 個 period；收音 32 ms = 512 samples），Linux 的 `aplay`／`arecord` 搬到埠後面、行為不動但本次不重驗。四項實測決定方向：macOS 沒有 `F_SETPIPE_SZ`（管線固定 64 KiB）、ffmpeg `audiotoolbox` 播放前先吞 116 KB（24 kHz 約 2.2 s）→ 暫停與 AEC 對齊都不成立、`pywebrtc-audio` 0.2.0 與 `sherpa-onnx` 2.0.1 的 arm64 wheel 可用（`EchoCanceller` 已在本機處理過音框）、bash 3.2 的空陣列展開讓 `./start.sh` 完全無法執行而 `daemon/main.py` 的 `/proc` 判斷在 macOS fail-open（會 SIGTERM 陌生 pid）。附帶決定：`ERR-AUD-003` 只表示裝置遺失、欠載另立 `ERR-AUD-009`；參考訊號維持寫入時推入（不搬到 callback，否則 INVARIANT 15 的順序斷掉）；校正走同一條埠；`estimate_delay` 的 0.3 s 下界要按新的 `lag_ms` 重定；GPT-SoVITS 不在 macOS 安裝（上游的 `--device MPS` 其實是 CPU，M4 的 RTF 0.526）。需求 130→132（REQ-SYS-014、REQ-VOICE-027）、案例 410→420（T-AUD-102～108、CAL-12、T-SYS-17～18）。 |
| 2026-12-19 | ADR-0024：本機 Qwen3-TTS 作為第三個合成引擎（`tts_engine = "qwen3_tts"`）。使用者要「本機、能同時說中英」。實測 20 句（RTX 2070，Vulkan，Q8_0）：1.7B 首塊 40–43 ms、前導靜音 81–96 ms、RTF 0.24、約 2.4 GB；0.6B 前導靜音 383–839 ms 故不採用。否決官方 Python 路徑（Turing 無 bf16、fp16 device-side assert、fp32 RTF>1、且不串流）。句內中英混說**未**改善：以 Qwen3-ASR 回聽，混說句可懂度與 Edge 中文聲音同級、部分更差，所以 `voice_policy` 仍決定整回合音色。附帶修正 `audio/supervisor.py` 的 `_drain_output`：原本用阻塞 `readline()`，任何載入期間安靜的引擎（`speech serve`、`api_v2.py`）都會讓 `start()` 卡死；改成 `select` + `os.read` 只取已就緒的位元組。新增 8 個設定鍵、案例 420→425（T-AUD-123～127）。 |

## 已知的設計債

1. 說話者辨識缺位（OPEN-1）：持續監聽在有人看電視的房間裡無法保證誤觸率。
2. 中文 TTS 的殘餘（OPEN-2）：中文已是預設聲音（ADR-0020），剩下的待決是「中文聲音念英文片段的腔調是否可接受」（只能由人耳判定），以及 agent 在執行中自己切換聲音（需新增核心→前端的控制訊息，另立 ADR）。
3. 永久記憶無人工審核（OPEN-3）：衝突有規則，錯誤沒有機制。
4. 子代理來源可被捏造（OPEN-5）：`sources` 由模型宣告，`fetched` 由程式記錄；兩者已分開存放，但沒有自動比對。
5. 檢索排序：問句回聲已降權，但同義改寫仍可能排在答案前（OPEN-6）。
6. 報告記錄永久成長：每次 spawn 一筆，單筆 <16 KB；尚無保留期限（與 session 同步刪除的介面也還沒做）。
7. context 裁切已由 ADR-0022 結案（壓縮為主、丟棄只當安全網），尚未實作：實作前 `context_budget_tokens` 仍沒有消費者，一回合 8 次 `show` 可達約 200 KB。ADR-0011 的報告回合依賴它。
8. `_frontends()` 是全域連線數，不是「這個 session 有沒有人聽」：前端重啟會換 session，舊 session 尚未回報的批次因此不會進 outbox。ADR-0015 的等待上限把這個窗口放大，但成因在既有判斷。
9. 載荷預算不一致：`memory` 的 `PAYLOAD_BUDGET_BYTES` 由 `result_max_bytes` 推導，`websearch` 仍是寫死的 24576（MOD-0014）。把 `result_max_bytes` 調到 24576 以下時，`websearch` 會退回 gateway 的裁切。
