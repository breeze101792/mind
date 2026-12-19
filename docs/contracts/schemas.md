# 訊息與設定 schema

狀態：draft · 更新：2026-12-02（ADR-0023：`[audio]` 與平台後端）· 傳輸細節見 `protocols.md`

所有訊息為單行 JSON。必填欄位缺漏或型別錯誤即回 `error`（`code = "bad_request"`）。未列出的欄位一律忽略，以保留向前相容。

## 1. 前端 → daemon

### `hello`

```json
{"type":"hello","protocol":1,"client":"cli","frontend":"cli","session_id":null,"mode":"interactive"}
```

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `protocol` | int | 目前為 1 |
| `frontend` | string | `cli` / `voice`；決定權限逾時與輸出模式 |
| `session_id` | string? | null 表示新建 |
| `mode` | string | P1 只接受 `interactive`；其他值一律回 `hello.reject`（不提供觀察者模式） |

### `input.text`

```json
{"type":"input.text","id":"c-01","text":"幫我看一下 /tmp 有什麼","source":"cli"}
```

### `input.state`

```json
{"type":"input.state","capturing":true}
```

宣告這個 session 的使用者是否正在說話（正在擷取一個語句）。只有語音前端會送；`cli` 從不送，核心視為 `false`。

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `capturing` | bool | `true`＝已開始擷取、尚未定稿；`false`＝沒有進行中的語句 |

- 只送**邊緣**：`false → true` 與 `true → false` 各一次；重複值忽略。開場不必送 `false`。
- 不帶 `id`，不回 `ack`；欄位缺漏或非 bool 回 `error{code:"bad_request"}`。
- 狀態屬於連線綁定的 `session_id`。`session.new` 之後回到 `false`。
- **順序**：`input.text`（若有）必先於對應的 `capturing=false`。同連線內 NDJSON 保序，因此核心處理 `input.text` 時一定還看到 `capturing=true`，可以安全地把待回報的任務併入該回合。
- 核心不得假設它一定會來：連線中斷即視為 `false`；超過 `narration.report_hold_max_ms` 未見 `false` 也視為釋放（ADR-0015）。

### `permission.answer`

```json
{"type":"permission.answer","id":"c-02","request_id":"01JEX...","decision":"allow"}
```

`decision` 為 `allow` / `deny`。其他字串一律視為 `deny`。

### `turn.cancel`

```json
{"type":"turn.cancel","id":"c-03","turn_id":"01JEX..."}
```

取消進行中的回合一：關閉 LLM 串流；已開始的工具呼叫依 `job` 規則處理（見 `modules/agent-loop.md` 與 `modules/jobs.md`）。純控制訊息，不帶播放位置。

### `speech.report`

```json
{"type":"speech.report","id":"c-07","turn_id":"01JEX...","heard_chars":312,"reason":"barge_in"}
```

回報某回合的播放結果。這是前端唯一能提供、核心無法自行觀測的事實（ADR-0012）。

| 欄位 | 型別 | 說明 |
| --- | --- | --- |
| `turn_id` | string | 被播放的回合；必須是該 session 既有的 assistant 回合 |
| `heard_chars` | int | ≥0；該回合 `display_text` 中**已播完**的字元數。計入條件是句子的預計播完時刻已過，不是它已寫入播放器 |
| `reason` | string | `barge_in` / `truncated` / `complete`；其他值視為 `complete` |

- 允許在 `turn.end` 之後送達：播放本來就晚於回合收尾。
- 同一 `turn_id` 只採第一筆；之後的重複回報忽略（插話連發時切點不得往回跳）。
- `heard_chars > len(display_text)` 即夾到長度上限，並記 warning。
- 只影響下一回合的 context 與 `playback` 記錄，不改寫既有的 assistant 記錄（REQ-CONV-005）。

### `job.cancel`

```json
{"type":"job.cancel","id":"c-04","job_id":"01JEX..."}
```

### `session.new` / `session.resume`

```json
{"type":"session.resume","id":"c-05","session_id":"01JEX..."}
```

### `ping`

```json
{"type":"ping","id":"c-06"}
```

## 2. daemon → 前端

### 連線與狀態

| `type` | 用途 | 主要欄位 |
| --- | --- | --- |
| `hello.ok` | 握手成功 | `protocol`、`version`、`session_id`、`servers[]`、`tool_count` |
| `hello.reject` | 版本或模式不符 | `code`、`message` |
| `pong` | 心跳回應 | `id` |
| `ack` | 請求受理（`input.text` 回 `turn_id`） | `id`、`turn_id`／`accepted` |
| `frontend.state` | 前端連線數變化 | `connected`（int） |
| `notice` | 非回合的系統訊息（啟動自檢、待回報事項） | `level`（`info`/`warn`）、`text` |
| `error` | 請求層錯誤 | `code`、`message`、`retryable`、`ref`（對應請求 `id`） |

### 回合

| `type` | 用途 | 主要欄位 |
| --- | --- | --- |
| `turn.start` | 回合開始 | `turn_id`、`session_id`、`seq` |
| `assistant.delta` | 文字增量 | `turn_id`、`text` |
| `assistant.end` | 回合結束 | `turn_id`、`kind`（`user`/`report`）、`display_text`、`spoken_text`、`interrupted`、`spoken_chars` |
| `turn.end` | 回合收尾（含工具摘要） | `turn_id`、`reason`（`complete`/`interrupted`/`error`/`budget`/`suspended`）、`tool_calls`、`duration_ms` |

`assistant.delta` 是**顯示**串流；`spoken_text` 在 `assistant.end` 一次給定，前端不得自行推導。

### 工具與權限

| `type` | 用途 | 主要欄位 |
| --- | --- | --- |
| `tool.call` | 即將呼叫工具 | `turn_id`、`call_id`、`server`、`tool`、`args`、`decision` |
| `tool.result` | 工具回傳 | `call_id`、`ok`、`bytes`、`summary`、`duration_ms` |
| `permission.request` | 需要使用者決定（帶 `session_id`，只送該 session） | `request_id`、`call_id`、`server`、`tool`、`args`、`expires_at` |
| `permission.resolved` | 決定已產生 | `request_id`、`decision`、`source`（`rule`/`user`/`timeout`/`cancelled`） |

### 任務與播報

| `type` | 用途 | 主要欄位 |
| --- | --- | --- |
| `job.update` | 任務狀態變化 | `job_id`、`title`、`state`、`elapsed_ms`、`steps_used` |
| `narration` | 實際講出的播報句 | `job_id`（可 null）、`turn_id`、`kind`（`ack`/`progress`）、`text` |
| `job.report` | 任務結果報告（新回合一） | `job_ids`（array）、`turn_id`、`text` |

`job_ids` 為陣列：`report_coalesce_ms` 內完成的多個任務合併成一則報告，此時一則報告涵蓋多個 `job_id`（由 `agent` 執行合併，見 `modules/agent-loop.md`）。

`narration` 與 `job.report` 分開，是因為前者是模板產生、不經模型；後者是真正的模型回合，有自己的 `turn_id` 與記憶紀錄。

**合併路徑沒有 `job.report`。** 任務在使用者說話期間完成時，結果併入下一個 `user` 回合（ADR-0015）：該回合的事件只有 `turn.start`／`assistant.delta`／`assistant.end`／`turn.end`，`assistant.end.display_text` 同時含答案與結果。消費者不得以 `job.report` 的出現次數推斷任務數，也不得在合併回合另外期待一個報告事件。

### 語音（P2，先定義不實作）

| `type` | 用途 | 主要欄位 |
| --- | --- | --- |
| `audio.state` | 麥克風／播放狀態 | `state`（`idle`/`listening`/`thinking`/`speaking`） |
| `asr.partial` | 部分辨識結果，僅顯示 | `text`、`stability` |
| `asr.final` | 定稿，觸發回合 | `text`、`confidence` |

`audio.state`、`asr.partial`、`asr.final` 目前**沒有 producer**：語音前端直接把定稿文字以 `input.text` 送入，partials 只在本機顯示（`modules/audio-pipeline.md` 的實作狀態）。這三個型別保留給後續實作，不得假設它們已在傳輸中。

反方向上唯一實作的語音訊息是 `input.state`（§1）：它描述「使用者是否正在說話」，不是完整的音訊狀態機，因此不由 `audio.state` 取代。前端仍然自行決定何時開麥、何時播放；核心只拿到一個布林值。

## 3. 設定檔 `./mind.toml`

```toml
schema_version = 1

[daemon]
socket_path = ""                 # 空字串 = $XDG_RUNTIME_DIR/mind-<hash8>.sock
log_level = "info"
data_dir = ""                    # 空字串 = .mind（相對設定檔所在目錄）

[llm]
provider = "ollama"
model = "deepseek-v4.1-flash:cloud"
base_url = "http://127.0.0.1:11434"
first_token_budget_ms = 1000
request_timeout_ms = 120000
context_budget_tokens = 24000
completion_reserve_tokens = 1024  # 留給答案的視窗；prompt 預算 = 前者 − 此值

[context]
enabled = true
compress_at = 0.80                # 估算 ≥ 這個比例就排一次背景壓縮（ADR-0022）
resume_below = 0.65               # 壓縮目標；取「剛好低於」的最短前綴（不壓過頭）
min_recent_turns = 8              # 原句保留區：4 個來回，永不進摘要，安全網也不丟
min_compress_turns = 4            # 保留區之外少於這個回合數就不壓
max_compress_tokens = 12000       # 一次送進摘要的原文上限（漸進壓縮）
summary_max_tokens = 600          # 摘要本體的輸出上限
summary_timeout_ms = 30000        # 一次壓縮的總截止時間
compress_first_token_ms = 20000   # 壓縮的 prefill 上限；須 < summary_timeout_ms
fidelity_min = 0.80               # 摘要保真下限，未達即作廢
memory_ops_max = 1                # 每次壓縮最多新增幾則永久記憶
max_attempts_per_span = 3         # 同一 start_seq 失敗幾次就放棄
max_span_bytes = 2097152          # 原文讀取的防呆上限（2 MiB）

[narration]
ack_threshold_ms = 800
progress_threshold_ms = 20000
progress_interval_ms = 60000
report_coalesce_ms = 1500
report_hold_max_ms = 60000      # 等待使用者講完以合併結果的上限；到期改排獨立報告回合

[permissions]
default = "deny"
timeout_text_ms = 120000
timeout_voice_ms = 10000
reask_max_per_turn = 1

[tools]
result_max_bytes = 32768
retry_max = 2
denial_max_per_turn = 2
max_tool_rounds = 8
inline = []                      # fnmatch 樣式；符合者不掛起回合（MOD-0003）
inline_timeout_ms = 25000        # inline 工具的等待上限，須 < MCP 呼叫逾時

[memory]
permanent_budget_tokens = 2000
retrieval_top_k = 8
retrieval_max_bytes = 16384
session_retention_days = 0

[subagent]
max_steps = 20
timeout_ms = 25000               # 須 < MCP 呼叫逾時（30 s），子代理才回得出部分摘要
token_budget = 100000

[reports]
max_chars = 4096                 # 報告回合可見的摘要上限；也約束 JobResult.summary（MOD-0005）

[audio]                          # P2；完整鍵集見 mind.toml.example（同一份契約）
enabled = false
player = "auto"                  # auto | miniaudio | alsa（ADR-0023）
input_device = ""                # 平台選擇子；空 = 系統預設
output_device = ""               # Linux：ALSA 裝置名；macOS：miniaudio device_id
sample_rate = 16000
frame_ms = 32
aec = true
aec_delay_ms = 0                 # 由 calibrate 第 2 步寫入
playback_margin_ms = 200
speech_queue_max = 8
trigger = "continuous"           # continuous | ptt
voice_policy = "zh"              # zh | auto_turn（ADR-0020）
tts_engine = "edge"              # edge | kokoro | gpt_sovits | qwen3_tts
asr_engine = "sherpa"            # sherpa | qwen3
asr_max_utterance_s = 30         # offline engine only
tts_timeout_ms = 15000

# `mind.toml.example` 必須同步此區塊：未知鍵視為錯誤，缺區塊則用預設值。

[permissions.rules]
"memory.write_memory" = "allow"
"memory.write_note" = "allow"
"memory.search" = "allow"
"memory.show" = "allow"

[mcp.servers.shell]
transport = "stdio"
command = "${MIND_PYTHON}"        # 由 daemon 以 sys.executable 解析；不寫死 "python"
args = ["-m", "mind.toolshell"]
allowed_commands = ["ls", "cat", "grep", "find"]
allowed_roots = ["/tmp", "${HOME}/projects"]

[mcp.servers.web]                # 端點只存在於不進版控的 mind.toml（MOD-0014）
transport = "stdio"
command = "${MIND_PYTHON}"
args = ["-m", "mind.websearch", "--searxng-url", "<endpoint>"]

[mcp.servers.notes]
transport = "http"
url = "http://127.0.0.1:8765/mcp"
default_decision = "ask"

[voice]                          # P2 才讀取
enabled = false
quiet_hours = ["23:00-08:00"]    # 由 narration 讀取（不只語音使用）
```

規則：

- 未知的鍵視為錯誤並拒絕啟動，指出鍵名；缺少的鍵補預設值。
- `${VAR}` 展開環境變數；展開後為空即視為設定錯誤。
- `allowed_roots` 必須是絕對路徑且存在，否則拒絕啟動。
- 權限規則在 `[permissions.rules]` 下以 `"<server>.<tool>"` 為鍵，值為 `allow`/`ask`/`deny`，可選 `arg_match` 做參數比對；最後符合者勝出。
- `[context]`：`0 < resume_below < compress_at <= 1`；`compress_first_token_ms < summary_timeout_ms`；`0 <= fidelity_min <= 1`；`memory_ops_max >= 0`；`min_compress_turns >= 1`；`max_compress_tokens > 0`。違反 → `ERR-CFG-004`，訊息含完整鍵名。
- **壓縮不新增任何 bus 事件、前端訊息或 MCP 工具。** 它只產生 session 的 `summary` 記錄（`architecture/data-model.md`），所以事件 schema 不變；`save_summary` 工具只存在於壓縮請求內，不進 gateway 的工具清單。
- `[audio] player` 只能是 `auto`／`miniaudio`／`alsa`。指名本平台沒有的後端 → `ERR-CFG-004`，不得靜默回退（ADR-0023）。`auto` 在 Linux 解析為 `alsa`、macOS 解析為 `miniaudio`。
- `[audio] input_device`／`output_device` 是**平台選擇子**，不是統一名稱：Linux 是 ALSA 裝置名，macOS 是 miniaudio 的 `device_id`；空字串一律代表系統預設。`mind-audio devices` 列出目前後端看得到的裝置（`contracts/cli.md`）。
- `gpt_sovits` 引擎只透過 `gpt_sovits_url` 呼叫外部服務，因此**不受平台限制**：macOS 可以指向另一台機器。`./setup.sh` 不在 macOS 上安裝它（上游只有 CUDA 與 CPU 建置，ADR-0023）。

## 4. 事件不變量

1. `turn.start` 與 `assistant.end` 必定成對，且 `turn_id` 相同。
2. `tool.call` 必有對應 `tool.result`（失敗亦然），`call_id` 相同。
3. `permission.request` 必有對應 `permission.resolved`，即使逾時。
4. `job.update` 的 `state` 只能前進：`queued → running → {done,failed,cancelled}`；`waiting_permission` 可由 `running` 進入並回到 `running`。
5. 每個未被 `wait()` 認領的 `job_id` 恰好被回報一次：一則 `job.report` 的 `job_ids`，或一則合併了它的回合（該回合發 `assistant.end` 而非 `job.report`，其 assistant 記錄帶 `report_ids`，ADR-0015）。
6. 任何 `narration` 都必須同時出現在該回合的 `spoken_text` 中；反之不成立（最終答案不必是 narration）。
7. `turn.end.reason` 必為五者之一，且 `interrupted` 僅在 `turn.cancel` 或插話後出現。
8. 所有 `permission.*` 事件帶 `session_id`，只送給綁定該 session 的連線；重連後仍可回答。
9. 每個 `turn_id` 至多一筆 `speech.report` 被採納；被採納者必有對應的 assistant 記錄。
10. `speech.report` 可在 `turn.end` 之後送達，且不改變該回合一開始寫定的 `spoken_text`。
