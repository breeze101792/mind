# 對話狀態機（權威圖）

狀態：current（ADR-0017、ADR-0018 已納入；第 5 列的 50 ms 競態分支為防禦性、不可達；ADR-0019／0020／0021 已納入並實作；ADR-0023 的裝置埠常數已納入並實作（macOS 實機未驗））· 更新：2026-12-02 · 對應程式：`src/mind/audio/app.py`、`src/mind/audio/pipeline.py`、`src/mind/audio/player.py`、`src/mind/core/agent.py`、`src/mind/daemon/server.py`

**維護規則（硬性）**：任何改動這一組狀態機、判定條件，或第 8 節的常數，必須在**同一個變更**裡更新這份文件；只改程式不改這張圖，視為未完成。`docs/README.md` 的索引列要在同一次變更裡一起改。

## 0. 這份文件回答什麼

使用者講一句話到助理出聲，中間有四個會卡住的地方：麥克風什麼時候算「你在講」、播放什麼時候該停、插話什麼時候成立、背景結果什麼時候可以講。這四件事分別在音訊前端的擷取執行緒、播放執行緒、仲裁器，以及 daemon 的 agent worker 裡。這份文件把它們畫在同一組圖上，讓任何一個改動都能看出它會動到哪一條路徑。

## 1. 行程、執行緒與訊息

```mermaid
flowchart LR
  subgraph AUDIO["mind-audio session（獨立行程）"]
    CAP["capture thread<br/>唯一寫 socket"]
    READ["reader thread<br/>事件 → 顯示 / 待播佇列"]
    SYN["synth thread（ADR-0019）<br/>sanitize → TTS → 修剪"]
    SPEAK["play thread<br/>裝置埠寫入 + 時間軸"]
    WATCH["watchdog thread<br/>開麥 / 靜音"]
  end
  subgraph DAEMON["mind daemon（獨立行程）"]
    CONN["connection read loop<br/>_dispatch"]
    PUMP["connection pump<br/>bus → socket"]
    WORK["agent worker<br/>每 session 一個"]
    NARR["narration.run"]
    COMP["compressor task<br/>每 session 至多一個"]
  end
  LLM[("LLM / HTTP")]
  MCP[("MCP servers")]
  MEM[("session JSONL / FTS")]
  CAP -->|input.text · input.state<br/>turn.cancel · speech.report| CONN
  PUMP -->|turn.start/end · assistant.delta/end<br/>narration · job.report| READ
  READ -->|SpeechItem| SYN
  SYN -->|Clip| SPEAK
  WORK --> LLM
  WORK --> MCP
  WORK -->|schedule / preempt| COMP
  COMP -->|摘要請求| LLM
  COMP -->|load_span / append_summary| MEM
  WORK --> MEM
  NARR --> PUMP
```

`synth` 執行緒與 `ready` 佇列是 ADR-0019：`reader` 交句子給 `synth`，`synth` 交 clip 給 `play`。三條執行緒都在 `_session()` 建立。

四個執行緒共享的狀態（都在 `_session()` 建立）：

| 物件 | 意義 | 寫入者 |
| --- | --- | --- |
| `far_active` | 喇叭在播 | 播放側（`PlaybackGate`） |
| `interrupt` | 立刻切掉目前答案 | `_commit_barge_in()`；只有 `_handle_interrupt()` 清除 |
| `pause` | 試探性插話，播放器停止寫入 | 仲裁器決策 |
| `capture_active` | 一個語句正在進行 | 擷取執行緒（`input.state` 的邊緣） |
| `idle` | 沒有待播句子（ADR-0019 之後＝`speech` 空、`ready` 空、合成器手上無項目） | 播放側（`_StageQueues`） |
| `epoch`（ADR-0019） | 插話成立時遞增；合成與播放各比對一次，擋掉清佇列之後才 push 的 clip | `_handle_interrupt()` |
| `ledger` | 每回合已播到哪裡（`speech.report` 的來源） | 播放側寫、擷取側送 |
| `arbiter` | 插話仲裁 | 擷取執行緒 |
| `cut_turn`（ADR-0017，已實作） | 插話成立後要靜音的回合；`active_turn` 的值 | 擷取執行緒寫、reader 讀 |

## 2. 擷取迴圈（每 32 ms）

```mermaid
flowchart TD
  F["每一幀"] --> REP["_emit_reports()<br/>送出 speech.report"]
  REP --> SYNC["input.state 邊緣<br/>必須在任何 continue 之前"]
  SYNC --> FAR{"喇叭在響？"}
  FAR -->|否| FEED
  FAR -->|是| MODE{"barge_in 模式"}
  MODE -->|half-duplex| DROP["丟掉這一幀"] --> F
  MODE -->|aec / headphones| US1["user_speech =<br/>殘餘 > 門檻"]
  MODE -->|door| TAIL{"已暫停？"}
  TAIL -->|是| US2["user_speech =<br/>near > vad_threshold"]
  TAIL -->|否| US3["user_speech =<br/>residual > barge_in_door"]
  US1 --> ARB["arbiter.feed()"]
  US2 --> ARB
  US3 --> ARB
  ARB --> DEC{"決策"}
  DEC -->|pause| P1["pause.set()<br/>播放器停止寫入"]
  DEC -->|resume| P2["pause.clear()<br/>pipeline.discard()"]
  DEC -->|ready / none| GATE
  P1 --> GATE
  P2 --> GATE
  GATE{"door 且 user_speech = false？"}
  GATE -->|是，且暫停中且 near < vad| SIL["餵安靜<br/>讓句子能結束"] --> FEED
  GATE -->|是| DROP2["丟掉回音"] --> F
  GATE -->|否| FEED["pipeline.feed()"]
  FEED --> UT{"語句定稿？"}
  UT -->|否| F
  UT -->|是| PAUSE{"暫停中？"}
  PAUSE -->|否| SEND["input.text（一般端點）"]
  PAUSE -->|是| TEXT{"有文字 且 burst ≥ 500 ms？"}
  TEXT -->|是| COMMIT["turn.cancel → input.text"]
  TEXT -->|否| LOSE["文字不留<br/>resume 時 discard"]
```

重點：

- `half-duplex` 在播放中把整幀丟掉，包含你正在講的話；這是本機校正結果（`echo_erle_db` 約 1 dB，見 `calibration.md`）。
- `door` 模式只把 AEC 殘餘超過 `barge_in_door` 的音框送進辨識，所以**能辨識出字就代表是近端**；`burst_ms` 只是「有多少音框超過目前生效的門檻」。
- **門檻在 pause 的那一刻就換（ADR-0016）。** 播放器停止寫入後，判定（計數與餵入）從 `barge_in_door` 切回 `vad_threshold`；緩衝裡剩下約 0.2 s 的助理聲音會一起被餵進辨識、也會計數。使用者的聲音比回音大，這個混合是刻意接受的。
- 一般端點是「安靜 1200 ms 且文字 300 ms 沒變」；插話路徑的定稿也走同一條，只是之後由 `pause` 與 `burst_ms` 決定要不要成立。

## 3. 插話仲裁器

`BargeInArbiter.feed()` 只回四個字串：`pause`、`ready`、`resume`、`None`。`ready` 沒有任何消費者，只是 log 與診斷。

```mermaid
stateDiagram-v2
  [*] --> Quiet
  Quiet --> Paused: 連續超門檻 ≥200 ms
  Paused --> Ready: 連續超門檻 ≥500 ms
  Paused --> Quiet: 安靜 ≥1500 ms<br/>回 resume
  Ready --> Quiet: 安靜 ≥1500 ms<br/>回 resume
  note right of Ready
    只是旗標，不是決定
  end note
  note left of Quiet
    resume 時呼叫 pipeline.discard()
    已辨識的文字一併丟掉
  end note
```

**成立與否不在仲裁器裡**，在擷取迴圈的定稿處理（第 2 圖最後兩個節點）：

```
成立 ⇔ utter.text 非空  AND  arbiter.burst_ms ≥ BARGE_IN_COMMIT_MS(500)
```

成立時 `_commit_barge_in()` 依序做：`interrupt.set()` → `pause.clear()` → `turn.cancel`；接著 `_send_input()` 把定稿文字以 `input.text` 送出。不成立時不送任何訊息，等 `resume` 把管線清掉。

## 3.5 插話呼叫：狀態機與案例

「打斷」對使用者的意思是：**那一段答案不會再出現**——不是剩下的句子、不是已合成的那一句、也不是之後才到的文字。唯一可能還聽得到的是裝置裡已經排隊的 ≤300 ms。

| 狀態 | 意思 |
| --- | --- |
| `speaking` | 助理在講；麥克風照模式的門檻判定 |
| `paused` | 試探成立，播放器停止寫入，時間軸凍結；正在等文字與計時 |
| `interrupted` | 插話成立；該回合永久靜音，直到它的 `turn.end` |
| `answer-over` | 答案播完（自然排空或已切）；之後照一般收音 |

| 從 → 到 | 事件 | 條件 | 使用者看到／聽到 | 送給核心 |
| --- | --- | --- | --- | --- |
| `speaking` → `paused` | 連續 ≥200 ms 超門檻 | `far_active`，且該模式的判定成立 | 在下一個 20 ms 切片停住；佇列留著；裝置裡 ≤300 ms 可能播完（macOS 的埠是 20 ms period ＋ 40 ms 裝置緩衝，見 ADR-0023） | 無 |
| `paused` → `paused` | pause 成立後的第一幀 | `door` 模式 | 無聲變化；判定從 door 切到 vad，音框開始計數並餵進辨識（ADR-0016） | 無 |
| `paused` → `speaking` | 最後一個超門檻音框後安靜 1500 ms | 沒有成立 | 從停住的那個樣本續播；不重播、不跳過；辨識狀態丟棄 | 無 |
| `paused` → `paused` | 語句定稿 | 沒有文字，或 `burst_ms` < 500 | 無聲；已辨識的文字丟棄；暫停持續到寬限到期 | 無 |
| `paused` → `interrupted` | 語句定稿 | 有文字 **且** `burst_ms` ≥ 500 | 答案立刻永久靜音 | `turn.cancel` → `input.text`；下一幀送 `speech.report{barge_in}` |
| `interrupted` → `interrupted` | 該回合的 `assistant.delta` / `assistant.end` 尾句 / `narration` 遲到 | 事件屬於已切回合（`active_turn`） | 必須無聲（ADR-0017；今天還會播） | 無（記帳與狀態重設照做，見下） |
| `interrupted` → 新回合 | 新回合的 `turn.start` 與第一句 | 使用者已放開 | 只聽到新答案；舊答案不續播、不重試、不摘要 | 新回合照常 |
| `paused` → `answer-over` | `far_active` 在成立前自己清掉 | 防禦性；實務上不可達（見下） | 播放已結束，麥克風照一般收音 | 片段定稿後 `input.text` |

暫停時，緩衝裡的音會照樣播完（停止寫入不會讓管線裡那 0.17 s 消失），`far_active` 卻不會因此清掉——`hold()` 凍結時間軸，`tick()` 不開麥。ADR-0016 的處理是把這段緩衝當成「你已經在講」的一部分：計數與辨識都從 pause 起照 vad 走，所以「你聽到答案結束」可以發生在任何靠末尾的暫停（第 5 列）。相對地，「`far_active` 自己清掉」實務上**不可達**：watchdog 在同一次 50 ms 迭代裡先 `hold()` 再 `tick()`，而 `hold()` 之後 `tick()` 不會成立；剩下的窗口只有那兩個呼叫之間的微秒。它是防禦性分支，T-AUD-67 標為 `unverified`（跳過），不是漏測。

### 案例矩陣

每一列都是一個測試；「今天」是目前的實作狀態。

| # | 情境 | 使用者聽到 | 系統送出 | 今天 |
| --- | --- | --- | --- | --- |
| 1 | 沒在播 | 正常對話 | 端點後一個 `input.text` | 通過（一般回合） |
| 2 | 播放中低於門檻的音框 | 答案不中斷 | 無 | 通過（T-AUD-30／31） |
| 3 | ≥200 ms 超門檻 | 停在切片邊界；≤300 ms 可能播完 | 無 | 通過（T-AUD-48；切片行為是 T-AUD-49） |
| 4 | 暫停後安靜（無文字） | ≤1500 ms 後從同一樣本續播 | 無 | 通過（T-AUD-46／53） |
| 5 | 暫停落在答案最後 0.2–0.3 s：緩衝播完，`far_active` 仍為真 | 答案自然結束；你的話若達 500 ms 仍成立（對已結束回合的 `turn.cancel` 是 no-op），否則依第 8 列丟棄 | 成立時 `turn.cancel`＋`input.text` | 通過（T-AUD-70；`PlaybackGate` 注入時鐘） |
| 6 | 定稿但沒有文字 | 同 4 | 無 | 通過（T-AUD-53） |
| 7 | 定稿、1 個字、burst <500 | 同 4；音節不到核心 | 無 | 通過（T-AUD-54） |
| 8 | 定稿、有字、burst <500（**維持的規則**） | 從停住處續播，不回應；糾正遺失，必須重講 | 無 | 通過（T-AUD-62） |
| 9 | 定稿、有字、burst ≥500 | ≤300 ms 後永久靜音；你的話成為新回合 | `turn.cancel` → `input.text` → `speech.report` | 通過（T-AUD-34） |
| 10 | 成立後遲到的 `assistant.delta` | 必須無聲 | 不入佇列 | 通過（T-AUD-63） |
| 11 | 成立後 `assistant.end` 的尾句 | 必須無聲；切點仍回報 | 不入佇列；`resolve` 照做 | 通過（T-AUD-64） |
| 12 | 已切回合的 `turn.end` | 無 | 該回合唯一一筆切點回報 | 通過（T-AUD-65） |
| 13 | 新回合開始 | 只有新答案 | 新回合事件；舊回合至多一筆回報 | 通過（T-AUD-65） |
| 14 | 連續兩次插話 | 各自切斷；第一段永不在第二段之後出現 | 每次一組 `turn.cancel`＋`input.text`＋回報 | 通過（T-AUD-66） |
| 15 | 切在 `job.report` 播到一半 | 報告停止、不重播 | `heard_chars=0`、`reason=barge_in` | 切點通過（T-AUD-22）；「不重播」仍**缺斷言** |
| 16 | `half-duplex`，播放中說話 | 整段答案照播；重疊的話遺失 | 播放中無 | 通過（T-AUD-68） |
| 17 | `door`，pause 後的正常音量（含約 0.2 s 緩衝回音） | 立刻計入並餵入辨識；助理尾巴可能混進你的句子 | ≥500 ms 成立 | 通過（T-AUD-60） |
| 18 | 224 ms 咳嗽 ＋ 約 200 ms 緩衝回音 | 仍然不成立（384–424 ms） | 無 | 通過（T-AUD-61）；前提是緩衝 <276 ms |
| 19 | `aec`／`--headphones` | 同樣 200／500／1500 | 同 9 | `aec` 通過（T-AUD-14）；`--headphones` 未單獨測；本機校正選 door |
| 20 | 成立後繼續說 | 第二句以新答案重新判定（200／500） | 再一個 `input.text` | 通過（T-AUD-69） |
| 21 | 已切回合的 `narration`（帶 `turn_id` 的 `ack`）遲到 | 必須無聲 | 不入佇列 | 通過（T-AUD-71）；`progress` 的 `turn_id` 是 null，不受影響 |

三條決策：

- **維持 500 ms 下限：文字不單獨成立。** 低於下限的已辨識文字直接丟棄，不送核心（第 8 列）。ADR-0016 讓 pause 之後的整段（含緩衝回音）都計入，但下限本身沒動。
- **切斷後只抑制輸出，不抑制記帳**（第 10～12、21 列）：`shown`、`pending`、`consumed`、`first_delta` 照常更新與重設，`assistant.end` 的 prefix 檢查與 `ledger.resolve()` 照做，否則 `take_ready()` 會因 `trusted is False` 丟掉切點回報（REQ-VOICE-002）。成員是 `active_turn`（被取消的回合），不是正在播的 `playing_turn`；`turn_id` 為 `None` 時（沒有生成中的回合）沒有遲到事件可擋。
- **測試台已補齊**：`ScriptedConnection` 可在中途推送事件（第 10～14、21 列），`PlaybackGate` 可注入時間（第 5 列）。五個 reader 級測試在移除修正後會失敗，確認不是空斷言。

## 4. 播放：合成與寫入是兩個階段（ADR-0019）

```mermaid
flowchart TD
  subgraph SYN["synth thread"]
    GET["speech.get（50 ms）"] --> TO{"取到句子？"}
    TO -->|否且 interrupt| INT
    TO -->|否| GET
    TO -->|是| CAN{"interrupt？"}
    CAN -->|是| INT
    CAN -->|否| IDLE["idle.clear()"]
    IDLE --> CAP{"使用者在講話？"}
    CAP -->|是| WAIT["等你講完<br/>每 50 ms 檢查"]
    WAIT --> WC{"放開 / interrupt / >120 s"}
    WC -->|interrupt| DROP["丟掉手上這句<br/>（播放側處理 interrupt）"]
    WC -->|超過 120 s| WARN["警告一次，照合成"]
    WC -->|放開| SAN["sanitize → TTS 串流 → 修剪"]
    CAP -->|否| SAN
    WARN --> SAN
    SAN --> PUSH["push Clip<br/>（epoch 不符即丟）"]
  end
  subgraph PLAY["play thread"]
    TAKE["ready.get"] --> EP{"epoch 相符？"}
    EP -->|否| TAKE
    EP -->|是| CH["逐 chunk：reference.push<br/>→ gate.mark → 20 ms 切片經埠寫入"]
    CH --> REC["ledger.record（切點）"]
    CH -->|被切| INT
  end
  PUSH --> TAKE
```

- `_handle_interrupt()` 是唯一清除 `interrupt` 的地方：`epoch += 1` → abort player → `gate.release()` → 清參考 → 清 `speech` 與 `ready` → `idle.set()` → 記切點（`speech.report{reason=barge_in}`）→ 清旗標。TTS 產生器由合成執行緒自己關閉：它擁有那個產生器，跨執行緒關閉會拋 `generator already executing`。
- 合成器不讀 `pause`（暫停只停寫入，不停合成），也不得拋例外（`ERR-AUD-008`）；每次合成有 `tts_timeout_ms` 截止時間。
- `gate.mark`、`reference.push`、`ledger.record`、`players.open` **只在 play thread**：參考時間軸要落後一個「已寫入」的樣本，提前就是讓 AEC 判錯幀。
- `ledger.begin(turn_id)` 也在 play thread，取到 clip 之後：`begin()` 會清掉上一個回合的殘留切點（`app.py:1112`），提前到合成側等於在上一回合的尾巴還在響時就把它刪掉。
- 開麥時刻 = 播放時間軸終點 + `playback_margin_ms`；`gate.tick()` 只在該邊緣回一次 `true`，並在沒有活動回合、沒有待播句子時印 `listening - your turn`。
- 被扣住的句子是區域變數，插話時 `_handle_interrupt()` 清不到它，所以等待迴圈自己丟棄它。

## 5. 核心：回合與報告

```mermaid
stateDiagram-v2
  [*] --> IDLE
  IDLE --> THINKING: input.text<br/>收養 pending_reports
  THINKING --> THINKING: tool_calls → job<br/>≤ ack_threshold_ms 結果回模型
  THINKING --> SUSPENDED: 工具超過門檻<br/>尚未出聲才播 ack<br/>turn.end(suspended)
  THINKING --> IDLE: 定稿（accepted 或回滾）
  SUSPENDED --> PENDING: 任務完成 job_finished
  PENDING --> PENDING: 使用者正在講話<br/>最多 60 s
  PENDING --> REPORT: 沒在講話 / 期限到
  PENDING --> THINKING: 下一句 input.text 到達<br/>整批併入同一回合
  REPORT --> IDLE: 定稿 → 發 job.report
```

`PENDING` 不是回合，只是 `pending_reports[session]`。相關規則：

- **確認語只在該回合尚未出聲時播（ADR-0018）**：掛起前的 `ack` 以 `"".join(context.display).strip()` 為判準；模型自己預告了查資料就不再補一句，`narration_text` 為空。`progress` 的 `turn_id` 仍是 `null`，不受影響。
- **收養是無條件的**：只要 `pending_reports` 非空，下一則 `input.text`（語音或文字）就整批併入該 `user` 回合。`capturing` 只決定「報告回合能不能開始」，不決定「要不要合併」。
- **等待**：合併計時器到期時若你正在講話，不排回合，等放開或 `report_hold_max_ms`（預設 60 s）到期；worker 在呼叫模型前再檢查一次，被擋下就把批次放回清單（批次已等滿上限時不再擋）。
- **回滾**（批次放回 `pending_reports`）：`suspended`、`error`、沒有任何文字的中斷、排隊中被取消、收尾途中拋錯。
- **不回滾**：`budget`、已有部分文字的中斷——模型已經看過報告區塊，重講會重複。
- **合併回合**：`kind=user`、帶 `report_ids`、不發 `job.report`、不寫 outbox；來源子句與 `report_ids` 只在實際收下批次時寫入。
- **獨立報告回合**：發 `job.report`；沒有前端連線時寫 outbox。

## 5.5 上下文壓縮（ADR-0022）

壓縮不是回合狀態，是一條與 worker 平行的 task；它只影響「下一個回合看到什麼」，不影響當前回合。

```mermaid
sequenceDiagram
  participant W as agent worker
  participant C as compressor task
  participant L as LLM
  participant M as memory

  W->>W: 組 context → estimate
  alt 估算 < 80%
    W->>L: stream(messages)
  else 估算 ≥ 80%
    W->>C: schedule(session)（不 await；範圍由 C 重算）
    W->>L: stream(messages)  ← 不被壓縮阻擋
    C->>M: load_span(from_seq, to_seq)
    C->>L: save_summary(covers, text)<br/>first_token_ms = 60 s
    L-->>C: summary
    C->>C: retained_facts ≥ 0.80 ?
    C->>M: append_summary(covers, text, model, fidelity)
  end
  Note over W,C: turn.start 到達 → preempt(session_id)：取消該 session 的請求，範圍留待重試
  W->>W: 下一個回合邊界：covers 內的 seq 不進歷史，<br/>摘要以 system 插在最近 8 組之前
```

三條不變量：

1. **保留區不動**：最近 `min_recent_turns`（8 組）永遠是原句；換入前後逐位元組相同。
2. **只在邊界換入**：工具續答之間不換，否則同一回合的模型會看到兩個不同的過去。
3. **原文不動**：`covers` 指到的記錄留在檔案與索引裡；摘要只是送進模型的那一份視窗。

## 6. 一次插話的實例（2026-11-25，`door` 模式）

```mermaid
sequenceDiagram
  participant U as 使用者
  participant A as audio 前端
  participant D as daemon
  U->>A: 播放中說「我指的是加州」
  A->>A: pause（200 ms，播放器停寫）
  A->>A: 0.3 s 內仍是 door 判定：正常音量不計，計數歸零
  A->>A: 定稿；burst 384 ms < 500
  A->>A: 文字不留；1500 ms 後 resume → discard()
  A->>U: 播反問的第二句
  Note over U,A: 糾正從未到核心，聽起來像被忽略
  U->>A: 重講一次
  A->>D: input.text
  D->>D: 新回合 → 我查一下 → suspended
```

這是 **ADR-0016 之前的實測**。現在同一段會是：pause 那一刻門檻就切回 vad，你 1 秒、6 個字的整段都計入，連續 500 ms 成立，`turn.cancel` 與 `input.text` 都送出；不會再丟掉。同一天稍早成功的那次（burst 992 ms）在修正後行為不變。

## 7. 決策點與原始碼位置

| 決策 | 位置 |
| --- | --- |
| 這一幀算不算使用者在講話 | `audio/app.py` `_session()`（EchoGate／DoorGate／vad_threshold 三選一） |
| 暫停／成立／恢復 | `audio/app.py` `BargeInArbiter.feed()` |
| 插話成立後做什麼 | `audio/app.py` `_commit_barge_in()`、`_send_input()` |
| 暫停後何時改用 vad | `audio/app.py` `_session()`（`pause.is_set()`） |
| 丟棄辨識結果 | `audio/app.py` `_session()`（`decision == "resume"` → `pipeline.discard()`） |
| 開始播一句之前等不等 | `audio/app.py` `_speak_loop()`（取句後、合成前） |
| 一句用哪個聲音（ADR-0020） | `audio/app.py` `_read_events()` 的 `language_for()`（每回合一次，含 `ack`；`progress` 用 session 預設） |
| 頭尾靜音剪多少（ADR-0021） | `audio/trim.py`＋各引擎的 `padding_ms`；套在合成階段，順序在 `reference.push` 之前 |
| 合成與播放的交界（ADR-0019） | `audio/app.py` `_StageQueues`、`Clip`、`_synth_loop()`、`_synth_worker()` |
| 切斷點與回報 | `audio/app.py` `PlaybackLedger`、`_handle_interrupt()`、`_emit_reports()` |
| 你正在講話的訊號 | `audio/app.py` `_sync_capture_state()` → `daemon/server.py` `_dispatch` → `agent.note_input_state()` |
| 收養批次 | `core/agent.py` `handle_input()` |
| 排報告／等放開／期限 | `core/agent.py` `_flush_reports()`、`_worker()` |
| 接受或回滾 | `core/agent.py` `_finalize()`、`_rolled_back()`、`_close_reports()` |
| 斷線與換 session 的釋放 | `daemon/server.py` `handle_connection()`、`_dispatch`（`session.new`） |

## 8. 生效中的常數

| 常數 | 值 | 來源 | 影響 |
| --- | --- | --- | --- |
| 音框 | 32 ms | `mind.toml` `audio.frame_ms` | 全部判定的時間粒度 |
| VAD 門檻 | **0.0055** | `calibration.toml` `vad_threshold`（覆蓋 `mind.toml` 的 0.02） | 端點、非播放時的 user_speech |
| 插話門檻 `barge_in_door` | **0.0018**（殘餘回音 × 2） | `calibration.toml` | AEC 殘餘要多大才算「你在講」 |
| 暫停 | 200 ms | `app.py` `BARGE_IN_SPEECH_MS` | 播放器停寫的時機 |
| 成立（burst 下限） | 500 ms | `app.py` `BARGE_IN_COMMIT_MS` | 插話成立的必要條件之一 |
| 恢復 | 1500 ms | `app.py` `BARGE_IN_GRACE_MS` | 誤判後多久續播 |
| 端點 | 1200 ms 安靜 + 300 ms 文字穩定 | `mind.toml` `audio.end_silence_ms` | 一般回合的結束 |
| pre-roll／tail | 500／600 ms | `mind.toml` | 定稿時前後補的樣本 |
| 播放 margin | 200 ms | `mind.toml` `audio.playback_margin_ms` | 開麥時刻 |
| 裝置後端 | `auto` | `mind.toml` `audio.player`（ADR-0023） | `auto`：Linux → `alsa`、macOS → `miniaudio` |
| 播放 period／佇列（macOS） | 20 ms ／ 3 個 period | `audio/player_miniaudio.py` | 暫停到真正安靜的上界 ≈ 100 ms（含 40 ms 裝置緩衝） |
| 收音 period（macOS） | 32 ms（512 samples） | `audio/capture.py` | 等於一個 VAD 音框，橋接層不需再切 |
| watchdog／取句週期 | 50 ms | `app.py` | 開麥、插話、播放閘門的反應粒度 |
| `ready` 深度（ADR-0019） | 1 | `app.py` `READY_DEPTH` | 合成超前的上限；滿了是反壓，不是截斷 |
| 合成截止（ADR-0019） | 15000 ms | `mind.toml` `audio.tts_timeout_ms` | 卡住的 TTS 不得讓播放無聲停住 |
| 靜音門檻／餘裕（ADR-0021） | 0.001（約 −60 dBFS）／40 ms | `audio/trim.py` `TRIM_SILENCE_RMS`、`TRIM_GUARD_MS` | 只剪真正的靜音，不切起音 |
| 播放閘門上限 | 120 s | `app.py` `CAPTURE_HOLD_MAX_S` | 擷取狀態卡住時的防呆 |
| 報告合併／等待上限 | 1500／60000 ms | `mind.toml` `narration.report_coalesce_ms`、`report_hold_max_ms` | 報告要不要併入下一句 |
| 壓縮觸發／目標（ADR-0022） | 80%／65% | `mind.toml` `context.compress_at`、`resume_below` | 什麼時候壓、壓多少 |
| 單次壓縮原文上限（ADR-0022） | 12000 tokens | `mind.toml` `context.max_compress_tokens` | 一次不會把整段歷史吞掉；不夠就下一回合再壓 |
| 原句保留區（ADR-0022） | 8 組 | `mind.toml` `context.min_recent_turns` | 你最近 4 個來回永遠不會被摘要 |
| 摘要保真下限（ADR-0022） | 0.80 | `mind.toml` `context.fidelity_min` | 摘要漏掉太多事實就作廢 |
| 壓縮 prefill 上限（ADR-0022） | 60000 ms | `mind.toml` `context.compress_first_token_ms` | 不得套用對話的 1000 ms |

door 與 vad 由 `mind-audio calibrate` 寫入，機器寫的，換機器會變；其他是程式常數或 `mind.toml`。

## 9. 已知的取捨

1. **成立條件是 AND**：文字與 500 ms 連續語音都要成立。有了 ADR-0016 之後，500 ms 量的是 vad 以上的連續語音，不再是 door 以上；大聲的兩字雜音仍可能切掉答案。
2. **丟棄不可逆**：`resume` 的 `pipeline.discard()` 把已辨識的文字清掉，核心從未收到那句話。
3. **起音仍要壓過 door**：門檻是你平均音量的兩倍（`OPEN-8`，AEC 對真人語句只有約 1 dB）；小聲說話永遠無法打斷。ADR-0016 只修「開始之後」那一段。
4. **`half-duplex` 下播放中不收音**：這段時間你說的話完全不留；`--headphones` 或校正到 `door`／`aec` 才會聽。
5. **緩衝回音會計入**：pause 之後約 0.2 s 的助理尾巴會被算成你的語音（咳嗽的 424 ms 有 200 ms 是它）；換播放器或緩衝變大時，咳嗽的餘裕會跟著變小。

改動前先確認動到的是哪一條；四條都可能讓「你講的話」與「助理聽到的話」不再一致。
