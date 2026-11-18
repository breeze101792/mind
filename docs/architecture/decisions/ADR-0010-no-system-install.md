# ADR-0010：不落地到系統

狀態：accepted · 2026-11-18

## 決策

不安裝任何東西到系統或使用者目錄。沒有 systemd unit、沒有 `systemctl`、沒有 `uv tool install`、沒有 `~/.local/bin`、沒有自動背景啟動。程式以 `uv run` 從 repo 執行，狀態放在 repo 內的 `.mind/`。

## 理由

1. 使用者明確要求：不想讓這個專案動到系統。
2. 單人本機工具的生命週期往往短於它的設定。一個 `systemctl --user enable` 留下的東西，會在半年後變成「這是什麼、能不能刪」的問題。
3. 專案內狀態讓「完全移除」等於 `rm -rf .mind`，可驗證、可備份、可用 git 檢視。
4. 自動拉起 daemon 會製造使用者不知情的行程，並引入 pid 檔、殘留 socket、雙重啟動的競態；兩個終端反而簡單。

## 否決的替代方案

| 方案 | 否決原因 |
| --- | --- |
| systemd user service | 需要 unit 檔、`systemctl` 知識、journald 查詢；與「不動系統」直接衝突 |
| `uv tool install` + console script | 寫入使用者 bin 目錄；版本升級與移除都要額外步驟 |
| CLI 自動 spawn daemon | 幽靈行程、pid 與 socket 的殘留處理、兩份程式同時跑 |
| 容器化 | 音訊裝置穿透麻煩，且引入 Docker 依賴 |

## 後果

| 失去 | 替代 |
| --- | --- |
| 開機自動啟動 | 手動開終端；需要常駐時用 tmux |
| 崩潰自動重啟 | 前景執行，錯誤直接可見 |
| 統一日誌 | `.mind/logs/mind.log` 與 stdout |
| 直接輸入 `mind` | shell alias（個人設定，不進專案） |

持久資料全部在 repo 內；socket 與 pid 放在 `$XDG_RUNTIME_DIR`（未設則 `/tmp`）。這不是例外，而是檔案性質不同：執行期檔案本來就會被系統清除，也不該被備份或版控。

附帶好處：`/run/user/<uid>/mind-<hash8>.sock` 只有三十幾 bytes，避開 UDS 的 108 bytes 路徑上限；repo 放在多深的路徑都不影響。

（初稿曾把 socket 放進 `.mind/` 並在路徑過長時退回 runtime 目錄，2026-11-18 改為一律放 runtime 目錄：少一個條件分支，也少一種殘留。）

## 相關

`operations/deploy.md`、`contracts/cli.md` §5、REQ-SYS-011
