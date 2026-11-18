# ADR-0003：工具只走 MCP，權限在自家 gateway

狀態：accepted · 2026-11-18

## 決策

所有工具——包含自家的 shell 指令——都包成 MCP server，由同一個 client 掛載。權限決策只實作在 `core/tools/gateway.py`，呼叫 `tools/call` 之前攔截。

## 理由

1. 協議不提供審批機制（2026-07-28 規格無 approval RPC），所以攔截點只能在自家程式碼，集中一處才不會漏。
2. 自家工具與外部工具用同一條路徑，權限、稽核、逾時、截斷只寫一次。
3. 外部工具隨插即用，不需要為每個整合寫原生 adapter。

## 否決的替代方案

| 方案 | 否決原因 |
| --- | --- |
| 原生 Python 工具 + 少數 MCP | 兩套權限與稽核路徑，必然分叉 |
| 依賴 client 函式庫的 middleware | SDK 僅提供伺服器端 middleware，且標記為 provisional；客戶端無攔截點 |
| 只信任 server 端的權限 | 權限屬於使用者與 agent，不屬於工具供應者 |

## 後果

- 每個工具呼叫多一次序列化與 IPC（stdio server），實測需確認可接受。
- stdio server 與 daemon 同一信任域，不是沙箱；真正的隔離靠在 server 內限制 argv 與路徑，見 `architecture/modules/tool-gateway.md` 與 `S7`。
- 工具描述本身是提示注入面（tool poisoning）；需快取並比對定義，變動即重新詢問。
