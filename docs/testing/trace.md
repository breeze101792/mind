# 追溯矩陣

狀態：draft · 更新：2026-12-02（ADR-0023：新增 REQ-SYS-014、REQ-VOICE-027）· `結果` 由 `tester` 在實作後填入

## 1. 每個需求是否都有測試

| REQ | 測試 | 結果 |
| --- | --- | --- |
| REQ-CONV-001 | T-CONV-01、T-CONV-09（部分 `unverified`） | 未執行 |
| REQ-CONV-002 | T-CONV-02 | 未執行 |
| REQ-CONV-003 | T-CONV-03、T-AGT-15、T-CONV-10、T-CONV-11、T-CONV-12 | 部分通過（T-CONV-10～12 · 3）；T-CONV-03、T-AGT-15 未執行 |
| REQ-CONV-004 | T-CONV-04、T-AGT-29、T-AGT-30、T-AGT-31 | 部分通過（T-AGT-29、30、31 · 3）；T-CONV-04 未執行 |
| REQ-CONV-005 | T-MEM-01 | 未執行 |
| REQ-CONV-006 | T-MEM-02 | 未執行 |
| REQ-CONV-007 | T-CONV-08 | 未執行 |
| REQ-CONV-008 | T-CONV-05、T-AGT-03 | 部分通過（T-AGT-03 · 2）；T-CONV-05 未執行 |
| REQ-CONV-009 | T-AGT-14 | 未執行 |
| REQ-CONV-010 | T-AGT-33、T-AGT-41 | 通過（2） |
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
| REQ-TOOL-014 | T-NAR-19、T-NAR-20 | 未執行 |
| REQ-TOOL-015 | T-WS-13、T-AGT-03、T-AGT-13、T-NAR-16 | 部分通過（T-AGT-03 · 2）；T-WS-13、T-AGT-13、T-NAR-16 未執行 |
| REQ-WEB-001 | T-WS-01 | 未執行 |
| REQ-WEB-002 | T-WS-09、T-WS-11、T-WS-16 | 未執行 |
| REQ-WEB-003 | T-WS-05、T-WS-06、T-WS-07 | 未執行 |
| REQ-WEB-004 | T-WS-01、T-WS-08、T-WS-17 | 未執行 |
| REQ-WEB-005 | T-WS-04 | 未執行 |
| REQ-WEB-006 | T-WS-02、T-WS-03、T-WS-10、T-WS-12 | 未執行 |
| REQ-WEB-007 | T-WS-14、T-WS-15 | 未執行 |
| REQ-JOB-001 | T-JOB-01 | 未執行 |
| REQ-JOB-002 | T-JOB-08 | 未執行 |
| REQ-JOB-003 | T-JOB-03、T-AGT-12、T-AGT-33、T-AGT-35、T-NAR-07 | 部分通過（T-AGT-33、T-AGT-35 · 2）；其餘未執行 |
| REQ-JOB-004 | T-JOB-04 | 未執行 |
| REQ-JOB-005 | T-JOB-06 | 未執行 |
| REQ-JOB-006 | T-JOB-10 | 未執行 |
| REQ-JOB-007 | T-JOB-07 | 未執行 |
| REQ-JOB-008 | T-JOB-03 | 未執行 |
| REQ-JOB-009 | T-JOB-13、T-JOB-14 | 未執行 |
| REQ-NARR-001 | T-NAR-01 | 未執行 |
| REQ-NARR-002 | T-NAR-02、T-NAR-13、T-NAR-16、T-NAR-17、T-NAR-18、T-NAR-19、T-NAR-20 | 未執行 |
| REQ-NARR-003 | T-NAR-10 | 未執行 |
| REQ-NARR-004 | T-NAR-03 | 未執行 |
| REQ-NARR-005 | T-NAR-11、T-NAR-16 | 未執行 |
| REQ-NARR-006 | T-NAR-09、T-AUD-55、T-AUD-56、T-AUD-58、T-AUD-59 | 部分通過（T-AUD-55、56、58、59 · 4）；T-NAR-09 未執行 |
| REQ-NARR-007 | T-NAR-08 | 未執行 |
| REQ-NARR-008 | T-AGT-32～T-AGT-48 | 通過（17） |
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
| REQ-MEM-011 | T-MEM-15 | 未執行 |
| REQ-MEM-012 | T-MEM-16、T-MEM-17、T-MEM-21 | 未執行 |
| REQ-MEM-013 | T-MEM-19、T-MEM-20 | 未執行 |
| REQ-MEM-014 | T-MEM-18、T-MEM-22 | 未執行 |
| REQ-MEM-015 | T-MEM-23、T-MEM-25 | 未執行 |
| REQ-SUB-001 | T-SUB-01 | 未執行 |
| REQ-SUB-002 | T-SUB-02 | 未執行 |
| REQ-SUB-003 | T-SUB-03、T-SUB-09、T-SUB-10 | 未執行 |
| REQ-SUB-004 | T-SUB-04 | 未執行 |
| REQ-SUB-005 | T-SUB-05 | 未執行 |
| REQ-SUB-006 | T-SUB-06 | 未執行 |
| REQ-SUB-007 | T-SUB-07、T-WS-13 | 未執行 |
| REQ-SUB-008 | T-SUB-08 | 未執行 |
| REQ-SUB-009 | T-SUB-11、T-SUB-12 | 未執行 |
| REQ-SUB-010 | T-SUB-13 | 未執行 |
| REQ-SUB-011 | T-AGT-16、T-AGT-17、T-AGT-21 | 未執行 |
| REQ-SUB-012 | T-SUB-15 | 未執行 |
| REQ-SUB-013 | T-AGT-20、T-AGT-41、T-AGT-44、L-09 | 部分通過（T-AGT-20、T-AGT-41、T-AGT-44 · 3）；L-09 為實機案例，未執行 |
| REQ-VOICE-001 | T-VOICE-01 | 未執行 |
| REQ-VOICE-002 | T-AUD-02、T-AUD-11、T-AUD-12、T-AUD-13、T-AUD-29 | 部分通過（T-AUD-11～13、T-AUD-29 · 4）；T-AUD-02 為實機案例，未執行 |
| REQ-VOICE-003 | T-AUD-03 | 未執行 |
| REQ-VOICE-004 | T-VOICE-02 | 未執行 |
| REQ-VOICE-005 | T-AUD-04 | 未執行 |
| REQ-VOICE-006 | T-VOICE-03 | 未執行 |
| REQ-VOICE-007 | T-VOICE-06、T-AUD-91、T-AUD-92 | 通過（T-AUD-91／92 · 2）；T-VOICE-06 需實機 |
| REQ-VOICE-008 | T-AUD-05、T-AUD-14 | 部分通過（T-AUD-14 · 1）；T-AUD-05 為實機案例，未執行 |
| REQ-VOICE-009 | T-VOICE-04 | 未執行 |
| REQ-VOICE-010 | T-VOICE-05、T-NAR-15 | 未執行 |
| REQ-VOICE-011 | T-AUD-14、T-AUD-05 | 部分通過（T-AUD-14 · 1）；T-AUD-05 為實機案例，未執行 |
| REQ-VOICE-014 | T-AUD-30、T-AUD-31、T-AUD-32、T-AUD-33、T-AUD-109、T-AUD-110 | 主機案例通過（6）；`door` 的實機 10 分鐘觀察未執行，見 §5 |
| REQ-VOICE-015 | T-AUD-57、T-DMN-07～T-DMN-10 | 通過（5） |
| REQ-VOICE-016 | T-AUD-60、T-AUD-61、T-AUD-118 | 通過（3） |
| REQ-VOICE-017 | T-AUD-63、T-AUD-64、T-AUD-65、T-AUD-66、T-AUD-71 | 通過（5） |
| REQ-VOICE-018 | T-AUD-62 | 通過（1） |
| REQ-VOICE-019 | T-AUD-72、T-AUD-73、T-AUD-100 | 通過（3） |
| REQ-VOICE-012 | T-AUD-16、T-AUD-22、T-AUD-27 | 通過（3） |
| REQ-VOICE-013 | T-AUD-17、T-AUD-18、T-AUD-19、T-AUD-20、T-AUD-24、T-AUD-28 | 部分通過（T-AUD-17、18、20、24、28 · 5）；T-AUD-19 為實機案例，未執行 |
| REQ-VOICE-020 | T-AUD-91、T-AUD-92、T-AUD-124 | 通過（3）；T-AUD-124 為 `qwen3_tts` 的聲音選擇 |
| REQ-VOICE-021 | T-AUD-93、T-AUD-94、T-AUD-127 | 通過（3）；T-AUD-127 為 `qwen3_tts` 宣告的 `padding_ms` |
| REQ-VOICE-022 | T-AUD-95、T-AUD-96、T-AUD-02 | T-AUD-95／96 通過；T-AUD-02 為實機案例 |
| REQ-VOICE-023 | T-AUD-97、T-AUD-126 | 通過（2 個案例函式）；T-AUD-126 為 `qwen3_tts` 拒絕請求時拋錯 |
| REQ-VOICE-024 | T-AUD-98 | 通過 |
| REQ-VOICE-025 | T-AUD-99 | 主機通過；實機未執行 |
| REQ-VOICE-026 | T-AUD-101 | 通過 |
| REQ-VOICE-027 | T-AUD-102、T-AUD-103、T-AUD-104、T-AUD-105、T-AUD-106、T-AUD-111、T-AUD-112、T-AUD-113、T-AUD-114、T-AUD-115 | 通過（主機） |
| REQ-SYS-001 | T-SYS-01 | 未執行 |
| REQ-SYS-002 | T-SYS-02 | 未執行 |
| REQ-SYS-003 | T-SYS-03 | 未執行 |
| REQ-SYS-004 | T-SYS-04 | 未執行 |
| REQ-SYS-005 | T-SYS-05 | 未執行 |
| REQ-SYS-006 | T-AGT-07 | 未執行 |
| REQ-SYS-007 | T-SYS-06 | 未執行 |
| REQ-SYS-008 | T-CFG-01 | 未執行 |
| REQ-SYS-009 | T-SYS-07、T-CONV-07 | 未執行 |
| REQ-SYS-010 | T-SYS-08 | 未執行 |
| REQ-SYS-011 | T-SYS-09、T-SYS-11、T-SYS-12、T-SYS-13 | 未執行 |
| REQ-SYS-012 | T-SYS-10 | 未執行 |
| REQ-SYS-013 | T-DMN-11、T-DMN-12、T-DMN-13、T-DMN-14、T-SYS-18 | 部分通過（4）；T-SYS-18 未執行 |
| REQ-SYS-014 | T-SYS-17、T-AUD-102、T-AUD-107、T-AUD-108 | 未執行 |
| REQ-CTX-001 | T-CTX-01、T-CTX-02 | 通過（2） |
| REQ-CTX-002 | T-CTX-03（含預算組裝） | 通過（2） |
| REQ-CTX-003 | T-CTX-04、T-CTX-27 | 通過（3） |
| REQ-CTX-004 | T-CTX-06、T-CTX-30 | 通過（3） |
| REQ-CTX-005 | T-CTX-12、T-CTX-13、T-CTX-20、T-CTX-29 | 部分通過（3）；T-CTX-20 實機未執行 |
| REQ-CTX-006 | T-CTX-09、T-MEM-27 | 通過（2） |
| REQ-CTX-007 | T-CTX-07、T-CTX-08 | 通過（2） |
| REQ-CTX-008 | T-CTX-10、T-CTX-22、T-CTX-25 | 通過（3） |
| REQ-CTX-009 | T-CTX-11、T-CTX-26 | 通過（2） |
| REQ-CTX-010 | T-CTX-14、T-CTX-15 | 通過（2） |
| REQ-CTX-011 | T-CTX-16、T-CTX-17、T-CTX-28（含端到端安全網） | 通過（4） |
| REQ-CTX-012 | T-CTX-18 | 通過（3） |
| REQ-CTX-013 | T-CTX-23 | 通過（2） |
| REQ-CTX-014 | T-CTX-24 | 通過（1） |

未對應需求：**0**（130 條全部至少一個測試）。CTX 全部主機通過，只有 T-CTX-20（壓縮在飛時的首字延遲）待實機。仍未執行的是需要實機或真模型的案例：REQ-VOICE-014／016 的 10 分鐘觀察、REQ-NARR-006 的 T-NAR-09、各 L-* 對話案例；另外 T-AUD-67 是防禦性分支，實務上不可達（`unverified`）。

## 2. 每個測試是否追溯到需求或契約

模組級測試不對應單一需求，而是對應模組契約的不變量或錯誤碼；契約本身由需求導出，因此不算範圍蔓延。

| 測試群 | 依據 |
| --- | --- |
| T-CFG-02～11 | MOD-0010 不變量、規則優先序、ERR-CFG-* |
| T-BUS-01～05 | MOD-0002 不變量 1～4、ERR-BUS-001 |
| T-LLM-01～07 | MOD-0008 不變量 1、3、4；ERR-LLM-* |
| T-MCP-01～07 | MOD-0007 不變量 1、3；ERR-MCP-* |
| T-GW-06、T-GW-07、T-GW-11～13 | MOD-0006 不變量 6、9；ERR-GW-* |
| T-NAR-04～06、T-NAR-12～14 | MOD-0004 不變量 3、4、6；ERR-NAR-* |
| T-JOB-02、T-JOB-05、T-JOB-09、T-JOB-11、T-JOB-12 | MOD-0005 不變量 2、7；ERR-JOB-* |
| T-AGT-01、T-AGT-02、T-AGT-04、T-AGT-06、T-AGT-08～13 | MOD-0003 不變量 1、3、5、11；ERR-AGT-* |
| T-DMN-01～06 | MOD-0001 不變量與錯誤碼 |
| T-SH-03～06 | MOD-0012 錯誤表與截斷 |
| T-WS-01～12、T-WS-16、T-WS-17 | MOD-0014 不變量與錯誤表；ERR-WS-* |
| T-AUD-11～26 | MOD-0011 不變量 1、3～8；ADR-0012；ERR-AUD-005～007 |
| T-CONV-10～12、T-AGT-28～30 | MOD-0003 不變量 17～19；ADR-0012；`schemas.md` §1 `speech.report`、§4 不變量 9～10 |
| T-WS-13～15 | MOD-0014「與回合的關係」；MOD-0003 不變量 11 |
| T-MEM-13、T-MEM-14 | ERR-MEM-003、004 |
| T-MEM-15～21 | MOD-0009 `search`／`search_for_turn`／`show`／`write_report` 契約；REQ-MEM-011～014；ERR-MEM-007、008 |
| T-MEM-22 | MOD-0009 不變量 8（自動檢索只經 `search_for_turn`） |
| T-MEM-23～25 | MOD-0009 `write_note` slug 規則、`report_id` 驗證、損壞報告檔的跳過（ERR-MEM-007、008） |
| T-MEM-26 | MOD-0009 `show` 對 `report` 類回 `fetched`；縮減順序 |
| T-MEM-10 | MOD-0009 引用可追溯：session 記錄 → 被引用的 `doc_id` |
| T-SUB-11～17 | MOD-0013 footer 解析、報告記錄、`fetched`、呼叫脈絡；ERR-SUB-004、005 |
| T-SUB-18～21 | MOD-0013 不變量 10、11（`ERR-SUB-001` 仍寫記錄、寫入失敗清空 `report_id`）；footer 全角冒號 |
| T-AGT-16～21 | MOD-0003「報告回合的 payload」、措辭規則、來源子句；REQ-JOB-009、REQ-SUB-013 |
| T-AGT-22～27 | MOD-0003 renderer 的單行化、`已讀取` 只給次數、快速路徑、非 spawn 的界線、失敗回合不加子句 |
| T-AGT-32～45 | MOD-0003「報告合併」的閘門、收養、五條回滾、outbox 與非回滾情形；ADR-0015；`schemas.md` §1 `input.state`、§4 不變量 5 |
| T-AGT-49～52 | MOD-0003「報告合併」的回滾後收養、批次邊界、`input.state` 冪等與超大上限；ADR-0015 |
| T-AUD-55～71 | MOD-0011「說話中不開播」、「插話判定」、已切回合的輸出抑制；不變量 10～13；ADR-0015～0017 |
| T-AUD-72、T-AUD-73 | `audio/sanitize.py` 的數字轉寫與播放執行緒的容錯；REQ-VOICE-006、019 |
| T-AUD-74～80 | MOD-0011「插話判定」、`BargeInArbiter` 的邊界、`_commit_barge_in` 與已切回合的輸出抑制；ADR-0015～0017；ERR-AUD-007 |
| T-AUD-81～84 | ADR-0017 的 `job.report`、`turn.end` 清理、終端行與空前綴信任；MOD-0011 不變量 10～13 |
| T-AUD-85～87 | `_speak_loop` 的 sanitizer 容錯與 `truncated` 回報；`PlaybackGate` 的 hold／resume 時間軸；ERR-AUD-005 |
| T-AUD-88～90 | `audio/sanitize.py` 的數字邊界與「不拋錯」契約（最後一項為已知缺陷）；REQ-VOICE-006、019 |
| T-MODEL-01～03 | 真實模型的串流、工具呼叫與端到端案例（`-m model`）；`tests/test_conversation.py` |
| T-DMN-07～10 | `protocols.md` §1 控制訊息與連線生命週期；ADR-0015 |
| T-DMN-15、T-DMN-16 | `protocols.md` §1 `input.state` 與 `speech.report` 的驗證；MOD-0001 錯誤碼 |
| T-DMN-11～14 | `contracts/cli.md` §1、§5；MOD-0001 `stop`／`running_pid`／`pid_file` |
| T-JOB-13、T-JOB-14 | MOD-0005 `JobResult` 契約 |
| T-AUD-01、T-AUD-06、T-AUD-07 | MOD-0011 錯誤碼與降級 |
| T-AUD-08 | MOD-0011「使用者的狀態提示」 |
| T-AUD-09 | MOD-0011「開麥時間怎麼算」 |
| T-AUD-38～45 | MOD-0011「顯示層」 |
| T-AUD-119～122 | MOD-0011「離線引擎：Qwen3-ASR」、`audio/asr_qwen3.py` |
| T-AUD-10 | MOD-0011「開麥時間怎麼算」的實測前提 |
| T-SYS-09、T-SYS-10 | ADR-0010、`contracts/cli.md` §5 |

## 3. 未驗證清單（設計階段即接受）

| 項目 | 理由 | 補救 |
| --- | --- | --- |
| REQ-CONV-001 的真實延遲 | CI 無模型端點 | 實作後以 `model` 標記手動量測 |
| REQ-TOOL-008 的模型行為 | MockProvider 的文字不含工具名，測試恆真 | 以真實模型跑 50 回合抽樣 |
| REQ-VOICE-001 的真實延遲 | 需實機音訊 | P2 進入時量測 30 次 |
| REQ-VOICE-002 的實際靜音延遲 | 主機只能測「寫入在切片內返回」，量不到喇叭 | `hil-tester` 以錄音量測 20 次 |
| REQ-VOICE-011 的自觸發率 | 需要房間、喇叭與 AEC | 實機播放 10 分鐘，統計插話觸發 |
| REQ-VOICE-014 的門檻是否合適 | 需要房間與實際音量 | 同一個 `barge_in_door` 下播放 10 分鐘（自觸發 0 次），再由人用平常音量試插話 10 次（成功次數與需不需要提高音量） |
| REQ-VOICE-025 的句界死寂 | 主機只能用假引擎量樣本位移，量不到喇叭的實際接縫 | `hil-tester` 用 monitor source 錄一段三句回答，量前末字到後首字的間隔（≤300 ms）；同時記錄 underrun 次數 |
| REQ-VOICE-020 的腔調 | 中文聲音念英文片段好不好聽，只有人耳能判 | `mind-audio compare --out /tmp/tts-ab` 產生對照檔，由使用者選 |
| 工具描述 rug pull 的真實行為 | 需惡意 server | 以 `RecordedMCP` 模擬 schema 變更 |
| T-SYS-08（逾時檢視） | 屬人工檢視 | 由 `code-reviewer` 複核 |

## 4. 覆蓋統計

案例數為 `cases.md` 中實際定義的測試 ID 數量（可機器核對）；一個案例可服務多條需求，因此兩欄不對稱。

| 區域 | 需求數 | 案例數 | 前綴 |
| --- | --- | --- | --- |
| CONV | 10 | 12 | T-CONV |
| TOOL | 15 | 28 | T-TOOL、T-GW、T-MCP、T-SH |
| WEB | 7 | 17 | T-WS |
| JOB | 9 | 14 | T-JOB |
| NARR | 8 | 20 | T-NAR |
| MEM | 15 | 30 | T-MEM |
| SUB | 13 | 21 | T-SUB |
| VOICE | 27 | 125 | T-VOICE、T-AUD |
| CTX | 14 | 30 | T-CTX |
| SYS | 14 | 54 | T-SYS、T-CFG、T-BUS、T-LLM、T-DMN |
| 回合機制（不對應單一需求） | — | 52 | T-AGT |
| 校正工具（不對應單一需求） | — | 13 | CAL |
| 真實對話（不對應單一需求） | — | 15 | T-MODEL、L |
| **合計** | **132** | **431** | |

統計規則：一行一個 ID；`T-CFG-02～09` 這類範圍展開計數；`L-*` 與 `CAL-*` 都在 `cases.md` 的表格裡，全部計入。數字由 `cases.md` 的 ID 直接算出，不是累加舊值。完整性由 `docs/testing/trace.md` 的檢查腳本核對：每個案例 ID 至少被本表引用一次，且本表不引用不存在的 ID。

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

## 7. 主機測試結果：MOD-0011 與 ADR-0012（2026-11-21，第四輪）

`scripts/venv.sh python -m pytest -q` → **278 passed、25 deselected**。第一輪新增 25 個測試；第二輪擴充既有案例的斷言並新增 `test_audio_ledger.py`、`test_agent_cancel.py`；第三輪（驗證審查的兩個回歸）新增 T-AUD-27～29、T-AGT-31；第四輪修掉第三輪記下的 `xfail`，T-AUD-22 轉為正常通過。

下表只列主機可判定的案例；`hardware` 案例（含 T-AUD-02、T-AUD-19）不在其中，需 `hil-tester` 實機執行。

| 案例 | 測試檔與測試函式 | 結果 |
| --- | --- | --- |
| T-AUD-11 | `test_audio_playback.py::test_a_cancelled_write_stops_after_one_twenty_millisecond_slice` | 通過 |
| T-AUD-12 | `test_audio_playback.py::test_an_idle_interrupt_is_cleared_and_never_cuts_the_next_sentence`、`::test_one_interrupt_is_handled_exactly_once`、`::test_a_barge_in_during_an_ack_belongs_to_the_narrating_turn` | 通過（5；另見補強表） |
| T-AUD-13 | `test_audio_playback.py::test_a_generator_that_raises_on_close_does_not_kill_the_speaker`、`::test_closing_a_stream_swallows_a_teardown_failure`、`::test_the_interrupt_path_does_not_wait_for_the_teardown` | 通過（3） |
| T-AUD-14 | `test_audio_barge_in.py::test_loud_playback_is_judged_on_the_residual_not_the_near_signal` | 通過 |
| T-AUD-91、92 | `test_audio_stages.py::test_one_voice_per_turn_including_the_ack`、`::test_the_engine_receives_the_turns_language_verbatim`、`::test_a_turn_with_no_name_uses_the_default_and_turns_resolve_independently` | 通過 |
| T-AUD-93、94 | `test_audio_trim.py`（5 個函式：頭尾修剪、超額靜音、無宣告、整段靜音、尾巴保留） | 通過 |
| T-AUD-95、96 | `test_audio_stages.py::test_the_next_sentence_is_synthesized_while_the_previous_one_plays`、`::test_a_barge_in_drops_the_clip_that_was_already_synthesized`、`::test_a_full_chunk_queue_still_reaches_the_end_of_the_clip`、`::test_a_cut_clip_is_not_written_to_the_out_directory` | 通過 |
| T-AUD-97 | `test_audio_stages.py::test_a_failed_sentence_is_dropped_and_the_next_one_still_plays`、`::test_a_synthesis_that_exceeds_the_deadline_does_not_stop_the_stage` | 通過 |
| T-AUD-98 | `test_audio_stages.py::test_an_item_in_the_synthesizers_hand_is_not_a_drained_turn` | 通過 |
| T-AUD-99 | `test_audio_stages.py::test_the_padding_between_two_clips_never_reaches_the_speaker` | 通過（主機；實機未量） |
| T-AUD-100 | `test_audio_stages.py::test_a_sanitized_tail_that_was_cut_is_reported_as_a_hole` | 通過 |
| T-AUD-101 | `test_audio_regressions.py::test_a_decimal_or_a_version_number_does_not_end_a_sentence`、`::test_an_abbreviation_does_not_end_a_sentence`、`::test_a_line_break_is_a_boundary`、`::test_a_trailing_period_waits_only_for_a_number_or_an_abbreviation` | 通過 |
| T-AUD-15 | `test_audio_playback.py::test_heard_chars_counts_only_sentences_whose_end_time_has_passed`、`test_audio_ledger.py::test_the_cut_point_is_frozen_when_the_barge_in_is_requested`、`::test_the_ledger_forgets_finished_turns_and_stays_bounded` | 通過（3） |
| T-AUD-16 | `test_audio_playback.py::test_a_full_queue_drops_the_new_sentences_and_reports_truncation_once`、`test_audio_ledger.py::test_a_dropped_sentence_caps_the_cut_point_where_it_began`、`::test_a_barge_in_after_a_truncation_keeps_the_hole_clamp` | 通過（3） |
| T-AUD-17 | `test_audio_reference.py::test_a_second_of_playback_reads_as_a_second_of_capture` | 通過 |
| T-AUD-18 | `test_audio_reference.py::test_the_reference_buffer_is_capped_at_three_seconds_and_cleared`、`test_audio_playback.py::test_the_reference_is_cleared_when_playback_drains` | 通過（2） |
| T-AUD-20 | `test_audio_reference.py::test_each_processed_frame_reads_exactly_one_reference_frame`、`::test_flush_returns_the_cleaned_samples_the_canceller_held_back`、`::test_the_next_answer_starts_with_a_silent_prime_after_the_aec_went_idle` | 通過（3） |
| T-AUD-21 | `test_audio_playback.py::test_a_cut_while_the_last_sentence_is_still_buffered_is_reported`、`::test_the_watcher_kills_the_player_while_the_speak_thread_synthesizes` | 通過（2） |
| T-AUD-22 | `test_audio_playback.py::test_a_report_turn_cut_while_still_audible_has_a_non_zero_cut_point`、`test_audio_ledger.py::test_a_cut_after_the_last_sentence_played_keeps_the_whole_cut_point_for_one_turn` | 通過（2） |
| T-AUD-23 | `test_audio_playback.py::test_a_missing_delta_suppresses_the_report_and_warns` | 通過 |
| T-AUD-24 | `test_audio_playback.py::test_the_streaming_path_pushes_the_reference_before_each_chunk_is_written` | 通過 |
| T-AUD-25 | `test_audio_barge_in.py::test_an_unusable_reference_rate_degrades_the_session_to_half_duplex`、`::test_an_unusable_source_rate_is_refused` | 通過（2） |
| T-AUD-30 | `test_audio_barge_in.py::test_door_mode_never_feeds_the_recogniser_below_the_threshold` | 通過 |
| T-AUD-31 | `test_audio_barge_in.py::test_a_burst_under_the_pause_threshold_does_nothing` | 通過 |
| T-AUD-32 | `test_calibration.py::test_door_without_a_usable_threshold_falls_back_to_half_duplex` | 通過 |
| T-AUD-33 | `test_calibration.py::test_a_removed_mode_falls_back_to_half_duplex` | 通過 |
| T-AUD-34 | `test_audio_barge_in.py::test_door_mode_cuts_the_turn_once_the_user_keeps_talking` | 通過 |
| T-AUD-53 | `test_audio_barge_in.py::test_loud_playback_is_judged_on_the_residual_not_the_near_signal`（能量足夠但沒有文字的部分由 T-AUD-14 的同一個測試涵蓋） | 通過 |
| T-AUD-54 | `test_audio_barge_in.py::test_a_false_alarm_never_becomes_a_turn`、`::test_an_utterance_that_completes_while_paused_is_dropped` | 通過（2） |
| T-AUD-46 | `test_audio_barge_in.py::test_a_false_alarm_pauses_and_then_resumes_without_cutting_the_turn` | 通過 |
| T-AUD-47 | `test_audio_barge_in.py::test_speech_that_resumes_after_a_pause_still_commits` | 通過 |
| T-AUD-48 | `test_audio_barge_in.py::test_the_arbiter_pauses_on_the_first_burst_and_commits_if_it_continues`、`::test_the_arbiter_resumes_after_the_grace_window`、`::test_speech_after_a_pause_continues_the_same_count`、`::test_reset_drops_a_pause_that_can_no_longer_apply` | 通過（4） |
| T-AUD-49 | `test_audio_playback.py::test_pausing_the_writer_stops_between_slices_and_resumes_without_repeating`、`::test_a_committed_interrupt_wins_over_a_pause` | 通過（2） |
| T-AUD-50 | `test_audio_playback.py::test_a_held_gate_keeps_the_microphone_closed_until_it_resumes` | 通過 |
| T-AUD-51 | `test_audio_barge_in.py::test_a_false_alarm_never_becomes_a_turn` | 通過 |
| T-AUD-52 | `test_audio_barge_in.py::test_an_utterance_that_completes_while_paused_is_dropped` | 通過 |
| T-AUD-35 | 無自動測試：實機打斷 TTS 串流後檢查 stderr | 手動驗證（2026-11-25，兩種模式乾淨） |
| T-AUD-36 | `test_tts_edge.py::test_a_decode_that_fails_on_its_own_is_quiet_without_debug`、`::test_a_decode_that_fails_on_its_own_is_reported_under_debug`、`::test_a_broken_pipe_from_an_interrupt_is_not_reported` | 通過（3） |
| T-AUD-37 | `test_audio.py::test_the_pending_task_message_is_dropped_but_a_real_loop_error_is_not` | 通過 |
| T-AUD-38 | `test_display.py::test_a_partial_prints_only_what_is_new` | 通過 |
| T-AUD-39 | `test_display.py::test_a_partial_that_repeats_prints_nothing` | 通過 |
| T-AUD-40 | `test_display.py::test_a_revised_partial_is_not_reprinted_and_continues_from_the_new_text` | 通過 |
| T-AUD-41 | `test_display.py::test_a_partial_yields_while_an_answer_is_streaming` | 通過 |
| T-AUD-42 | `test_display.py::test_an_answer_finishes_a_partial_line_before_it_starts` | 通過 |
| T-AUD-43 | `test_display.py::test_lines_from_two_threads_are_never_spliced` | 通過 |
| T-AUD-44 | 無自動測試：實機麥克風與真實終端 | 未執行 |
| T-AUD-45 | `test_display.py::test_close_ends_an_open_partial`、`::test_streaming_partial_reports_the_open_partial_and_clears_it`、`::test_streaming_partial_is_false_while_an_answer_is_open` | 通過（3） |
| CAL-01 | `test_calibrate_cli.py::test_all_three_steps_run_by_default_and_report_their_number` | 通過 |
| CAL-02 | `test_calibrate_cli.py::test_one_step_only_overwrites_the_fields_it_measured` | 通過 |
| CAL-03 | `test_calibrate_cli.py::test_a_dry_run_writes_nothing` | 通過 |
| CAL-04 | `test_calibrate_cli.py::test_a_dry_run_leaves_an_existing_file_untouched` | 通過 |
| CAL-05 | `test_calibrate_cli.py::test_an_unknown_step_is_refused_before_anything_runs` | 通過 |
| CAL-06 | `test_calibrate_cli.py::test_missing_yes_refuses_before_measuring` | 通過 |
| CAL-07 | `test_calibrate_cli.py::test_step_two_reports_the_door_and_the_derived_values` | 通過 |
| CAL-08 | `test_calibrate_cli.py::test_a_corrupt_file_is_replaced_instead_of_crashing` | 通過 |
| CAL-09 | `test_calibrate_cli.py::test_step_numbers_and_names_select_the_same_step` | 通過 |
| CAL-10 | `test_calibrate_cli.py::test_a_mode_that_needs_a_missing_input_is_reported_as_unknown` | 通過 |
| CAL-11 | `test_calibrate_cli.py::test_a_hand_judged_mode_survives_a_run_that_does_not_measure_the_echo` | 通過 |
| T-AUD-26 | `test_agent_playback.py::test_a_report_for_an_unknown_turn_writes_nothing` | 通過 |
| T-CONV-10 | `test_agent_playback.py::test_a_report_after_turn_end_adds_only_a_playback_record` | 通過 |
| T-CONV-11 | `test_agent_playback.py::test_only_the_first_report_for_a_turn_is_recorded` | 通過 |
| T-CONV-12 | `test_agent_playback.py::test_a_report_past_the_end_of_the_answer_is_clamped` | 通過 |
| T-AGT-28 | `test_agent_playback.py::test_cancelling_a_finished_turn_writes_no_tombstone` | 通過 |
| T-AGT-29 | `test_agent_playback.py::test_history_keeps_only_what_was_heard_and_says_it_was_cut` | 通過 |
| T-AGT-30 | `test_agent_playback.py::test_a_later_report_cannot_move_the_cut_point_backwards` | 通過 |
| T-AGT-03 | `test_agent_playback.py::test_a_suspended_voice_turn_keeps_its_narration_as_a_prefix`、`::test_a_completed_voice_turn_keeps_the_narration_out_of_the_answer`（另見 `test_agent_flow.py` 的 `report` 回合） | 通過（2） |
| T-AGT-05 | `test_agent_cancel.py::test_cancelling_a_thinking_turn_stops_the_stream`、`::test_cancelling_a_suspended_turn_cancels_its_job_and_never_reports` | 通過（2） |
| T-AGT-01 | `test_agent_cancel.py::test_cancelling_a_queued_turn_drops_it_and_a_stranger_leaves_no_marker` | 通過 |
| T-AUD-27 | `test_audio_playback.py::test_a_report_turn_cut_before_it_reaches_the_player_still_reports_once`、`::test_a_single_sentence_answer_cut_before_its_first_recording_still_reports_once`、`test_audio_ledger.py::test_a_turn_that_resolves_without_recording_is_not_forgotten`、`::test_a_rebuilt_turn_keeps_its_trusted_verdict` | 通過（4） |
| T-AUD-28 | `test_audio_reference.py::test_an_idle_request_from_another_thread_lands_at_the_next_call_boundary`、`::test_a_reset_storm_across_two_hundred_chunks_keeps_every_chunk_whole` | 通過（2） |
| T-AUD-29 | `test_audio_playback.py::test_a_report_for_a_turn_that_never_went_in_flight_is_dropped`、`::test_a_narration_only_turn_in_flight_is_accepted` | 通過（2） |
| T-AGT-31 | `test_agent_playback.py::test_a_voice_turn_rebuilds_its_spoken_text_from_the_ack_and_the_answer`（4 種結尾）、`::test_a_text_turn_does_not_speak_its_answer` | 通過（5） |

第三輪補上的理由與偵測方式（每一項都以回退修正驗證過會失敗）：

| 缺陷 | 為什麼第二輪看不到 | 測試 | 回退後失敗 |
| --- | --- | --- | --- |
| `assistant.end` 之後的第一個音框就把回合清掉，切點回報永遠送不出去 | 舊報告測試只在播放後呼叫一次 `_emit_reports`；真實 session 每 32 ms 呼叫一次 | T-AUD-27（4 支） | 是（清掉「無錄音即結束」的條件，或同時移除信任記憶） |
| `mark_idle()` 從播放執行緒直接改 carry，與擷取執行緒的 `process_chunk` 競爭 | 沒有任何測試讓兩者交錯 | T-AUD-28（2 支） | 是（改成直接改 carry） |
| 未進入播放的回合仍會被追蹤、留下待送報告 | 舊測試只驗證「有記錄」的那一半 | T-AUD-29 | 是（移除 not-in-flight 守衛；旁白那一半移除 `ledger.begin()` 才會失敗） |
| `narration_text` 由 strip 後的字串切出來，結尾空白會吃掉確認語的字元 | 舊測試的回答沒有結尾空白 | T-AGT-31 | 是（改回 strip 後切片） |

**已知缺陷已修（第四輪）**：切點在「最後一句已播完之後、裝置緩衝還在響」時會變成 0——真實節奏下每個音框都會呼叫 `take_ready()`，而舊的 `_forget_finished_locked()` 在回合「有錄音、已信任、已排空」時就把它刪掉，之後才到的 `request()` 重建出一個沒有錄音的回合。現在的 `PlaybackLedger` 把**最新一個**播完的回合移進單一的 `_linger`，直到（a）它的回報送出、（b）下一個回合的第一個項目到達播放器，或（c）同一回合再次播放（取回自己的狀態）；同時 `_turn()` 會從 `_linger` 取回狀態，所以尾巴上的切點算得出來。`test_audio_ledger.py::test_a_cut_after_the_last_sentence_played_keeps_the_whole_cut_point_for_one_turn` 驗證切點、回報後的退場、被下一回合取代、以及「同時最多一個」的上限（含兩個回合在同兩幀之間完成、以及遲到的 `record()` 不得累積）。回退 `_linger`（恢復舊的「一律刪除」）會讓它失敗。
