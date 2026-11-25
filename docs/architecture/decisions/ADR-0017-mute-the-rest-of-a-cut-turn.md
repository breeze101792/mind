# ADR-0017：插話成立後，該回合的其餘輸出全部靜音

狀態：accepted · 2026-11-25 · 補完 ADR-0014 的「成立」語意

## 問題

插話成立時，前端做的是「把現在的播放切掉」：

1. `_commit_barge_in()` 設 `interrupt`、清 `pause`、送 `turn.cancel`。
2. 播放執行緒在 50 ms 內跑 `_handle_interrupt()`：abort player、清空待播佇列、`interrupt.clear()`。
3. 之後照常運作。

但 `turn.cancel` 之後，daemon 要關掉舊的 LLM 串流才能停止產生（規格是 1 秒內）。這段時間裡的 `assistant.delta` 照樣送到前端，而 `_read_events()` 沒有「這個回合已經被切掉」的概念：

- 每個 delta 照樣印、照樣切句、照樣 `enqueue`；
- `assistant.end` 照樣把最後那半句（`rest`）加進佇列，並用它做 prefix 檢查。

那些句子在佇列裡等；播放閘門（`capture_active`）在使用者講話期間不開播，所以它們**等使用者講完才播**。使用者聽到的就是：我打斷了它，它等我把話說完，又繼續講被切掉那一段。這不是「恢復」（ADR-0014 的 resume 是暫停沒有成立時續播），是成立之後又播。

測試沒抓到：T-AUD-34 只斷言 abort、`turn.cancel`、切點回報，沒有任何一條斷言「成立之後不得再播出該回合的音訊」。

## 決策

插話成立時，記下**被取消的那個回合**（`cut_turn`，單一格）。從那一刻起到該回合的 `turn.end` 為止，前端對它**只做記帳、不做輸出**：

| 動作 | 已切的回合 |
| --- | --- |
| 顯示（終端） | 不印 |
| 切句、進待播佇列（含 `assistant.end` 的尾句） | 不進 |
| `narration` 帶相同 `turn_id`（目前是 `ack`；`progress` 的 `turn_id` 是 null，不在過濾範圍） | 不進 |
| 累計已收到的文字（`shown`）、`pending`、`consumed`、`first_delta` | 照常更新與重設 |
| `assistant.end` 的 prefix 檢查 → `ledger.resolve()` | 照做 |
| 切點回報（`speech.report{reason=barge_in}`） | 不變（在 `_handle_interrupt()` 已凍結） |

**成員是`active_turn`，不是正在播的那一項。** 遲到的 `assistant.delta` 只會來自 daemon 尚未收尾的活動回合，而那正是 `turn.cancel` 送的 id（`_commit_barge_in()` 的 `turn_id` 參數就是 `active_turn[0]`）。播放可能落後於事件流；那時正在播的是較舊的回合，它已經沒有後續事件，拿它當成員擋不到任何東西。`turn_id` 為 `None` 代表沒有生成中的回合（例如切的是 `job.report` 的播放，它的 `turn.end` 早於音訊），那就沒有遲到的事件可擋，清空佇列就夠。

插入點是 `_commit_barge_in()`，在 `interrupt.set()` **之前**：先擋住 reader 的 enqueue，再叫播放執行緒清佇列。`_handle_interrupt()` 可能晚到（講者執行緒正卡在 `tts.stream` 的下一個 chunk），不能當唯一入口。

移除點是 reader 收到該回合的 `turn.end`。若這個回合的 `turn.end` 已經先到（使用者切的是最後一句的音訊），這一格會留著；它只比對 id，而 id 唯一，不會誤傷下一個回合，下一個插話也會覆蓋它。因此不需要集合，也不需要大小上限。

## 為什麼要保留記帳

切點回報需要 prefix 檢查：`assistant.end.display_text` 必須以本地已收到的文字為前綴，`ledger.resolve(trusted=True)` 才會讓 `speech.report` 送出去（`take_ready()` 對 `trusted is False` 直接丟棄）。若把 delta 整個忽略，`shown` 會落後，檢查失敗，切點就永遠不會回報——違反 REQ-VOICE-002。所以「不輸出」不等於「不接收」。

顯示也一起停：使用者打斷之後畫面還在長出句子，看起來就是「它還在講」。

## 否決的替代方案

| 方案 | 否決原因 |
| --- | --- |
| 成立時再清一次佇列就好 | 那些句子是在清空之後才到達的；它們會被播放閘門扣住，等使用者講完才播——正是要修的症狀 |
| 收到 `turn.end` 再清一次 | 同上，且 `turn.end` 可能晚到 1 秒；期間的句子已經進佇列 |
| 已切回合的 delta 全部丟棄 | `shown` 落後 → prefix 檢查失敗 → 切點不回報（REQ-VOICE-002） |
| 用正在播的 `playing_turn` 當判準 | 播放落後於事件流時，正在播的回合已經沒有後續事件；要擋的 delta 屬於活動回合，擋不到 |
| 用集合保存多個已切回合 | 回合是序列的（`turn.end` 一定先於下一個 `turn.start`），單一格就夠；集合只會多出永遠等不到 `turn.end` 的成員 |
| 中斷連線或重開 session | 太重；session 與其餘回合都會受影響 |
| 等 daemon 把串流關快一點 | 那是核心的 1 秒規格（REQ-CONV-007），而且再快也還是有事件在途 |

## 後果

- 使用者的體驗變成「打斷就是打斷」：成立之後不會再聽到該回合的任何一句；下一個回合照常播。
- 終端顯示停在切點；session 記錄仍保有完整的 `display_text`（核心從不改寫），所以事後查得到沒听完的部分。
- 切點回報不受影響：這一格只影響輸出，不動 `PlaybackLedger` 的計算。回報被切斷的回合，`reason=barge_in`，`heard_chars` 仍是成立那一刻凍結的值。
- 被切斷的若是 `job.report` 回合，同樣靜音；報告記錄早已寫入 `.mind/reports/`，不會遺失。
- `job.report` 事件本身不必納入：它在該回合的 `turn.end` **之後**才發布，而音訊只由它產生；切到它時 `active_turn` 已清空，靠 `playing_turn` 後備。
- 這條規則只作用在前端；核心的取消、合併、回滾路徑不變。
- 測試需要一個「中途可推送事件」的 fake socket（現有的 rig 一次把事件餵完就回 EOF，寫不出遲到的 delta）；`PlaybackGate` 另外需要可注入的時間來源，才能決定性地測「暫停落在答案最後 0.3 秒」。兩者都列在案例表。
