# AGENTS.md

> Rules for every agent working in this repository. These override the global
> rules where they conflict.

## Language

1. **Replies and documentation are in Chinese.** Source code, identifiers,
   docstrings, comments, log messages, and error strings are in English. Never
   write Chinese in code; never answer the user in English unless that message
   is in English.

> This overrides the global rule that requires English replies.

## Design documents

1. Read `docs/README.md` before changing any behaviour.
2. Design documents live only in `docs/`, indexed by `docs/README.md`. Do not
   create `docs/DESIGN.md` or loose note files.
3. `docs/README.md`'s index is maintained by `design`. Other roles add only
   their own line when adding a file; they do not restructure it.
4. When behaviour changes, update the matching `REQ-*` and contract in the same
   change. When code and documents disagree, the document is the spec; fix the
   code.
5. `docs/` is the gate: implementation starts only after the design set exists.

## Workflow

`plan` → `design` → `build` → `test` → `review`. Design is required when the
change crosses a boundary something outside it relies on; not for a bug fix or
an internal refactor. Skipping a stage must be stated in the reply.

## Running

1. `uv run mind daemon` and `uv run mind`, in two terminals. No systemd, no
   install step, no auto-start.
2. Persistent data lives in `.mind/`; sockets and pid files live in
   `$XDG_RUNTIME_DIR`. Never write user data outside the repository.
3. `git commit` only after the user has approved the result. Never `git push`.

## Coding

1. Follow the contracts in `docs/architecture/modules/`: reach a module only
   through its PROVIDES, and keep the dependency direction acyclic.
2. Group declarations; no magic numbers or strings — thresholds come from
   `mind.toml`.
3. Comment only what the code cannot say itself.
