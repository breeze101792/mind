# Agent 設定條文

狀態：draft · 更新：2026-11-18 · 由 `build` 或 `ai` 套用；不由 design 修改

這份文件是「要貼進設定檔的文字」，不是設定檔本身。目標檔案有三個：

| 檔案 | 範圍 | 誰改 |
| --- | --- | --- |
| `~/tools/claude-worker/opencode/AGENTS.md` | 全域，所有專案 | `ai` |
| `<repo>/AGENTS.md` | 本專案 | `build` |
| `<repo>/CLAUDE.md` | 給 Claude Code 的鏡像（若需要） | `build` |

## 1. 語言條文（取代全域 rule 2）

現行 rule 2 是「English responses. All communication with the user must be in English. Never respond in Chinese or any other language.」，與本專案需求衝突。建議整條換成：

```markdown
2. **Language.** The user is a Chinese speaker. Conversational replies and all
   prose documentation are in Chinese. Source code, identifiers, commit
   messages, code comments, log messages, and error strings are in English.
   Never write Chinese in code or comments; never answer the user in English
   unless they ask for it in that message.
```

理由：程式與註解用英文是為了工具鏈、diff、以及未來 contributor；對話與文件用中文是因為使用者要用中文思考。把兩者寫在同一條，才不會每次都被誤讀成「全部英文」。

## 2. 流程條文（新增到全域）

```markdown
## Workflow

Every non-trivial change passes these stages in order. Do not skip a stage
because the change looks small; skip it because the stage's trigger does not
fire.

1. **plan** (`plan`) — settle the decision. Read-only. Produces no files.
2. **design** (`design`) — write `docs/**` only. Required when the change
   crosses a boundary something outside it relies on: a wire or network
   protocol, a public API or CLI, a file or data format, a pinout or board
   interface, or a new component. Not required for a bug fix, an internal
   refactor, or a change behind an unchanged boundary.
3. **build** (`build`) — implement, then prove it. Runs the in-scope checks,
   not the whole suite.
4. **test** (`tester`, `hil-tester`) — the design's test plan is the gate.
   Host tests verify logic; on-target tests verify timing, power, and real
   hardware. A claim that no test can falsify is not a result.
5. **review** (`code-reviewer`, `firmware-reviewer`, `security-reviewer`) —
   before the change lands. Firmware uses `firmware-reviewer`, never
   `code-reviewer` on the same diff. Anything touching untrusted input,
   authentication, secrets, or memory-unsafe code also goes to
   `security-reviewer`.

A stage may be skipped only when its trigger does not fire, and the skipping
must be stated in the reply, not silently omitted.
```

## 3. 設計文件條文（新增到專案 `AGENTS.md`）

```markdown
## 設計文件

- 動任何行為前，先讀 `docs/README.md`。
- 設計文件只寫在 `docs/`，以 `docs/README.md` 為唯一索引；不建立
  `docs/DESIGN.md` 或散落的筆記檔。
- `docs/README.md` 的索引由 design 維護；其他角色新增檔案時只補自己那一行，
  不改結構。
- 行為改變時，同一批改動要更新對應的 `REQ-*` 與契約；程式與文件不一致時，
  以文件為規格修正程式。
- 文件語言：中文。程式、識別字、註解、log、錯誤字串：英文。
```

## 4. `CLAUDE.md` 鏡像

若同時使用 Claude Code，`CLAUDE.md` 只放一段指向，不複製全文：

```markdown
See `AGENTS.md` and `docs/README.md`. Do not restate their rules here.
```

理由：兩份措辭不同的規則最終一定會分叉，而分叉時沒有任何機制告訴你哪一份才是對的。

## 5. 套用檢查清單

1. 全域 rule 2 已替換，且沒有其他條文重複要求英文回覆。
2. 全域已含 `## Workflow`，且與 `docs/README.md`「閱讀順序」不衝突。
3. 專案 `AGENTS.md` 已含「設計文件」段。
4. `docs/README.md` 的檔案索引包含本檔案。
5. 隨手驗證：用中文問一句，agent 用中文回；改一行程式，註解仍是英文。
