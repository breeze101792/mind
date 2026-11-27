# MOD-0004 `core/narration.py`

**用途**：決定什麼時候該出聲，把已定稿的句子以單一順序送出，並在沒有前端時保管結果（outbox）。
**不得做**：不生成內容；不判斷工具是否該執行；不改寫句子語意；不知道音訊裝置。
**依賴方向**：`config`、`bus`、`memory`（outbox 持久化）。被 `agent`、`jobs` 依賴。
**擁有的狀態**：待播佇列、每回合計時器、去重視窗、outbox。生命週期 = 行程（outbox 永久）。
**可見性**：公開模組。

## 兩個分開的責任

- **政策**：何時該有確認語、進度語。有狀態、有計時器。
- **佇列**：只收已定稿的句子，依優先序送出。笨，不做決策。

若佇列也做決策，回合與任務兩個寫入者會對「現在該不該講」產生競爭。

## PROVIDES

### `acknowledge`

```python
def acknowledge(self, *, turn_id: str, job_id: str, template_key: str, session_id: str) -> None
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 在 `agent` 判定任務超出門檻、且本回合尚未產生顯示文字時，送出一句確認語 |
| 前條件 | 該（`turn_id`，`job_id`）未曾 acknowledge；呼叫者已確認本回合尚未產生顯示文字（ADR-0018） |
| 後條件 | 恰好一句 `ack` 入佇列；`spoken_for(turn_id)` 之後包含它 |
| 副作用 | 發 `narration` 事件 |

注意：**門檻不由 narration 計時**。`agent` 用 `jobs.wait(job_id, ack_threshold_ms)` 等；逾時才呼叫 `acknowledge`。這樣「`ack_threshold_ms`」量的是任務實際時長，不是決策時間。

**守門也在 `agent`（ADR-0018）。** `narration` 看不到模型的串流文字，所以由 `agent` 在呼叫前檢查 `"".join(context.display).strip()`：本回合已經有顯示文字就**不呼叫** `acknowledge`。模型自己講了「我幫你查一下」，確認語就是重複；那一句已經在 `display_text` 裡，`narration_text` 為空，`spoken_text` 仍是 `narration_text + display_text`。

去重只作用在 `progress`。`ack` 屬於一組（`turn_id`，`job_id`），跨回合用同一句模板是正常的：使用者連續兩次要求查資料，就該聽到兩次「我查一下。」。若把 `ack` 也丟進去重視窗，第二次查詢會完全沒有聲音，`spoken_text` 也是空的。

### `progress`

```python
def progress(self, *, job_id: str, elapsed_ms: int, session_id: str) -> None
```

由 `jobs` 的 `progress()` 回呼呼叫；`elapsed_ms` 由 `jobs` 依任務開始時間計算。內部仍檢查 `progress_threshold_ms` 與 `progress_interval_ms`，以**上一次實際送出**時間起算。

### `close_turn`

```python
async def close_turn(self, turn_id: str) -> str
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 封住一個回合的 `spoken_text` |
| 後條件 | 先**依序送出**該回合仍在佇列中未送出的句子（不丟棄），再取消計時器並封閉入口；之後任何 `enqueue` 帶此 `turn_id` 都被丟棄；回傳最終字串（依實際送出順序串接） |
| 計時 | <50 ms；最差需等一個正在送出的句子完成 |
| 呼叫者 | `agent` 在寫入 session **之前**必須呼叫 |

若 `close_turn` 直接丟棄未送出的句子，`acknowledge()` 之後緊接的 `close_turn()` 會吞掉確認語——使用者什麼都沒聽到，`spoken_text` 也是空的。

### `close_job`

```python
async def close_job(self, job_id: str) -> None
```

由 `jobs` 在任務進終態時呼叫，封住該任務的進度播報；之後的 `progress` 為 no-op。若缺少這個呼叫，進度句會在回合關閉後繼續產生，成為任何 `spoken_text` 都不包含的孤兒句子（違反 INV-2）。

### `deliver_later`

```python
def deliver_later(self, *, job_ids: list[str], text: str) -> str
```

把報告寫入 outbox（`outbox/<id>.json`），回傳 id。呼叫者是 `agent` 的 report 回合收尾（步驟 8）：無前端連線或 `quiet_hours` 時使用。`ack`／`progress` 永遠不進 outbox。

### `pending_report`

```python
def pending_report(self) -> list[OutboxItem]
def mark_reported(self, ids: list[str]) -> None
```

供 daemon 啟動時發 `notice`。

### `async run`

唯一的消費者：取句 → 去重 → 發事件 → 若 `speakable` 交給音訊層（P2）→ 等播放結束（P2）。

## REQUIRES

- `config`：`ack_threshold_ms`、`progress_*`、`quiet_hours`
- `memory`：outbox 的持久化（同一個 append-only 寫入器）
- `bus.publish()`

## OWNS

佇列、每回合計時器、去重視窗（最近 5 句）、outbox 索引。

## 播報規則（可驗證）

| 情境 | 行為 |
| --- | --- |
| 任務 < `ack_threshold_ms` 完成 | `agent` 不呼叫 `acknowledge`；零確認語 |
| 任務 ≥ 門檻，本回合尚未產生顯示文字 | 恰好一句 `ack` |
| 任務 ≥ 門檻，本回合已產生顯示文字 | 零句 `ack`（ADR-0018）：模型已經預告，再播就是重複 |
| 執行中未達進度門檻 | 靜默 |
| `progress_threshold_ms` 到 | 一句 `progress`，之後每 `progress_interval_ms` 最多一句 |
| 任務完成 | `report` 回合（模型措辭），或在使用者說話時併入下一則回覆（ADR-0015）；合併由 `agent` 負責，不在本模組 |
| 使用者正在說話（P2） | `ack`／`progress` 由前端的播放閘門排隊，核心照常送出句子；任務報告**不**排隊，延後到使用者下一次發話併入該回合（ADR-0015） |
| `quiet_hours` | 只對**任務報告**入 outbox；`ack`、`progress` 直接丟棄（不入 outbox，避免無限成長） |
| `/quiet on` | 只影響顯示，不入 outbox（使用者就在螢幕前） |
| 連續 `progress` 近似重複（相似度 ≥ 0.9） | 丟棄後者；`ack`／`report` 不受此限，跨回合重複也要出聲 |

模板（中文句子，可由設定覆寫）：

| `template_key` | `ack` |
| --- | --- |
| `read` | 我看一下。 |
| `search` | 我查一下。 |
| `run` | 我跑一下這個。 |
| `analyze` | 我整理一下。 |
| `progress` | 還在處理，快好了。 |

## INVARIANTS

1. 同一（`turn_id`，`job_id`）最多一句 `ack`。
2. 任一 `narration` 事件必同時出現在該回合的 `spoken_text` 中（`contracts/schemas.md` §4.6）。
3. 佇列輸出順序由 `priority` 再依抵達順序；同優先序不得重排。
4. `close_turn()` 之後，該 `turn_id` 不再產生任何句子。
5. `close_turn()` 先送出該回合已入佇列的句子，之後才封閉；封閉後不得再產生任何句子。
6. outbox 只收任務報告，不收 `ack`／`progress`。

## ERRORS

| 碼 | 條件 | 行為 |
| --- | --- | --- |
| `ERR-NAR-001` | 佇列滿（256 句） | 丟最低優先序者；記 warn |
| `ERR-NAR-002` | 音訊層未就緒（P2） | 只發事件、不發聲；記 info 一次 |
| `ERR-NAR-003` | outbox 寫入失敗 | 記 error，報告仍寫入 session（不遺失） |

## CONCURRENCY

- 政策方法在事件迴圈呼叫；`close_turn` 為 `async`，需等進行中的送出完成。
- 單一消費協程，不得多個（順序保證）。
- `close_turn` 與消費協程共用同一把 `asyncio.Lock`（唯一需要鎖的地方）。

## RESOURCES

佇列上限 256 句；每句 <2 KB；outbox 每筆 <4 KB。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 門檻前完成零確認語 | 整合（FakeClock） | T-NAR-01 |
| 門檻後恰好一句 | 整合 | T-NAR-02 |
| 90 秒任務 ≤3 句 | 單元 | T-NAR-03 |
| 同優先序不重排 | 單元 | T-NAR-04 |
| 近似的 `progress` 被丟棄 | 單元 | T-NAR-05 |
| 跨回合重複的 `ack` 仍出聲 | 單元 | T-NAR-13 |
| `close_turn` 後不再產生句子 | 單元（延遲計時器） | T-NAR-06 |
| 合併報告 | 整合 | T-NAR-07 |
| quiet hours 只入報告 | 單元 | T-NAR-08 |
| 使用者說話時不開播，結果併入下一則回覆 | 整合 ＋ 實機 | T-NAR-09、T-AGT-32、T-AGT-33 |
