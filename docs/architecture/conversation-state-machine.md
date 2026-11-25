# 對話狀態機（權威圖）

狀態：current（描述已實作的行為）· 更新：2026-11-25 · 對應程式：`src/mind/audio/app.py`、`src/mind/audio/pipeline.py`、`src/mind/core/agent.py`、`src/mind/daemon/server.py`

**維護規則（硬性）**：任何改動這一組狀態機、判定條件，或第 8 節的常數，必須在**同一個變更**裡更新這份文件；只改程式不改這張圖，視為未完成。`docs/README.md` 的索引列要在同一次變更裡一起改。

## 0. 這份文件回答什麼

使用者講一句話到助理出聲，中間有四個會卡住的地方：麥克風什麼時候算「你在講」、播放什麼時候該停、插話什麼時候成立、背景結果什麼時候可以講。這四件事分別在音訊前端的擷取執行緒、播放執行緒、仲裁器，以及 daemon 的 agent worker 裡。這份文件把它們畫在同一組圖上，讓任何一個改動都能看出它會動到哪一條路徑。

## 1. 行程、執行緒與訊息

```mermaid
flowchart LR
  subgraph AUDIO["mind-audio session（獨立行程）"]
    CAP["capture thread<br/>唯一寫 socket"]
    READ["reader thread<br/>事件 → 顯示 / 待播佇列"]
    SPEAK["speak thread<br/>TTS → aplay"]
    WATCH["watchdog thread<br/>開麥 / 靜音"]
  end
  subgraph DAEMON["mind daemon（獨立行程）"]
    CONN["connection read loop<br/>_dispatch"]
    PUMP["connection pump<br/>bus → socket"]
    WORK["agent worker<br/>每 session 一個"]
    NARR["narration.run"]
  end
  LLM[("LLM / HTTP")]
  MCP[("MCP servers")]
  CAP -->|input.text · input.state<br/>turn.cancel · speech.report| CONN
  PUMP -->|turn.start/end · assistant.delta/end<br/>narration · job.report| READ
  WORK --> LLM
  WORK --> MCP
  NARR --> PUMP
```

四個執行緒共享的狀態（都在 `_session()` 建立）：

| 物件 | 意義 | 寫入者 |
| --- | --- | --- |
| `far_active` | 喇叭在播 | 播放側（`PlaybackGate`） |
| `interrupt` | 立刻切掉目前答案 | `_commit_barge_in()`；只有 `_handle_interrupt()` 清除 |
| `pause` | 試探性插話，播放器停止寫入 | 仲裁器決策 |
| `capture_active` | 一個語句正在進行 | 擷取執行緒（`input.state` 的邊緣） |
| `idle` | 沒有待播句子 | 播放側 |
| `ledger` | 每回合已播到哪裡（`speech.report` 的來源） | 播放側寫、擷取側送 |
| `arbiter` | 插話仲裁 | 擷取執行緒 |

## 2. 擷取迴圈（每 32 ms）

```mermaid
flowchart TD
  F["每一幀"] --> REP["_emit_reports()<br/>送出 speech.report"]
  REP --> SYNC["input.state 邊緣<br/>必須在任何 continue 之前"]
  SYNC --> FAR{"喇叭在響？"}
  FAR -->|否| FEED
  FAR -->|是| MODE{"barge_in 模式"}
  MODE -->|half-duplex| DROP["丟掉這一幀"] --> F
  MODE -->|aec / door / headphones| US["user_speech =<br/>殘餘或原始能量 > 門檻"]
  US --> ARB["arbiter.feed()"]
  ARB --> DEC{"決策"}
  DEC -->|pause| P1["pause.set()<br/>播放器停止寫入"]
  DEC -->|resume| P2["pause.clear()<br/>pipeline.discard()"]
  DEC -->|ready / none| GATE
  P1 --> GATE
  P2 --> GATE
  GATE{"door 模式且低於門檻？"}
  GATE -->|是| DROP2["丟掉回音尾巴"] --> F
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
- `door` 模式只把超過 `barge_in_door` 的音框送進辨識，所以**能辨識出字就代表是近端**；`burst_ms` 只是「有多少音框超過門檻」。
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

## 4. 播放執行緒

```mermaid
flowchart TD
  GET["speech.get（50 ms）"] --> TO{"取到句子？"}
  TO -->|否且 interrupt| INT["_handle_interrupt()"]
  TO -->|否| GET
  TO -->|是| CAN{"interrupt？"}
  CAN -->|是| INT
  CAN -->|否| IDLE["idle.clear()"]
  IDLE --> CAP{"使用者在講話？"}
  CAP -->|是| WAIT["等你講完<br/>每 50 ms 檢查"]
  WAIT --> WC{"放開 / interrupt / >120 s"}
  WC -->|interrupt| DROP["stop_playback()<br/>丟掉手上這句"]
  WC -->|超過 120 s| WARN["警告一次，照播"]
  WC -->|放開| BEGIN
  CAP -->|否| BEGIN["ledger.begin()"]
  WARN --> BEGIN
  BEGIN --> TTS["TTS 串流 → gate.mark<br/>→ aplay 20 ms 切片"]
  TTS --> END{"播完？"}
  END -->|是| REC["ledger.record（切點）"]
  END -->|被切| INT
```

- `_handle_interrupt()` 是唯一清除 `interrupt` 的地方：abort player → `gate.release()` → 清參考 → 清佇列 → `idle.set()` → 記切點（`speech.report{reason=barge_in}`）→ 清旗標 → 關 TTS 產生器（另開執行緒）。
- 開麥時刻 = 播放時間軸終點 + `playback_margin_ms`；`gate.tick()` 只在該邊緣回一次 `true`，並在沒有活動回合、沒有待播句子時印 `listening - your turn`。
- 被扣住的句子是區域變數，插話時 `_handle_interrupt()` 清不到它，所以等待迴圈自己丟棄它。

## 5. 核心：回合與報告

```mermaid
stateDiagram-v2
  [*] --> IDLE
  IDLE --> THINKING: input.text<br/>收養 pending_reports
  THINKING --> THINKING: tool_calls → job<br/>≤300 ms 結果回模型
  THINKING --> SUSPENDED: 工具超過門檻<br/>播 ack、turn.end(suspended)
  THINKING --> IDLE: 定稿（accepted 或回滾）
  SUSPENDED --> PENDING: 任務完成 job_finished
  PENDING --> PENDING: 使用者正在講話<br/>最多 60 s
  PENDING --> REPORT: 沒在講話 / 期限到
  PENDING --> THINKING: 下一句 input.text 到達<br/>整批併入同一回合
  REPORT --> IDLE: 定稿 → 發 job.report
```

`PENDING` 不是回合，只是 `pending_reports[session]`。相關規則：

- **收養是無條件的**：只要 `pending_reports` 非空，下一則 `input.text`（語音或文字）就整批併入該 `user` 回合。`capturing` 只決定「報告回合能不能開始」，不決定「要不要合併」。
- **等待**：合併計時器到期時若你正在講話，不排回合，等放開或 `report_hold_max_ms`（預設 60 s）到期；worker 在呼叫模型前再檢查一次，被擋下就把批次放回清單（批次已等滿上限時不再擋）。
- **回滾**（批次放回 `pending_reports`）：`suspended`、`error`、沒有任何文字的中斷、排隊中被取消、收尾途中拋錯。
- **不回滾**：`budget`、已有部分文字的中斷——模型已經看過報告區塊，重講會重複。
- **合併回合**：`kind=user`、帶 `report_ids`、不發 `job.report`、不寫 outbox；來源子句與 `report_ids` 只在實際收下批次時寫入。
- **獨立報告回合**：發 `job.report`；沒有前端連線時寫 outbox。

## 6. 一次插話的實例（2026-11-25，`door` 模式）

```mermaid
sequenceDiagram
  participant U as 使用者
  participant A as audio 前端
  participant D as daemon
  U->>A: 播放中說「我指的是加州」
  A->>A: pause（200 ms，播放器停寫）
  A->>A: 定稿；burst 384 ms < 500
  A->>A: 文字不留；1500 ms 後 resume → discard()
  A->>U: 播反問的第二句
  Note over U,A: 糾正從未到核心，聽起來像被忽略
  U->>A: 重講一次
  A->>D: input.text
  D->>D: 新回合 → 我查一下 → suspended
```

同一天稍早的另一次插話：burst 992 ms ≥ 500，成立，`turn.cancel` 與 `input.text` 都送出，新回合在 30 ms 內開始。差別只有 384 與 992 這兩個數字。

## 7. 決策點與原始碼位置

| 決策 | 位置 |
| --- | --- |
| 這一幀算不算使用者在講話 | `audio/app.py` `_session()`（EchoGate／DoorGate／vad_threshold 三選一） |
| 暫停／成立／恢復 | `audio/app.py` `BargeInArbiter.feed()` |
| 插話成立後做什麼 | `audio/app.py` `_commit_barge_in()`、`_send_input()` |
| 丟棄辨識結果 | `audio/app.py` `_session()`（`decision == "resume"` → `pipeline.discard()`） |
| 開始播一句之前等不等 | `audio/app.py` `_speak_loop()`（取句後、合成前） |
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
| 插話門檻 `barge_in_door` | **0.0365** | `calibration.toml` | 播放中要多大聲才算「你在講」 |
| 暫停 | 200 ms | `app.py` `BARGE_IN_SPEECH_MS` | 播放器停寫的時機 |
| 成立（burst 下限） | 500 ms | `app.py` `BARGE_IN_COMMIT_MS` | 插話成立的必要條件之一 |
| 恢復 | 1500 ms | `app.py` `BARGE_IN_GRACE_MS` | 誤判後多久續播 |
| 端點 | 1200 ms 安靜 + 300 ms 文字穩定 | `mind.toml` `audio.end_silence_ms` | 一般回合的結束 |
| pre-roll／tail | 500／600 ms | `mind.toml` | 定稿時前後補的樣本 |
| 播放 margin | 200 ms | `mind.toml` `audio.playback_margin_ms` | 開麥時刻 |
| watchdog／取句週期 | 50 ms | `app.py` | 開麥、插話、播放閘門的反應粒度 |
| 播放閘門上限 | 120 s | `app.py` `CAPTURE_HOLD_MAX_S` | 擷取狀態卡住時的防呆 |
| 報告合併／等待上限 | 1500／60000 ms | `mind.toml` `narration.report_coalesce_ms`、`report_hold_max_ms` | 報告要不要併入下一句 |

door 與 vad 由 `mind-audio calibrate` 寫入，機器寫的，換機器會變；其他是程式常數或 `mind.toml`。

## 9. 已知的取捨

1. **成立條件是 AND**：文字與 500 ms 都是代理指標。安靜但清楚的短句會被丟掉（第 6 節的 384 ms），而大聲的兩字雜音會切掉答案。
2. **丟棄不可逆**：`resume` 的 `pipeline.discard()` 把已辨識的文字清掉，核心從未收到那句話。
3. **door 是你平均音量的兩倍**：`burst_ms` 因此天生低估句子的實際長度；要插話得比平常大聲，這是 `OPEN-8`（AEC 對真人語句只有 1.5 dB）的後果。
4. **`half-duplex` 下播放中不收音**：這段時間你說的話完全不留；`--headphones` 或校正到 `door`／`aec` 才會聽。

改動前先確認動到的是哪一條；四條都可能讓「你講的話」與「助理聽到的話」不再一致。
