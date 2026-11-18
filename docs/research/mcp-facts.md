# MCP facts for an agent whose only tool mechanism is MCP

Researched 2026-11-18. Every claim cites a page I read.

## 1. Python SDK and transports

- Package `mcp`, latest **2.3.0** (PyPI JSON API).
- **`FastMCP` is gone.** The v2 server class is `MCPServer`; `mcp.server.fastmcp` is
  removed, not deprecated —
  https://py.sdk.modelcontextprotocol.io/whats-new/
- The spec defines two transports: stdio and Streamable HTTP. HTTP+SSE is deprecated;
  the SDK still ships an SSE client —
  https://modelcontextprotocol.io/specification/2026-07-28/basic/transports.md
- One `Client` object takes a URL (Streamable HTTP), `StdioServerParameters`, an SSE
  transport, or an in-memory server —
  https://py.sdk.modelcontextprotocol.io/client/transports/
- Current revision is **2026-07-28**: no `initialize`, no session, no server-initiated
  request. Version and capabilities ride in `_meta` per request; `server/discover` is the
  discovery call — https://modelcontextprotocol.io/specification/versioning

## 2. Discovery and invocation

- `tools/list` returns `tools[]` plus optional `nextCursor`; `tools/call` takes
  `name` + `arguments` and returns `content`, optional `structuredContent`, `isError`.
  No `tools/get`, no schema negotiation, no state handle —
  https://modelcontextprotocol.io/specification/2026-07-28/server/tools.md
- Pagination is opaque cursor-based; page size is server-chosen and clients **MUST NOT**
  assume one —
  https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/pagination.md
- Names: 1–128 chars, `[A-Za-z0-9_.-]`, unique **within one server only**. Aggregators
  "SHOULD implement a disambiguation strategy such as prefixing tool names with a server
  identifier"; `serverInfo.name` is not guaranteed unique (tools.md, "Tool Names").
- The SDK does that: `ClientSessionGroup` raises `MCPError` on a duplicate and offers
  `component_name_hook`; the prefix is a local key only — the wire name is unchanged —
  https://py.sdk.modelcontextprotocol.io/client/session-groups/
- Filtering is allowed: implementations may expose tools "through any interface pattern";
  the protocol mandates no interaction model. One filtering rule is normative: clients
  **MUST** drop a tool whose `x-mcp-header` is invalid (tools.md).

## 3. Permission and approval

- **The protocol defines no approval, confirmation, or policy RPC.** It says only that
  "there SHOULD always be a human in the loop with the ability to deny tool invocations"
  and that clients SHOULD show inputs before calling (tools.md).
- **Elicitation** is the only user-facing request: form or URL mode, actions
  `accept`/`decline`/`cancel`. At 2026-07-28 it rides inside `InputRequiredResult`, not a
  push request —
  https://modelcontextprotocol.io/specification/2026-07-28/client/elicitation.md
  It is server-initiated data gathering, not a client policy gate.
- **Roots, sampling and MCP logging are deprecated** as of 2026-07-28 (SEP-2577), removal
  eligible a year later —
  https://modelcontextprotocol.io/specification/2026-07-28/deprecated.md
- The only interception hook the SDK documents is server-side `middleware`, explicitly
  **provisional** — https://py.sdk.modelcontextprotocol.io/advanced/middleware/ .
  No client-side hook appears on the client pages I read; the gate belongs in the code
  that calls `call_tool` (inference from absence).

## 4. Security guidance from the spec authors

- **Tool poisoning, tool shadowing and rug pulls** are named: "Tool names and descriptions
  are instructions your model reads … without the poisoned tool ever being invoked";
  definitions can change after approval —
  https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/local-server-security.md
- **stdio is not a sandbox.** "The client and a stdio server share one trust domain"; "no
  check proves what a server will do". Recommended: container/VM with no extra mounts,
  read-only FS, `--network=none` or egress proxy, per-server scoped credentials, pinned
  versions, re-prompt on definition change (same page).
- Protocol level: confused deputy (per-client consent), **token passthrough forbidden**,
  SSRF, scope minimisation, state-handle hijacking —
  https://modelcontextprotocol.io/specification/2026-07-28/basic/security_best_practices.md
- Client duties are SHOULD-level: validate results, timeouts, audit logging. Servers MUST
  validate inputs, authorise, rate-limit, sanitise output (tools.md).

## 5. Mainstream clients with per-tool gating

- **opencode**: the permission action for an MCP tool is `<server>_<tool>`, `allow`/`deny`/`ask`,
  last match wins, default `ask` — https://opencode.ai/docs/permissions/
- **Claude Code**: rules `mcp__<server>__<tool>`, `mcp__<server>__*`, and a `mcp__*` deny
  that "removes the tool from Claude's context" —
  https://code.claude.com/docs/en/permissions.md
- **Cursor**: per-server tool allowlists, approval before MCP tools by default —
  https://cursor.com/docs/context/mcp

## Open / conflicting

- Python floor: PyPI says `>=3.10`, the README says 3.11+. Check the wheel.
- `FastMCP` lives on as a separate package; I read none of its docs.

## Gaps an implementer must fill

1. No approval RPC, and no way to tell the model "denied by policy" — only JSON-RPC
   errors and `isError` results exist.
2. No cross-server namespacing: prefix scheme and collision policy are yours.
3. No tool-definition integrity: no signature, pinning, or change event. A rug pull is
   invisible unless you diff `tools/list` yourself.
4. No standard for hiding or filtering tools before the model sees them.
5. No policy language; per-call authorisation beyond OAuth scopes does not exist.
6. No sandbox: process isolation, egress control and credential scoping are yours.
7. `requestState` integrity is the server's job; the client must not inspect it.
8. No client-side middleware; timeouts, retries and audit logging are SHOULD-level duties.
