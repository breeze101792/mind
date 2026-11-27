# ADR-0020：聲音在回合層級決定，不在每次合成時決定

狀態：accepted（已實作 2026-11-27）· 取代 ADR-0009（語音第一版只做英文）

## 問題

`tts_edge.py:69`（串流）與 `:133`（非串流）每一次合成都重新判斷：文字裡有漢字就換 `edge_voice_zh`，沒有就用 `edge_voice`。Kokoro 也一樣（`tts.py:85`）。所以一段中文回答裡只要出現一句純英文，喇叭就換成另一個人，語速的計算基準也一起換。

實測（2026-11-27，edge，`rate=+20%`）：`zh-CN-YunxiNeural` 每句首音 0.77–1.18 s、每段尾巴靜音 0.74–0.86 s；`en-US-GuyNeural` 首音 0.5–0.67 s。兩個聲音的音色、語速、句尾語調都不同，使用者聽到的是「兩個人輪流講同一段答案」——這是「割裂感」的第一個來源。

ADR-0009 的理由是「沒有任何 CPU 可用的開源 TTS 在句內中英切換上有可引用的品質證據」。那個理由仍然成立，但它推不出「每句換聲音」——後者是實作選擇，不是那份研究的結論。

## 決策

**一句話屬於一個回合，一個回合用一個聲音。**

1. **決定點是回合，不是句子。** 聲音在該回合第一次需要合成之前解析一次，之後整個回合（含 `ack`、`progress`、尾句、同回合的 `job.report`）都用它。
2. **決定輸入是該回合第一段非空白的顯示文字，含確認語。** 理由：`ack` 與答案在同一個回合，換聲音就是使用者抱怨的那種交替。取「第一段」是因為它先到；若它剛好是英文的 ack 而答案是中文，代價是一個回合聽起來偏英文，比一個回合內換人好。
3. **沒有回合的播報（`progress` 的 `turn_id` 為 `None`）用 session 的預設聲音**，不參與判斷。
4. **策略是設定的值，不是程式分支**：`[audio] voice_policy` = `zh`（預設，全部用 `edge_voice_zh`）| `auto_turn`（每回合依第 2 條判斷）。引擎只收到「用哪個聲音」，不再自己看文字判斷；`synthesize()` 與 `stream()` 都不得含 CJK 判斷。
5. **`multilingual` 不是選項。** 服務端沒有任何 `zh-*` 的 multilingual 聲音（2026-11-27 以 `edge_tts.list_voices()` 列出：`MultilingualNeural` 只有 en-US／en-AU／fr-FR／it-IT／ko-KR／pt-BR）。可用的替代是拿 `en-US-*MultilingualNeural` 念中文，實測首音 1.7–3.4 s（比 `zh-CN-YunxiNeural` 慢約 3 倍），且中文韻律未經人耳確認；列為「換聲音」時的一個候選，不是預設。
6. **未實作、但預留的介面：由 agent 在執行中切換。** 之後要讓模型自己決定「使用者要中文，換聲音」，需要的是一個 session 層級的控制訊息（核心 → 前端）與它自己的 ADR；本決策不引入，也不假設它存在。`voice_policy` 的解析點要因此寫成一個函式（回合 → 聲音），換來源時只動那一個函式。

## 否決的替代方案

| 方案 | 否決原因 |
| --- | --- |
| 維持每句判斷 | 就是被修的問題本身 |
| 全部用英文聲音 | 中文句子由英文聲音念，實測比反向更難懂；而且介面文案與模型輸出都是中文 |
| 用 `en-US-AndrewMultilingualNeural` 念全部 | 首音 2.99–3.35 s，直接吃掉端到端預算（REQ-VOICE-001 的 2.0 s 上限） |
| 一句內依語言切段合成再拼接 | 段與段之間的韻律與停頓要自己造，等於把 ADR-0021 的修剪問題放大到句內；沒有任何證據顯示拼得比單一聲音好 |
| 依 ASR 的語言判斷（使用者講什麼就回什麼） | ASR 目前是英文優先模型，中文是混說路徑；用不可靠的訊號決定音色，錯一次就是一整段答案換人。等 ASR 給得出語言標記再說 |

## 後果

- 一段答案從頭到尾是同一個人，語速一致。
- `zh` 預設下，英文片段由中文聲音念，帶中文腔。這是刻意的取捨：一致性優先於單句的母語發音。
- 引擎介面變大：`synthesize(text, *, voice, speaker, speed)`／`stream(text, *, voice, speed)`。`say`、`compare`、`calibrate`、warmup 四個呼叫端要一起改（`app.py:155,249`、`calibrate.py:397`、`app.py:1668`）；`gpt_sovits` 目前把 `text_lang` 寫死在設定裡（`tts_gpt_sovits.py:61`），要改成由 voice 決定。
- 需求與文件一起改：REQ-VOICE-007 改寫（不再拒答中文）、新增 REQ-VOICE-020、ADR-0009 標為 superseded、`OPEN-2` 關閉、MOD-0011 的 Edge 章與 `docs/README.md`。
- 測試：`tests/test_tts_edge.py` 的 `test_chinese_text_uses_the_chinese_voice` 依設計失效，改成「同一回合的兩個 item 拿到同一個 voice」與「`voice_policy` 兩種值各一例」。
- 聽感仍要人耳確認：`zh` 念英文的腔調能不能接受，只有當事人聽得出來。`mind-audio compare --out` 可以一次產生對照檔。
