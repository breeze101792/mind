# CLI 介面

狀態：draft · 更新：2026-11-18 · 事件來源見 `schemas.md`

CLI 是一個前端：它把使用者輸入送給 daemon，把事件畫在終端。它不含任何業務邏輯，換掉它不影響助理行為。

## 1. 命令

```
mind [--config PATH] [--json] [--session ID | --new]
mind daemon [--config PATH]
mind status
mind sessions [--limit N]
mind memory search QUERY [--limit N]
mind memory show ID
mind memory forget ID
mind tools [--server NAME]
mind version
```

| 命令 | 行為 | 結束條件 |
| --- | --- | --- |
| `mind` | 連上 daemon（未啟動則先啟動），進入互動模式 | 使用者輸入 `/exit` 或 EOF |
| `mind daemon` | 前景執行 daemon（唯一模式，不 detach、不自動啟動） | 收到 SIGINT/SIGTERM |
| `mind status` | 印出 daemon pid、socket 路徑、模型、server 數、工具數 | 立即 |
| `mind sessions` | 列出 session：id、時間、首句、訊息數 | 立即 |
| `mind memory search` | 走檢索介面，印出命中的 id 與片段 | 立即 |
| `mind memory show ID` | 印出一則永久記憶全文（含 `reason` 與來源） | 立即 |
| `mind memory forget ID` | 刪除單則；需二次確認 | 立即 |
| `mind tools` | 列出已掛載工具與其權限決策 | 立即 |

## 2. 互動模式

- 一般輸入即一個回合，Enter 送出。
- `Ctrl-C` 一次：取消目前回合（送 `turn.cancel`）；連按兩次：離開。
- `/` 開頭為前端指令，不送給模型：

| 指令 | 作用 |
| --- | --- |
| `/exit`、`/quit` | 離開 |
| `/new` | 開新 session |
| `/jobs` | 列出任務與狀態 |
| `/cancel <job_id>` | 取消任務 |
| `/tools` | 列出工具 |
| `/whoami` | 印出 session id、模型、token 累計、費用估計 |
| `/quiet on\|off` | 暫時靜音播報（只顯示不講） |
| `/memory why <id>` | 顯示該則記憶的寫入理由與來源 session |

## 3. 輸出模式

**人類模式（預設）**

```
you › 幫我看一下 /tmp 有什麼
·  ls /tmp                      ← 工具呼叫，灰色，不進入 spoken_text
   (12 files)
mind › 我查一下                  ← narration（kind=ack）
mind › /tmp 下有 12 個檔案…
```

- 工具事件以 `·` 開頭、淡色，永遠顯示在畫面上但不算「講出來的話」。
- 播報以 `mind ›` 顯示，與最終答案同樣前綴；使用者不需要分辨兩者。
- 任務狀態以單行覆寫顯示：`job 01JEX · 查 /tmp · 4.2s`。

**JSON 模式（`--json`）**

每收到一則事件就原樣輸出一行 JSON。用途：測試、腳本、之後的網頁前端取樣。此模式下不得有任何人類訊息混入 stdout；診斷訊息走 stderr。

## 4. 結束碼

| 碼 | 意義 |
| --- | --- |
| 0 | 正常結束 |
| 1 | 執行期錯誤（回合失敗且無結果） |
| 2 | 用法錯誤 |
| 3 | 連不上 daemon，且無法啟動 |
| 4 | 設定不合法（daemon 回報的欄位寫入 stderr） |
| 5 | 協議版本不符 |

## 5. 啟動行為

`mind` 不啟動 daemon。socket 不存在或連不上時，印出：

```
daemon is not running. start it in another terminal:
  uv run mind daemon
```

並以結束碼 3 結束，附上 `.mind/logs/mind.log` 最後 20 行（若有）。

理由：自動背景啟動會留下使用者不知道存在與否的行程，還要處理 pid 檔、殘留 socket、兩份程式同時啟動的競態。兩個終端是刻意的選擇，見 `operations/deploy.md` §9。

## 6. 不做

- 不做多視窗、分割畫面、滑鼠操作。
- 不做輸入歷史以外的狀態保存（歷史寫 `.mind/cli_history`）。
- 不自行判斷權限：`ask` 一律交給使用者，CLI 不記憶先前的決定。
