# MOD-0012 `toolshell/`

**用途**：本專案自己擁有的 MCP server，提供唯讀檔案系統工具。它是 daemon 的子行程，與其他外部 MCP server 地位相同。
**不得做**：不寫入、不刪除、不執行任意程式；不經 shell；不解析 glob 以外的模式；不跟隨離開允許根目錄的 symlink。
**依賴方向**：只依賴標準庫與 `mcp`。不被任何核心模組 import（它是一個獨立行程，經 stdio 通訊）。
**擁有的狀態**：允許根目錄清單（啟動參數）。生命週期 = 子行程。
**可見性**：行程邊界（MCP server）。

## 啟動

```bash
python -m mind.toolshell --roots /tmp --roots "$HOME/projects" --max-file-bytes 1048576
```

`--roots` 可重複；未提供即拒絕啟動（避免預設開放整個家目錄）。

## PROVIDES（MCP 工具）

### `fs_list`

```json
{"path": "string", "recursive": "boolean", "max_entries": "integer (1..1000)"}
```

回傳目錄項：名稱、型別、大小、mtime。`recursive` 深度上限 8；超過即停並標記。目錄項目超過 `max_entries` 即截斷並標記。

### `fs_read`

```json
{"path": "string", "start_line": "integer ≥ 1", "max_lines": "integer (1..2000)"}
```

回傳帶行號的文字片段。二進位檔（含 NUL byte）拒絕並回 `binary file`。單檔上限 `--max-file-bytes`，超過即拒絕並說明大小。

### `fs_find`

```json
{"root": "string", "glob": "string", "max_results": "integer (1..1000)"}
```

以 `fnmatch` 比對檔名，深度上限 8，跳過 `.git`、`node_modules`、`.venv`。

### `grep`

```json
{"pattern": "string", "path": "string", "ignore_case": "boolean", "max_matches": "integer (1..500)"}
```

純文字比對（不使用正規表達式，避免災難性回溯），回傳檔名、行號、該行。二進位檔跳過。

每個工具都必須回傳 MCP `content`（文字）與 `structuredContent`（`{"items":[...], "truncated":bool}`）。

## 路徑規則

1. `Path(path).resolve(strict=True)`；解析失敗即錯誤。
2. 解析後路徑必須是某個 `--roots` 解析後路徑的子路徑（`is_relative_to`）。
3. 拒絕任何含 `..` 的原始輸入（即使解析後仍在範圍內），以免誤導模型。
4. 不跟隨指向範圍外的 symlink；指向範圍內的 symlink 允許。
5. 不做 shell 展開；`~` 由呼叫端展開，server 不接受。

## INVARIANTS

1. 任何工具都不得修改檔案系統（含暫存檔）。
2. 每個回應大小 ≤ 1 MB；超過即截斷並標記。
3. 錯誤一律以 `isError=true` 加說明回傳，不得拋出未捕捉例外。
4. 執行時間單次 ≤ 5 s；超過即以部分結果回傳（掃描類工具）。

## ERRORS

| 情況 | 回應文字 |
| --- | --- |
| 路徑越界 | `path outside allowed roots: <roots>` |
| 不存在 | `not found: <path>` |
| 是目錄但要求讀檔 | `is a directory` |
| 二進位檔 | `binary file` |
| 超過大小上限 | `file too large: N bytes (limit M)` |

## CONCURRENCY

單一 asyncio 迴圈；每個請求一個協程。檔案 IO 以 `asyncio.to_thread` 執行，避免大目錄掃描阻塞。

## RESOURCES

常駐 <40 MB；單次掃描最多開啟 1 個檔案（循序讀）。

## VERIFICATION

| 條款 | 方法 | 測試 |
| --- | --- | --- |
| 路徑逃逸被拒 | 單元 | T-SH-01 |
| symlink 越界被拒 | 單元 | T-SH-02 |
| 二進位檔被拒 | 單元 | T-SH-03 |
| 大小上限 | 單元 | T-SH-04 |
| 不修改檔案系統 | 單元（目錄樹快照比對） | T-SH-05 |
| 截斷標記 | 單元 | T-SH-06 |
