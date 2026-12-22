# Codex integration plan

Status: **ten Codex hook events registered, as of v0.8.0.** Five of them can block:
**`PreToolUse`** (deterministic on the surfaces Codex exposes to it),
**`PermissionRequest`** (a scar can deny the approval of a `Bash` / `apply_patch` /
MCP request), **`UserPromptSubmit`**, **`Stop`** and **`SubagentStop`**. Blocks on
all but `PermissionRequest` take effect only from v0.12.0 (see "Exit code" below).
`PostToolUse` returns feedback after the tool ran. `SessionStart`, `SubagentStart`,
`PreCompact` and `PostCompact` carry context only. The `AGENTS.md` instruction block is retained as an operational
fallback and audit contract. The sections below record how each surface landed,
in the order it shipped.

This document captures the concrete, test-backed integration for transferring
Functional Scars to OpenAI Codex. OpenAI now ships a stable Codex hook API
([developers.openai.com/codex/hooks](https://developers.openai.com/codex/hooks))
with the same matcher-group shape Claude Code uses, so `fscars` registers a single
native `command` hook in `.codex/hooks.json` for every parity event. On
`PreToolUse`, a scar can deny a `Bash` / `apply_patch` / MCP call before it runs.
The instruction + audit loop in `AGENTS.md` remains as a fallback for surfaces the
hook layer does not yet cover.

## Goal

Ship an installer that a maintainer can run in a repository:

```bash
fscar init --adapter codex
```

The installer must:

1. create the normal `.fscars/` store;
2. add an idempotent `AGENTS.md` block that tells Codex how to apply scars;
3. write `.codex/fscars.json` so GitHub reviewers and future tooling can detect
   the Codex integration state;
4. leave the core engine and existing scars unchanged;
5. be covered by unit and CLI smoke tests.

## Current implementation

`fscars.adapters.codex.CodexAdapter` provides the same interface as the Claude
Code adapter:

| Method | Current Codex behavior |
| --- | --- |
| `install(project_root)` | Registers the fscars entrypoint as a native `command` hook in `.codex/hooks.json` (idempotent, preserves foreign hooks), writes the `AGENTS.md` fallback block, and a `.codex/fscars.json` manifest in `"mode": "native-hooks"`. |
| `uninstall(project_root)` | Removes only the fscars handlers from `.codex/hooks.json`, plus the `AGENTS.md` block and manifest. |
| `parse_stdin(raw)` | Parses the Codex hook payload into `HookPayload`; `apply_patch` is normalized to `Edit` with the first touched file path extracted. |
| `read_paths(payload)` | On completed `Bash` calls, returns normalized paths for a strict whitelist of commands that exposed file content to the transcript; keeps `tool_name` and `raw` unchanged. |
| `emit_output(output, payload)` | Emits the Codex response schema: nested `decision: {"behavior": "deny", ...}` on `PermissionRequest` block (silent otherwise — never `allow`), `permissionDecision: "deny"` on `PreToolUse` block, `decision: "block"` feedback elsewhere, `additionalContext` otherwise, echoing `hookEventName`. |

The installer registers a catch-all native hook (no `matcher`) per parity event,
routing every tool to the single entrypoint, which then filters per scar:

```bash
python -m fscars.run_hook --adapter codex
```

Codex requires non-managed command hooks to be trusted once via `/hooks` in the
CLI before they run.

## Read events and automatic-prompt filter (added post-v0.10.0)

Codex hooks report both shell commands and unified `exec_command` calls as
canonical `Bash`, with the original command in `tool_input.command`. On
`PostToolUse`, the adapter's `read_paths(payload)` recognizes a small grammar:

- `cat`, `head`, `tail`, and `less` with explicit files;
- `sed -n` with one simple print expression and explicit files (`sed -i` is
  always rejected);
- `rg` or `grep` with exactly one explicit file and non-recursive options;
- PowerShell `Get-Content` / `gc` with a Windows `cwd` and a limited set of
  path/read options.

The first pipeline stage is credited only when every later stage is one of the
pass-through commands `head`, `tail`, `less`, `more`, `cat`, `tee`, or `nl`.
Thus `cat a.md | tee b.md` records `a.md`, never `b.md`, while
`cat a.md | wc -l` records nothing because the file body did not reach the
transcript. Quoted paths, Windows absolute paths, and paths relative to the hook
payload's `cwd` are supported. Redirection, command chains, globbing, recursive
search, command substitution, `python -c`, unknown options, or malformed inputs
fail closed to no read. The engine normalizes third-party adapter results inside
its never-raise telemetry boundary and logs only string paths.

A native payload is identified explicitly by the documented
`hook_event_name: "PostToolUse"` shape, not by the presence of any response key.
Its string `tool_response` must be non-empty after trimming. A first output line
containing a known PowerShell or shell failure signature also produces no read;
the response body therefore distinguishes these failures even though the event
has no structured exit status. Each local candidate must still be a regular,
readable file, which rejects missing targets and directories. UNC candidates
skip that filesystem stat so the synchronous hook cannot block on a network
share. An unrecognized failure that names an otherwise readable file remains a
residual upstream telemetry limitation.

This is an **observational surface only**: it neither blocks nor injects
context. The engine-side adapter hook was chosen so the original `Bash`
`tool_name` and raw command remain available to tool-scoped scars. A telemetry
failure is swallowed and cannot change the host's exit code.

For prompts, the adapter confirms the official `UserPromptSubmit.prompt` field
and adds `<subagent_notification>` to its defaults. The marker is present in
Codex's source as a user-role fragment for completed subagent status
([source](https://github.com/openai/codex/blob/main/codex-rs/core/src/context/subagent_notification.rs)).
Whether that fragment can reach `UserPromptSubmit` is not established; keeping
the marker is harmless if it never reaches the hook. It joins the shared
`<task-notification>` / `<scheduled-task` defaults. When a matching prompt does
reach the hook, the filter runs before any scar, emits `{}`, exits 0, and writes
no fire. This is **suppression, not a block or context injection**.

No Codex-specific scheduled-task or resume prefix is claimed. The official hook
contract models resume as `SessionStart` with source `resume`, not as a
`UserPromptSubmit` marker. The Codex Desktop scheduled run available during
implementation had an unmarked `Automation: ...` user prompt; that text is too
generic to filter safely. `FSCARS_AUTOMATIC_PROMPT_PREFIXES` remains the
operator override when another harness has measured markers.

## What Codex receives in `AGENTS.md`

The generated block tells Codex to:

- run `fscar audit --period 30d` before final delivery when `.fscars/` exists;
- inspect `.fscars/logs/fires.jsonl` and `.fscars/logs/opportunities.jsonl`
  when a task touches scar-sensitive files;
- propose or add new cookbook scars when a repeated binary correction appears;
- either fix a scar warning or explicitly explain why it is a false positive;
- point at the native hook entrypoint registered in `.codex/hooks.json` as the
  primary enforcement surface.

This makes Codex treat scars as an operational contract, not a vague memory, and
keeps a usable fallback for surfaces the native hook layer does not cover.

## Release process (followed for v0.4.0)

1. Implement the adapter, tests, README, changelog, and this plan on a branch.
2. Gate locally and in CI (macOS / Linux / Windows × Py 3.10–3.12):

   ```bash
   pytest -q
   ruff check fscars cookbook tests
   mypy fscars
   ```

3. Open a PR with a title that states the support level (`feat(codex): native
   hooks adapter`), and have it reviewed out-of-band (Codex reviewed #7).
4. Squash-merge, tag `v*.*.*`, and let `release.yml` publish to PyPI via the
   OIDC trusted publisher behind the `pypi` environment's required-reviewer gate.

## Native hook milestone — shipped in v0.4.0

All five steps are done, and — as designed — none required rewriting
`FunctionalScar`, `HookPayload`, the engine, logs, validation layers, or the
cookbook scars:

1. Codex event names map to `HookEventType` in `CodexAdapter.parse_stdin`.
2. `CodexAdapter.emit_output(output, payload)` emits the exact Codex response
   schema (`permissionDecision` / `decision` / `additionalContext`).
3. `install()` registers a native `command` hook in `.codex/hooks.json` and keeps
   the `AGENTS.md` operating notes as a fallback.
4. Unit + CLI + end-to-end tests cover real Codex payloads (`Bash`, `apply_patch`,
   MCP), per-event emit, idempotent install, foreign-hook preservation, and
   `run_hook --adapter codex`.
5. This document and the README reflect the shipped state.

The single contract change was widening `Adapter.emit_output` to take the
originating `payload` (optional, default `None`), so Codex can pick a per-event
response shape. The Claude Code adapter is behavior-unchanged.

## PermissionRequest deny surface (added post-v0.4.0)

`PermissionRequest` is Codex's dedicated approval surface. The official contract
returns a **nested** decision object — distinct from `PreToolUse`:

```json
{"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                        "decision": {"behavior": "deny", "message": "..."}}}
```

Codex resolves multiple hooks as "any `deny` wins; an `allow` lets the request
proceed without surfacing the approval prompt." fscars therefore treats this as a
**deny-or-nothing** surface: a blocking scar emits `behavior: "deny"`, and a
non-blocking scar emits nothing (`{}`). fscars never returns `allow` — auto
-approving a request the user would otherwise see is not a scar's call to make. A
scar opts in by setting `event_type = HookEventType.PERMISSION_REQUEST`;
`tool_matchers` filter by `tool_name` just like `PreToolUse`. Two surface-specific
details (confirmed in the PR #12 review against the doc):

- **Exit code 0.** The deny travels through the JSON decision object only. Since
  v0.12.0 `run_hook` returns 0 on every Codex event (see "Exit code" below).
- **Canonical `apply_patch`.** For the tool-use events, `apply_patch` is bridged
  to `Edit` so the cross-platform cookbook scars fire. On `PermissionRequest` —
  a Codex-specific surface — the canonical `apply_patch` name is preserved, so a
  scar uses `tool_matchers = ("apply_patch",)`.

## SubagentStop block surface (added post-v0.7.0)

`SubagentStop` fires when a Codex subagent is about to stop. A scar with
`event_type = HookEventType.SUBAGENT_STOP` can block it — useful as a gate
("the batch subagent must report coverage before it stops"). The block shape is
the top-level feedback form, same as the other non-`PreToolUse` events:

```json
{"decision": "block", "reason": "report batch coverage before you stop."}
```

Two differences from `PermissionRequest`:

- **The output schema is top-level only.** `subagent-stop.command.output.schema.json`
  is `additionalProperties: false` and has no `hookSpecificOutput`; the allowed
  keys are `continue` / `decision` / `reason` / `stopReason` / `suppressOutput` /
  `systemMessage`. So the adapter emits `decision`/`reason` (and `systemMessage`
  as the only context channel) — never `hookSpecificOutput` for this surface.
- **Filtering is by `agent_type`, not `tool_name`.** The payload carries no tool,
  so a `SubagentStop` scar reads `payload.raw["agent_type"]` /
  `payload.raw["last_assistant_message"]` in its `matches()`; `tool_matchers`
  does not apply.

## Exit code: 0 on every Codex event (v0.12.0)

Codex documents two block paths: JSON on stdout with exit 0, or exit 2 with the
reason on stderr. Up to v0.11.0 `run_hook` mixed them: JSON on stdout, exit 2 and
nothing on stderr. Codex ignored that response. Live sessions of 2026-12-22, one per
event and platform, with the same result on Windows (codex-cli 0.166.0-alpha.6) and
Linux (0.172.0):

| Event | v0.11.0: JSON, exit 2, empty stderr | v0.12.0: JSON, exit 0 |
| --- | --- | --- |
| `PreToolUse` | the denied file was created | denied; the reason reached the model |
| `PostToolUse` | the feedback did not reach the model | the feedback reached the model |
| `UserPromptSubmit` | the prompt ran | the prompt was rejected |
| `Stop` | the turn ended | the turn continued with the reason |
| `SubagentStop` | the subagent ended | the subagent continued with the reason |

Exit 2 with the reason on stderr blocked in the Linux sessions and did not block in
the Windows ones (two different Codex versions, so the cause is not isolated).
`run_hook` uses JSON with exit 0 everywhere. `PermissionRequest` already exited 0 and
was not part of this check. macOS was not tested.

## Context surfaces — SubagentStart / PreCompact / PostCompact (added post-v0.7.0)

These complete native hook parity. None has a `decision` in its output schema, so
they are context-injection only (a scar cannot block them), and each emit path is
matched to its exact generated schema:

- **`SubagentStart`** (`additionalProperties: false`; allows `hookSpecificOutput`
  with `additionalContext`, plus `systemMessage`): inject reminders into a
  starting subagent via `hookSpecificOutput.additionalContext`.
- **`PreCompact` / `PostCompact`** (allow only `continue` / `stopReason` /
  `suppressOutput` / `systemMessage` — no `hookSpecificOutput`, no
  `additionalContext`, no `decision`): surface context through top-level
  `systemMessage` only. `PostCompact` is a natural place to re-assert scar
  context after the transcript is compacted.

`run_hook` returns exit 0 for all three (no exit-2 decision path), as it does for
`PermissionRequest`. Filtering is by `agent_type` (SubagentStart) or `trigger`
(compaction), handled in the scar's `matches()` via `payload.raw`.

## Resolved verification item — catch-all matcher

fscars registers each event hook **without** a `matcher` (catch-all), relying on
the engine to filter per scar. Confirmed valid in the PR #7 out-of-band review
against the official doc: `"*"`, `""`, or an omitted `matcher` all mean match-all.
No change needed.
