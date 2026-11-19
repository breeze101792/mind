# mind — 設計文件

狀態：draft（P1、P1.1 已實作；P2 進行中；P1.2 設計完成、未實作）· 更新：2026-11-19

## 這是什麼

一個常駐在 Linux 工作站的個人助理。用中文對話，程式與註解用英文。它要像助理一樣工作：能立刻回話、能離開去把事做完、該開口時開口、不該開口時閉嘴，並且自己累積記憶。工具全部經 MCP，語音在第二階段接上。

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
2. `requirements/requirements.md` — 86 條可驗證需求。
3. `requirements/flows.md` — 十一條流程與錯誤行為。
4. `architecture/overview.md` — 模組、依賴方向、併發、五個最危險的正確性問題。
5. `architecture/modules/` — 每個模組的 PROVIDES／REQUIRES／不變量／錯誤碼／驗證。
6. `contracts/` — 事件協議、訊息 schema、CLI、傳輸。
7. `testing/` — 策略、191 個測試、追溯矩陣。
8. `operations/` — 建置、佈署、依賴與授權。
9. `architecture/decisions/` — 九個決策與被否決的替代方案。
10. `research/` — 語音與 MCP 的事實查證（含來源）。

## 文件索引

| ID | 檔案 | 內容 | 狀態 |
| --- | --- | --- | --- |
| — | `requirements/scope.md` | 範圍、分期、MVP、假設、風險 | draft |
| REQ | `requirements/requirements.md` | 86 條需求（CONV／TOOL／WEB／JOB／NARR／MEM／SUB／VOICE／SYS） | draft |
| — | `requirements/flows.md` | F-01～F-10 流程與錯誤對照 | draft |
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
| — | `architecture/data-model.md` | 實體、欄位、儲存、生命週期、遷移 | draft |
| ADR-0001 | `architecture/decisions/ADR-0001-cascade-voice.md` | 串接式語音而非即時音訊模型 | accepted |
| ADR-0002 | `architecture/decisions/ADR-0002-daemon-frontend.md` | 常駐 daemon，前端只顯示 | accepted |
| ADR-0003 | `architecture/decisions/ADR-0003-mcp-only-tools.md` | 工具只走 MCP，權限在自家 gateway | accepted |
| ADR-0004 | `architecture/decisions/ADR-0004-single-brain.md` | 單一大腦，無前置意圖分類 | accepted |
| ADR-0005 | `architecture/decisions/ADR-0005-memory-layers.md` | 三層記憶，FTS5 起 | accepted |
| ADR-0006 | `architecture/decisions/ADR-0006-narration-as-mechanism.md` | 播報是機制不是提示詞 | accepted |
| ADR-0007 | `architecture/decisions/ADR-0007-dual-transcript.md` | 雙軌對話紀錄 | accepted |
| ADR-0008 | `architecture/decisions/ADR-0008-restart-policy.md` | 重啟不續跑任務，但回報 | accepted |
| ADR-0009 | `architecture/decisions/ADR-0009-english-first-voice.md` | 語音第一版只做英文 | accepted |
| ADR-0010 | `architecture/decisions/ADR-0010-no-system-install.md` | 不落地到系統 | accepted |
| IF-0001 | `contracts/protocols.md` | 傳輸、MCP 傳輸、LLM 串流、時間單位 | draft |
| IF-0002 | `contracts/schemas.md` | 事件 schema、設定 schema、事件不變量 | draft |
| IF-0003 | `contracts/cli.md` | 命令語法、互動指令、結束碼 | draft |
| — | `testing/TEST_PLAN.md` | 策略、替身、非確定性、實機測試台 | draft |
| T | `testing/cases.md` | 191 個測試案例（含 15 個需真模型的對話案例） | draft |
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
| 語音語言 | 第一版英文 TTS | 中英同句合成無可信證據（ADR-0009） |
| 安裝方式 | 不安裝，`uv run` + 專案內 `.mind/` | 使用者要求不動系統（ADR-0010） |

## 現狀與下一步

- 設計文件完成。
- 垂直切片已實作並可跑：config、bus、llm（mock + Ollama）、memory（session／永久記憶／筆記／稽核／FTS5 索引與檢索）、MCP client、toolshell、gateway、narration、jobs、agent、daemon、CLI。64 個單元／整合測試 + 3 個實模型測試通過。
- P2 進行中：`audio/` 已有 VAD、端點、串流 ASR、Kokoro TTS、麥克風／喇叭前端；**AEC 未接入**，因此插話與持續監聽的誤觸率尚未驗證（見 `architecture/modules/audio-pipeline.md` 的實作狀態）。
- AEC 已接入並實測：loopback 41 dB、房間合成音 18–21 dB、房間語句僅 1.7–2.9 dB（OPEN-8）。`mind-audio calibrate` 會自動量測並決定插話模式；本機判定為 `half-duplex`。尚未實作：Silero VAD、`asr.partial` 上報、ruff／mypy。
- 未解問題：`requirements.md` 的 OPEN-1～OPEN-5（說話者辨識、中文 TTS、記憶漂移、800 ms 斷差、子代理摘要損失）。
- 建置順序見 `architecture/overview.md` §8；下一步是第 6 步（記憶索引與檢索）。
- 實作後 `tester` 接手 `testing/`、`toolchain-engineer` 接手 `operations/`。

## 修訂記錄

| 日期 | 變更 |
| --- | --- |
| 2026-11-18 | 初稿。 |
| 2026-11-18 | challenger 第一輪（4 critical、10 major）：改為「每個工具呼叫都是任務」；加入每 session 回合佇列；`close_turn` 定稿順序；權限以 session 定址；中文改為單字＋二字組斷詞；補錯誤碼測試；合併報告以一則 `job.report` 帶多個 `job_ids`。 |
| 2026-11-18 | challenger 第二輪：修正快速路徑重複報告（`claimed_by_turn`）；掛起回合仍寫入 session；`close_turn` 改為先送出再封閉；`jobs` 呼叫 `narration.close_job`；報告合併歸 `agent`；outbox 呼叫點補上。 |

## 已知的設計債

1. 說話者辨識缺位（OPEN-1）：持續監聽在有人看電視的房間裡無法保證誤觸率。
2. 中文 TTS 缺位（OPEN-2）：P2 第一版對中文使用者不是可用功能。
3. 永久記憶無人工審核（OPEN-3）：衝突有規則，錯誤沒有機制。
4. 子代理摘要的資訊損失不可稽核（OPEN-5）：子逐字稿另存，但沒有比對機制。
5. 檢索排序：問句回聲已降權，但同義改寫仍可能排在答案前（OPEN-6）。
