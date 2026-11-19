# 追溯矩陣

狀態：draft · 更新：2026-11-19（加入 MOD-0014）· `結果` 由 `tester` 在實作後填入

## 1. 每個需求是否都有測試

| REQ | 測試 | 結果 |
| --- | --- | --- |
| REQ-CONV-001 | T-CONV-01、T-CONV-09（部分 `unverified`） | 未執行 |
| REQ-CONV-002 | T-CONV-02 | 未執行 |
| REQ-CONV-003 | T-CONV-03、T-AGT-15 | 未執行 |
| REQ-CONV-004 | T-CONV-04 | 未執行 |
| REQ-CONV-005 | T-MEM-01 | 未執行 |
| REQ-CONV-006 | T-MEM-02 | 未執行 |
| REQ-CONV-007 | T-CONV-08 | 未執行 |
| REQ-CONV-008 | T-CONV-05、T-AGT-03 | 未執行 |
| REQ-CONV-009 | T-AGT-14 | 未執行 |
| REQ-TOOL-001 | T-GW-01 | 未執行 |
| REQ-TOOL-002 | T-GW-02 | 未執行 |
| REQ-TOOL-003 | T-CONV-06 | 未執行 |
| REQ-TOOL-004 | T-VOICE-07 | 未執行 |
| REQ-TOOL-005 | T-GW-08 | 未執行 |
| REQ-TOOL-006 | T-GW-09 | 未執行 |
| REQ-TOOL-007 | T-GW-03 | 未執行 |
| REQ-TOOL-008 | T-TOOL-01（模型行為部分 `unverified`） | 未執行 |
| REQ-TOOL-009 | T-GW-04 | 未執行 |
| REQ-TOOL-010 | T-SH-01、T-SH-02 | 未執行 |
| REQ-TOOL-011 | T-GW-05 | 未執行 |
| REQ-TOOL-012 | T-MCP-03 | 未執行 |
| REQ-TOOL-013 | T-GW-10、T-GW-14 | 未執行 |
| REQ-TOOL-014 | T-WS-13 | 未執行 |
| REQ-TOOL-015 | T-AGT-03、T-AGT-13 | 未執行 |
| REQ-WEB-001 | T-WS-01 | 未執行 |
| REQ-WEB-002 | T-WS-09、T-WS-11、T-WS-16 | 未執行 |
| REQ-WEB-003 | T-WS-05、T-WS-06、T-WS-07 | 未執行 |
| REQ-WEB-004 | T-WS-01、T-WS-08、T-WS-17 | 未執行 |
| REQ-WEB-005 | T-WS-04 | 未執行 |
| REQ-WEB-006 | T-WS-02、T-WS-03、T-WS-10、T-WS-12 | 未執行 |
| REQ-WEB-007 | T-WS-14、T-WS-15 | 未執行 |
| REQ-JOB-001 | T-JOB-01 | 未執行 |
| REQ-JOB-002 | T-JOB-08 | 未執行 |
| REQ-JOB-003 | T-JOB-03、T-AGT-12 | 未執行 |
| REQ-JOB-004 | T-JOB-04 | 未執行 |
| REQ-JOB-005 | T-JOB-06 | 未執行 |
| REQ-JOB-006 | T-JOB-10 | 未執行 |
| REQ-JOB-007 | T-JOB-07 | 未執行 |
| REQ-JOB-008 | T-JOB-03 | 未執行 |
| REQ-NARR-001 | T-NAR-01 | 未執行 |
| REQ-NARR-002 | T-NAR-02、T-NAR-13 | 未執行 |
| REQ-NARR-003 | T-NAR-10 | 未執行 |
| REQ-NARR-004 | T-NAR-03 | 未執行 |
| REQ-NARR-005 | T-NAR-11 | 未執行 |
| REQ-NARR-006 | T-NAR-09 | 未執行 |
| REQ-NARR-007 | T-NAR-08 | 未執行 |
| REQ-MEM-001 | T-MEM-01、T-MEM-11 | 未執行 |
| REQ-MEM-002 | T-MEM-09 | 未執行 |
| REQ-MEM-003 | T-MEM-07 | 未執行 |
| REQ-MEM-004 | T-MEM-11 | 未執行 |
| REQ-MEM-005 | T-MEM-08 | 未執行 |
| REQ-MEM-006 | T-MEM-06 | 未執行 |
| REQ-MEM-007 | T-MEM-03 | 未執行 |
| REQ-MEM-008 | T-MEM-04、T-MEM-14 | 未執行 |
| REQ-MEM-009 | T-MEM-05（語料須先於實作寫定） | 未執行 |
| REQ-MEM-010 | T-MEM-12 | 未執行 |
| REQ-SUB-001 | T-SUB-01 | 未執行 |
| REQ-SUB-002 | T-SUB-02 | 未執行 |
| REQ-SUB-003 | T-SUB-03、T-SUB-09、T-SUB-10 | 未執行 |
| REQ-SUB-004 | T-SUB-04 | 未執行 |
| REQ-SUB-005 | T-SUB-05 | 未執行 |
| REQ-SUB-006 | T-SUB-06 | 未執行 |
| REQ-SUB-007 | T-SUB-07、T-WS-13 | 未執行 |
| REQ-SUB-008 | T-SUB-08 | 未執行 |
| REQ-VOICE-001 | T-VOICE-01 | 未執行 |
| REQ-VOICE-002 | T-AUD-02 | 未執行 |
| REQ-VOICE-003 | T-AUD-03 | 未執行 |
| REQ-VOICE-004 | T-VOICE-02 | 未執行 |
| REQ-VOICE-005 | T-AUD-04 | 未執行 |
| REQ-VOICE-006 | T-VOICE-03 | 未執行 |
| REQ-VOICE-007 | T-VOICE-06 | 未執行 |
| REQ-VOICE-008 | T-AUD-05 | 未執行 |
| REQ-VOICE-009 | T-VOICE-04 | 未執行 |
| REQ-VOICE-010 | T-VOICE-05 | 未執行 |
| REQ-SYS-001 | T-SYS-01 | 未執行 |
| REQ-SYS-002 | T-SYS-02 | 未執行 |
| REQ-SYS-003 | T-SYS-03 | 未執行 |
| REQ-SYS-004 | T-SYS-04 | 未執行 |
| REQ-SYS-005 | T-SYS-05 | 未執行 |
| REQ-SYS-006 | T-AGT-07 | 未執行 |
| REQ-SYS-007 | T-SYS-06 | 未執行 |
| REQ-SYS-008 | T-CFG-01 | 未執行 |
| REQ-SYS-009 | T-SYS-07 | 未執行 |
| REQ-SYS-010 | T-SYS-08 | 未執行 |
| REQ-SYS-011 | T-SYS-09、T-SYS-11、T-SYS-12 | 未執行 |
| REQ-SYS-012 | T-SYS-10 | 未執行 |

未對應需求：**0**（86 條全部至少一個測試）。

## 2. 每個測試是否追溯到需求或契約

模組級測試不對應單一需求，而是對應模組契約的不變量或錯誤碼；契約本身由需求導出，因此不算範圍蔓延。

| 測試群 | 依據 |
| --- | --- |
| T-CFG-02～09 | MOD-0010 不變量、規則優先序、ERR-CFG-* |
| T-BUS-01～05 | MOD-0002 不變量 1～4、ERR-BUS-001 |
| T-LLM-01～07 | MOD-0008 不變量 1、3、4；ERR-LLM-* |
| T-MCP-01～07 | MOD-0007 不變量 1、3；ERR-MCP-* |
| T-GW-06、07、11、12、13 | MOD-0006 不變量 6、9；ERR-GW-* |
| T-NAR-04～06、12～14 | MOD-0004 不變量 3、4、6；ERR-NAR-* |
| T-JOB-02、05、09、11、12 | MOD-0005 不變量 2、7；ERR-JOB-* |
| T-AGT-01、02、04、06、09、10、11、13 | MOD-0003 不變量 1、3、5、11；ERR-AGT-* |
| T-DMN-01～06 | MOD-0001 不變量與錯誤碼 |
| T-SH-03～06 | MOD-0012 錯誤表與截斷 |
| T-WS-01～12、16、17 | MOD-0014 不變量與錯誤表；ERR-WS-* |
| T-WS-13～15 | MOD-0014「與回合的關係」；MOD-0003 不變量 11 |
| T-MEM-13、14 | ERR-MEM-003、004 |
| T-AUD-01、06、07 | MOD-0011 錯誤碼與降級 |
| T-AUD-08 | MOD-0011「使用者的狀態提示」 |
| T-AUD-09 | MOD-0011「開麥時間怎麼算」 |
| T-AUD-10 | MOD-0011「開麥時間怎麼算」的實測前提 |
| T-SYS-09、10 | ADR-0010、`contracts/cli.md` §5 |

## 3. 未驗證清單（設計階段即接受）

| 項目 | 理由 | 補救 |
| --- | --- | --- |
| REQ-CONV-001 的真實延遲 | CI 無模型端點 | 實作後以 `model` 標記手動量測 |
| REQ-TOOL-008 的模型行為 | MockProvider 的文字不含工具名，測試恆真 | 以真實模型跑 50 回合抽樣 |
| REQ-VOICE-001 的真實延遲 | 需實機音訊 | P2 進入時量測 30 次 |
| 工具描述 rug pull 的真實行為 | 需惡意 server | 以 `RecordedMCP` 模擬 schema 變更 |
| T-SYS-08（逾時檢視） | 屬人工檢視 | 由 `code-reviewer` 複核 |

## 4. 覆蓋統計

案例數為 `cases.md` 中實際定義的測試 ID 數量（可機器核對）；一個案例可服務多條需求，因此兩欄不對稱。

| 區域 | 需求數 | 案例數 | 前綴 |
| --- | --- | --- | --- |
| CONV | 9 | 9 | T-CONV |
| TOOL | 15 | 1＋14＋7＋6 | T-TOOL、T-GW、T-MCP、T-SH |
| JOB | 8 | 12 | T-JOB |
| NARR | 7 | 14 | T-NAR |
| MEM | 10 | 14 | T-MEM |
| SUB | 8 | 10 | T-SUB |
| VOICE | 10 | 7＋10 | T-VOICE、T-AUD |
| SYS | 12 | 13＋9＋5＋7＋6 | T-SYS、T-CFG、T-BUS、T-LLM、T-DMN |
| WEB | 7 | 17 | T-WS |
| 回合機制（不對應單一需求） | — | 15 | T-AGT |
| 真實對話（不對應單一需求） | — | 3＋12 | T-MODEL、L |
| **合計** | **86** | **191** | |

## 5. 錯誤碼覆蓋

所有 `ERR-*` 至少一個測試，對照表見 `cases.md`〈錯誤碼對照〉。無「已定義但無測試」的錯誤碼。

## 6. 真實對話（LIVE，層 M）

這一層不屬於單一需求，對應關係是「工具 × 自然語言」。需要真模型（`-m model`），沒有 CI，靠人工在改動工具、提示詞、子代理流程後執行。

| 工具／行為 | 案例 |
| --- | --- |
| `shell.fs_list` | L-01 |
| `shell.fs_read` | L-02 |
| `shell.fs_find` | L-03 |
| `shell.grep` | L-04 |
| `web.search` | L-05 |
| `web.fetch` | L-06 |
| `memory.write_memory` | L-07 |
| `memory.write_note` | L-08 |
| `subagent.spawn` | L-09 |
| 掛起後繼續對話、完成才回報 | L-10、L-11、L-12（REQ-CONV-009、REQ-SUB-007） |
