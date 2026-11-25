# MOD-0010 `core/config.py`

**用途**：載入、驗證、提供全部設定與權限策略。
**不得做**：不執行 IO 以外的副作用；不啟動任何東西；不知道模組的存在。
**依賴方向**：最底層，只依賴標準庫與 `pydantic`。所有模組可依賴它，它不依賴任何模組。
**擁有的狀態**：解析後的 `Config` 實例（唯讀，啟動後不變）。生命週期 = 行程。
**可見性**：公開模組。

## PROVIDES

### `load`

```python
def load(path: Path | None = None) -> Config
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 讀 TOML、展開 `${VAR}`、補預設、驗證，回傳不可變設定 |
| 參數 | `path`：`None` 表示依 `--config` → `MIND_CONFIG` → `./mind.toml` → 報錯 |
| 回傳 | `Config`；失敗拋 `ConfigError(field, reason)` |
| 前條件 | 無 |
| 後條件 | 所有路徑為絕對路徑（相對路徑以設定檔所在目錄解析）；`allowed_roots` 皆存在；`ack_threshold_ms < progress_threshold_ms` |
| 副作用 | 讀檔、展開環境變數 |
| 上下文 | 僅啟動時呼叫；可阻塞（<50 ms） |

### `Config.decision_for`

```python
def decision_for(self, server: str, tool: str, args: dict) -> Decision
```

| 欄位 | 內容 |
| --- | --- |
| 用途 | 依 `[permissions.rules]` 求決策 |
| 參數 | `server`、`tool`：已命名的工具；`args`：呼叫參數 |
| 回傳 | `Decision(action: allow\|ask\|deny, rule_id: str\|None)` |
| 後條件 | 無符合規則時回 `deny`，`rule_id=None` |
| 上下文 | 純函式，無狀態，可從任何協程呼叫 |

## REQUIRES

無。

## OWNS

`Config` 全部欄位。任何模組不得在執行期修改。

## INVARIANTS

1. `1 ≤ ack_threshold_ms < progress_threshold_ms < progress_interval_ms`。
2. `permissions.default` 存在；未列出的工具必得 `deny`。
3. `allowed_commands` 為封閉集合，每個元素不含空白與 shell 元字元。
4. 所有 `allowed_roots` 為絕對路徑且 `Path.exists()` 為真。
5. `result_max_bytes ≥ 1024`。
6. `tools.inline` 的每個元素是合法 fnmatch 樣式；不符工具名格式者拒絕啟動。
7. `0 < tools.inline_timeout_ms`，且應小於 `MCPManager` 的呼叫逾時（30 s）；違反只記 warning，不拒絕啟動。
8. `websearch` 的載荷預算為 `result_max_bytes` 的 3/4；`result_max_bytes < 32768` 時記 warning（MOD-0014）。
9. `0 < subagent.timeout_ms`，且應小於 `MCPManager` 的呼叫逾時（30 s）；違反只記 warning，不拒絕啟動。預設 25000。
10. `1024 ≤ reports.max_chars ≤ 65536`；預設 4096。`max_chars` 以字元計，不是位元組。
11. `narration.report_hold_max_ms ≥ 0`；0 表示等待使用者說完時不合併（仍可因 `report_coalesce_ms` 內的下一則 `input.text` 而合併）。預設 60000（ADR-0015）。
12. `reports` 必須在 `TOP_KEYS` 與 `SECTION_KEYS` 內；新工具的權限規則（`memory.search`、`memory.show`）不在 `Config` 內判斷，由 `[permissions.rules]` 決定，`default = "deny"` 下未列出即不可見。

## ERRORS

| 碼 | 條件 | 訊息 |
| --- | --- | --- |
| `ERR-CFG-001` | 檔案不存在 | 指出搜尋過的路徑 |
| `ERR-CFG-002` | TOML 語法錯誤 | 檔名與行號 |
| `ERR-CFG-003` | 未知鍵 | 鍵的完整路徑 |
| `ERR-CFG-004` | 型別或範圍錯誤 | 鍵名、期望、實得 |
| `ERR-CFG-005` | 環境變數展開為空 | 變數名 |
| `ERR-CFG-006` | `allowed_roots` 不存在 | 路徑 |
| `ERR-CFG-007` | 規則的 `action` 非法 | 規則鍵名 |

## CONCURRENCY

啟動時單次載入；之後唯讀。可安全跨執行緒共享。

## RESOURCES

無配置；記憶體 <100 KB。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 未知鍵拒絕啟動 | 單元 | T-CFG-01 |
| 規則最後符合者勝出 | 單元 | T-CFG-02 |
| 無規則即 deny | 單元 | T-CFG-03 |
| 環境變數展開 | 單元 | T-CFG-04 |
| 門檻順序不變量 | 單元 | T-CFG-05 |
| `report_hold_max_ms` 為 0 合法、負數或型別錯誤拒絕啟動 | 單元 | T-CFG-10 |
