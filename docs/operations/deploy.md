# 佈署與運維

狀態：draft · 更新：2026-11-28（ADR-0022：模型視窗前提）

單機、單使用者。**不安裝到系統**：沒有 systemd unit、沒有全域指令、沒有 `~/.local/bin`、沒有背景常駐管理。要留的資料全部在 repo 內的 `.mind/`，刪掉它就完全消失；只有 socket 與 pid 這類執行期檔案放在 runtime 目錄。

## 1. 啟動（兩個終端）

```bash
# 終端 A：daemon，前景執行，Ctrl-C 停止
./start.sh daemon

# 終端 B：CLI
./start.sh chat
```

就是這樣。沒有 `--foreground` 旗標（它永遠是前景），沒有自動拉起，沒有安裝步驟。要換掉跑著的 daemon 用 `./start.sh daemon --restart`，只停用 `./start.sh daemon --stop`；兩者都只操作 socket 旁的 pid 檔，不會留下背景行程。

`start.sh` 只是薄包裝：它用這臺機器自己的 `.venv_<host>`（第一次執行會先建立），把多餘的參數原樣接在目標後面。等價的底層指令是 `mind daemon` 與 `mind`；需要 `uv` 時用 `scripts/venv.sh run …`。

CLI 連不上 daemon 時：

```
daemon is not running. start it in another terminal: uv run mind daemon
```

結束碼 3。**不做自動背景啟動**：那會留下一個你不知道存在與否的行程，而且要處理 pid 檔、殘留 socket、兩份程式同時啟動的競態。

需要「關掉終端也要繼續跑」時，用 `tmux` 或 `screen`，那是使用者的工具選擇，不是本專案要管理的東西。

### 模型視窗必須 ≥ 預算

`llm.context_budget_tokens` 是**客戶端**上限（預設 24000），不是伺服器的視窗。payload 不含 `num_ctx`，所以實際窗口由 Ollama 端決定；本機模型的 Modelfile 若沒設，Ollama 會用它的預設值（通常 4096），prompt 會在伺服器端被截斷，而我們只會看到一個偏低的 `prompt_tokens`。

啟動時 daemon 會印一則 warning（`ERR-LLM-005`）指出這件事，條件是實測的 `prompt_tokens` 明顯低於估算。看到它就把伺服器設好再重啟：

```bash
# 方法一：Modelfile（跟著模型走）
PARAMETER num_ctx 32768
# 方法二：Ollama 的預設（跟著伺服器走）
export OLLAMA_CONTEXT_LENGTH=32768
```

雲端模型（例如 `deepseek-v4.1-flash:cloud`）由遠端決定窗口，實測 12,038 tokens 的 prompt 可完整接受；換成本地模型時必須重驗。

## 2. 檔案位置

分兩類。**要留的**放 repo 內 `.mind/`；**執行期才有意義的**放 runtime 目錄，不放進 `.mind/`。

| 類別 | 用途 | 路徑 | 備份 |
| --- | --- | --- | --- |
| 資料 | 設定 | `./mind.toml` | 要 |
| 資料 | session、記憶、筆記、索引、任務 journal、outbox、稽核、log、指令歷史 | `./.mind/` | 要 |
| 執行期 | socket | `$XDG_RUNTIME_DIR/mind-<hash8>.sock`（未設則 `/tmp/mind-<uid>-<hash8>.sock`） | 不要 |
| 執行期 | pid | 同目錄，`.pid` 後綴 | 不要 |

`.gitignore` 必須含 `.mind/`。

`data_dir` 可指向外部路徑（例如外接碟）；此時該目錄需先存在且可寫，否則拒絕啟動。

## 3. 執行期檔案

socket 與 pid 放在 `$XDG_RUNTIME_DIR`，理由不只是整潔：Unix domain socket 路徑上限約 108 bytes，`/run/user/1000/mind-1a2b3c4d.sock` 只有 30 幾 bytes，而 repo 放深一點就會撞上限。放在 runtime 目錄順便解決這個問題。

規則：

1. 檔名帶 `<hash8>`（`mind.toml` 絕對路徑的 SHA-256 前 8 碼），同機多個 repo 不會互撞。
2. 正常關閉時刪除 socket 與 pid。
3. 被強制終止時會殘留。下次啟動先嘗試連線：連得上代表另一個 daemon 在跑，拒絕啟動；連不上即視為殘留，覆寫。不因為殘留檔而拒絕啟動。
4. `/run/user/<uid>` 在登出時由系統清除，`/tmp` 在開機時清除，殘留不會累積。
5. 若使用者在意，可在 `mind.toml` 用 `socket_path` 指定別的位置。

## 4. 啟動與關閉順序

啟動（任何一步失敗即結束並指出原因）：

1. 讀 `mind.toml`、驗證、展開路徑。
2. 開 `.mind/`、必要時建目錄、開索引（必要時重建）。
3. 載入永久記憶，檢查 schema 版本。
4. 啟動 MCP servers，`tools/list` 取完，建命名空間。
5. 建 socket、寫 pid 檔。
6. 掃 job journal，標記 `orphaned` 並準備合併回報。
7. 發 `notice`：server 數、工具數、失敗項、待回報事項。

關閉（Ctrl-C 或 SIGTERM）：

1. 停止接受新連線。
2. 取消進行中回合。
3. 取消任務，等最多 5 s。
4. 排空播報佇列並把已定稿句子寫入 session。
5. flush session 與索引。
6. 取消進行中的 MCP 呼叫，關閉子行程。
7. 刪 socket 與 pid 檔。

## 5. 升級

```bash
git pull
uv sync
./start.sh daemon --restart      # 終端 B 的 CLI 重連即可
```

資料 schema 只向前升級，升級前備份受影響檔案為 `<name>.v<n>.bak`。索引版本不符直接重建。遇到未知的永久記憶版本則拒絕啟動並指出檔案。

## 6. 備份與還原

```bash
cp -a .mind .mind.bak
```

還原：停 daemon、覆蓋 `.mind/`、刪 `index.db`（讓它重建）、啟動。永久記憶與筆記是可讀的 markdown，可直接用 git 版控 `.mind/memory/` 與 `.mind/notes/`（若你想要歷史）。

## 7. 診斷

| 症狀 | 先看 |
| --- | --- |
| `mind` 結束碼 3 | 終端 A 是否還開著；`$XDG_RUNTIME_DIR/mind-*.sock` 是否殘留（殘留不阻擋啟動） |
| 工具全部缺失 | `uv run mind tools`；MCP server 啟動時的 stderr 會出現在終端 A |
| 助理把自己的話當成使用者的話 | `mind-audio session --debug`：看該 utterance 的 `playback_active`；為 `true` 就是自己聽到自己，把 `.mind/calibration.toml` 的 `barge_in` 改回 `"half-duplex"` |
| 網頁工具存在但模型不用 | 檢查 `[permissions.rules]` 的 `"web.search"`／`"web.fetch"`：沒有 `allow` 規則時工具不會出現在模型的工具清單（預設 `deny`） |
| 回應變慢 | `.mind/logs/mind.log` 的 `first_token_ms` |
| 記憶檢索不到 | `.mind/index.db` 是否存在；刪掉它重啟會重建 |
| 權限一直 deny | `[permissions.rules]` 順序；`mind tools` 顯示的決策 |
| 啟動說 `data_dir` 不可寫 | 該路徑不存在或權限不足；建立目錄或改回 `.mind` |

## 8. 解除安裝

```bash
rm -rf .mind mind.toml
```

沒有其他殘留。`uv` 的套件快取是工具鏈的事，不在本專案範圍。

## 9. 沒有 systemd 的代價

| 失去 | 影響 | 替代 |
| --- | --- | --- |
| 開機自動啟動 | 每次要手動開終端 | 需要時自己包一層，不在專案內 |
| 崩潰自動重啟 | daemon 死掉要手動再開 | 前景執行時錯誤直接看得見，反而好查 |
| 統一日誌 | 要自己看 `.mind/logs/mind.log` | 前景模式同時輸出到 stdout |
| 以 `mind` 直接呼叫 | 每次要 `./start.sh chat` | 可加 shell alias，屬個人設定 |

這個取捨是刻意的：本專案的使用者是唯一使用者，也是最可能想隨時把整個東西刪掉的人。
