# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Planned

- Demo GIF rendered with VHS (`assets/demo.tape` storyboard ready in planning doc).
- Logo + brand assets.
- Homebrew tap.

## [0.12.0] — 2026-12-22

**Run `fscar init --no-scars` again in every Claude Code project after upgrading.**

### Fixed

- **Claude Code: `fscar init` wrote a `.claude/settings.json` that Claude Code rejects.**
  It registered the hook as `{"command": ...}` instead of
  `{"hooks": [{"type": "command", "command": ...}]}`. Claude Code 2.1.333 then loads
  nothing from that file: no fscars hook, and none of the project's own hooks and
  permission rules. `fscar init` now writes the documented shape and replaces the old
  entries, and `fscar doctor`, which reported the old shape as wired, now warns about it.
- **`fscar init` no longer erases a config file it cannot read.** A
  `.claude/settings.json` or `.codex/hooks.json` saved with a UTF-8 BOM, which Claude
  Code accepts, or with invalid JSON was replaced by the fscars entries alone. The BOM
  is now accepted, and any other unreadable file is left as it is with an error.
- **Codex: blocking scars now block.** Since v0.4.0, `run_hook` answered a Codex block
  with JSON, exit code 2 and nothing on stderr. Codex reads the JSON only on
  exit 0, so it ignored the response: a blocking scar on `PreToolUse`,
  `UserPromptSubmit`, `Stop` or `SubagentStop` was logged as `blocked` and did not
  stop anything, and `PostToolUse` feedback was lost. `run_hook` now exits 0 on every
  Codex event and the JSON carries the decision. `PermissionRequest` already did.
  v0.11.0 and this fix were compared in live sessions on Windows (codex-cli
  0.166.0-alpha.6) and Linux (0.172.0); v0.4.0 to v0.10.0 have the same code path. The
  test suite had pinned exit code 2 without a live check. **If you use fscars with Codex, upgrade, and do not read earlier `blocked` rows of
  those events in `fires.jsonl` as prevented actions.**
- **Codex: `Stop` output follows its strict schema** (top-level `decision` / `reason` /
  `systemMessage`, no `hookSpecificOutput`), as `SubagentStop` already did.
- **Claude Code: warnings and block reasons now reach the model.** With v0.11.0 and a
  correctly wired hook, Claude Code 2.1.333 stopped the action on a block but did not
  get the reason, because stderr was empty, and discarded the context of a non-blocking
  scar, because the JSON lacked `hookEventName`. A `PreToolUse` block is now `permissionDecision: "deny"` with
  `permissionDecisionReason`, other events use top-level `decision` / `reason`, and
  context carries `hookEventName`. The exit code is still 2, with the reason on stderr.

### Changed

- **Claude Code: a non-blocking `Stop` scar injects no context.** On that event,
  context keeps the conversation going, which is a block in effect.
- **Codex: a non-blocking `Stop` scar now speaks through `systemMessage`**, the only
  context channel in that event's schema.
- **Check your blocking `Stop` and `SubagentStop` scars before upgrading.** On Codex, and
  on Claude Code projects wired by `fscar init`, they had no effect until now. One that
  always matches will keep the agent working: let it pass when
  `payload.raw["stop_hook_active"]` is true.

### Added

- `FSCARS_SCARS_DIR` and `FSCARS_LOG_ROOT` make the hook load the scars from, and write
  the logs to, a directory outside the project. The `fscar` commands do not read them.

## [0.11.0] — 2026-09-11

### Added

- **Codex shell-read telemetry.** The adapter now implements the engine-side
  `Adapter.read_paths(payload)` bridge for completed `Bash` / shell /
  `exec_command` events. It recognizes only explicit, transcript-producing
  reads (`cat`, `head`, `tail`, `less`, read-only `sed -n`, `rg` / `grep` with
  one file, and Windows `Get-Content`), resolves relative paths against the
  payload `cwd`, normalizes them with the same function as pointer joins, and
  appends one `reads.jsonl` event per file. Native payload candidates must also
  still be regular, readable files. Pipeline reads are credited only through a
  seven-command pass-through whitelist; native empty/error responses, sink
  stages, output-only search flags, blocking read modes, malformed adapter
  results, and unsupported `+` options fail closed. UNC candidates avoid a
  synchronous network stat. The original tool name and raw command stay intact
  for tool-scoped scars. `run_hook` pins both fire and read logs to the project
  resolved from the hook payload, independent of the launcher's working
  directory.
- **Codex automatic-prompt defaults.** Codex adds the
  `<subagent_notification>` marker present in the Codex source to the engine's
  existing task/scheduled markers; whether that fragment reaches
  `UserPromptSubmit` remains unverified, and the filter is harmless if it does
  not. `run_hook` now uses the active adapter's defaults;
  `FSCARS_AUTOMATIC_PROMPT_PREFIXES` still overrides them, including an empty
  value to disable filtering.

### Notes on the release cut

- Two observations of the second cold audit were applied at release time: the PowerShell positional-overflow message (`A positional parameter cannot be found that accepts argument ...`) now fails closed like the other shell failure signatures, and `grep -E` / `grep -P` / `rg -I` / `rg -P` are accepted as display-neutral flags. Known conservative misses, by design: command chains (`||`, `|&`), `cat a.md 2>/dev/null`, `sed -n '/x/p'`, `-- -weird.md`.

## [0.10.0] — 2026-09-11

The census release. A five-month blind measurement of the recall scar this package abstracts (*Injected Recommendations Are Not Enforcement*, [doi:10.5281/zenodo.22709602](https://doi.org/10.5281/zenodo.22709602)) found two things worth turning into code: 43.7 % of the scar's firings landed on prompts no human wrote, and after a relevant pointer the relevant file was opened 23.6 % of the time. Naming a file delivers a pointer; it does not enforce the read. This release filters the first and measures the second.

### Added

- **Automatic-prompt filter in the engine.** A `UserPromptSubmit` whose prompt starts with `<task-notification>` or `<scheduled-task` (`AUTOMATIC_PROMPT_PREFIXES`) is a harness-written prompt: no scar is consulted and nothing is logged. `HookPayload.is_automatic_prompt()` tests the first characters after leading whitespace only, so the count is a form anyone with the log can reproduce. `engine.run(..., automatic_prompt_prefixes=...)` overrides the markers in code; the hook entrypoint reads `FSCARS_AUTOMATIC_PROMPT_PREFIXES` (comma-separated, empty string disables). `EngineResult.filtered_automatic_prompt` says when it applied.
- **`ScarOutput.recommended` and `FireRecord.recommended`.** A scar that points the agent at files by name declares them; the fire carries them. Additive field, older records validate with an empty list.
- **Reads log.** Every `PostToolUse` of a read tool (`READ_TOOL_NAMES`, currently Claude Code's `Read`) appends `{timestamp, session_id, file_path}` to `.fscars/logs/reads.jsonl`, whether or not a scar matched. Same session key as the fire record, so the two join.
- **`fscar pointers`.** Per scar: fires that carried pointers, fires followed by a read of any recommended file later in the same session (lax; one read credits every earlier fire of the session that named the file), the read rate over fires whose session has read events, fires with no read signal at all, and the files most often recommended and never opened (counted only where a read signal exists). Fires whose output never reached the agent are skipped. `fscars.core.reads.pointer_stats` is the library form and `PointerStats.read_rate` is the same number the table prints.
- **Starter `recall_pointer.py`.** Matches the operator's prompt against `.fscars/index.md` (one note per line, markdown link or bare path first) by shared words, injects the names of the top three entries with at least two shared words, records them as `recommended`. Inert until the index has an entry. `fscar init` now scaffolds it and seeds a commented `index.md`.
- **`docs/pointer_delivery_is_not_enforcement.md`** with the census table and what the read rate does and does not mean.

### Changed

- `fscar init` scaffolds six starters instead of five.

### Notes

- The Codex adapter does not produce read events yet: Codex reads files through shell commands and `apply_patch`, not a `Read` tool. `fscar pointers` shows Codex fires as "no read signal" until the adapter maps those. The automatic-prompt filter applies to both adapters, since it runs in the engine.
- Relevance of a pointer is a judgment this release does not make; the read rate bounds the loss at the delivery-to-loading link and nothing more. Whether the correction was then applied remains unmeasured, here and in the paper.

## [0.9.0] — 2026-09-06

Outcome labels survive a batch run **once their producer is declared**. Found in production: a monthly pipeline was reducing a specialized marker's labels to `unknown` on every run, and the loss was only visible by diffing against the backup the run itself had just written.

### Added

- **Provenance precedence for outcomes (`manual > specialized > auto > none`).** `OutcomeMarker` gains `provenance_of(fire)` and `may_overwrite(fire, provenance)`, plus the `PROVENANCE_RANKS` table. A producer may overwrite an outcome only from a strictly higher rank, or rewrite **its own rank** — rank decides, not producer identity, so two markers declared at the same rank do not protect each other. An absent or `unknown` outcome protects nothing. The rule is enforced on both destructive paths — `classify_many` skips what it may not overwrite, and `apply` refuses the write.
- **`OutcomeMarker.apply(..., provenance=..., force=...)`** stamps `outcome_provenance` on each row it writes and honours precedence. `provenance` defaults to `"auto"`, which is what the batch classifier is; `"none"` is rejected as a write rank (it is a read sentinel). `force=True` bypasses the check for a deliberate rebuild — pair it with `classify_many(skip_marked=False)`, since `apply` re-checks precedence and would otherwise write only a subset in silence. A non-manual write also drops `reviewed_by_human`, so a machine label cannot keep the human flag and freeze the row at the top rank.
- **`OutcomeMarker.unprotected_overwrites(fires, batch_marker=...)`** returns the rows a batch pass would still overwrite despite another producer's label — including rows with no `outcome_marked_by` at all — the signature of the original incident. Protection of pre-existing rows is opt-in and its failure is silent, so this makes the remaining exposure observable instead of assumed.
- **`OutcomeMarker(specialized_markers=...)`** ranks named `outcome_marked_by` values as `"specialized"`, so rows written before `outcome_provenance` existed still rank correctly. Register a marker name before it writes to production; undeclared rows rank as `auto` and stay overwritable (pinned as behaviour, and reported by `unprotected_overwrites`).

### Fixed

- **A batch run no longer deletes a specialized marker's labels.** `classify_many(skip_marked=True)` previously skipped a fire only when `reviewed_by_human` was set, so any marker that identified its work through `outcome_marked_by` was re-classified — and a batch classifier that returns `unknown` for fires it cannot judge turns that into silent data loss.
- **`provenance_of` revises rank upward only.** It now returns the highest rank any signal supports instead of the first one matched, so a stamped `outcome_provenance="auto"` can no longer mask a `reviewed_by_human` row and strip its protection permanently.
- **An unrecognised `outcome_provenance` fails closed.** A value this version does not know — a newer rank, a different spelling, a hand-edited row — ranks as `manual` instead of being sunk to `auto` and deleted by the next batch pass.

### Changed

- `mark_manually` stamps `outcome_provenance="manual"` alongside `reviewed_by_human=True`. Both are read.
- Behaviour change for rows carrying `outcome_marked_by="manual"` **without** a truthy `reviewed_by_human`: previously re-classified, now protected. This is strictly more protective; no other legacy row shape changes.
- `PROVENANCE_RANKS` is re-exported from `fscars.validation`.
- Removed the unused private `_is_human_marked` helper; its two responsibilities now live in `may_overwrite` and `provenance_of`.

### Notes

- Codex adapter parity for this change is not included; the precedence logic is transport-agnostic and lives in `fscars.validation.outcome`.
- This release was cold-audited before merge. The audit rejected the first version: `apply` wrote unconditionally while the docs promised precedence, so the documented path for a specialized marker deleted a human label — the same defect one rank up. That, and two silent-degradation paths, are the `Fixed` entries above. A second round caught five more: a rebuild that had become partial and silent, a machine label left wearing the human flag, a guard blind to rows with no producer, a `tomllib` import that would have broken the Python 3.10 CI jobs, and two doc claims stronger than the code.

## [0.8.0] — 2026-06-05

Completes native Codex hook coverage: `fscar init --adapter codex` now registers every documented Codex hook event.

### Added

- **Codex `SubagentStop` block surface.** `fscar init --adapter codex` now also registers the `SubagentStop` hook. A scar with `event_type = HookEventType.SUBAGENT_STOP` can keep a subagent from stopping by blocking, via the top-level `decision: "block"` + `reason` shape (e.g. "report batch coverage before you stop"). The output uses only the surface's schema-allowed top-level fields — its schema is `additionalProperties: false` with no `hookSpecificOutput`, so `systemMessage` is the only context channel. Unlike `PermissionRequest`, exit code 2 is a documented block path here, so a block exits 2. Subagent-lifecycle fields (`agent_type`, `last_assistant_message`, …) are preserved on `payload.raw` for the scar's `matches()`. Adds `HookEventType.SUBAGENT_STOP`.
- **Codex `SubagentStart` / `PreCompact` / `PostCompact` context surfaces — completing native hook parity.** `fscar init --adapter codex` now registers all three. These are context-injection surfaces (no block path in their schemas): a scar with `event_type = HookEventType.SUBAGENT_START` injects `hookSpecificOutput.additionalContext` into a starting subagent; `PRE_COMPACT` / `POST_COMPACT` scars surface context through top-level `systemMessage` (their schema forbids `hookSpecificOutput`, `additionalContext`, and `decision`). Each emit path matches the surface's generated output schema exactly. `run_hook` returns exit 0 for these (no exit-2 decision path). Adds `HookEventType.SUBAGENT_START` / `PRE_COMPACT` / `POST_COMPACT`.

## [0.7.0] — 2026-06-05

### Added

- **Codex `PermissionRequest` deny surface.** `fscar init --adapter codex` now also registers the `PermissionRequest` hook — Codex's dedicated approval surface. A scar with `event_type = HookEventType.PERMISSION_REQUEST` (and optional `tool_matchers`) can deny the approval of a `Bash` / `apply_patch` / MCP request via the nested `decision: {"behavior": "deny", ...}` shape. It is deny-or-nothing: a non-blocking scar emits nothing, and fscars never returns `allow` (which would suppress the user's approval prompt). The deny is conveyed through the JSON decision only — `run_hook` exits `0` for `PermissionRequest` (the Codex docs do not document exit code 2 as a decision path for this surface). On `PermissionRequest`, `apply_patch` keeps its canonical tool name (it is not bridged to `Edit`), so `tool_matchers = ("apply_patch",)` fires. Adds `HookEventType.PERMISSION_REQUEST`.

## [0.6.0] — 2026-06-04

### Added

- **`fscar init --no-scars` and `fscar init --all`.** `--no-scars` wires the hook without copying any starter scars (for projects that manage their own, or CI). `--all` scaffolds the full packaged cookbook, including the advanced `import_aware_imports.py` omitted from the default set. The two flags are mutually exclusive.

### Fixed

- **The registry never registers a scar with an empty `scar_id`.** The fallback that instantiates `FunctionalScar` subclasses found in a module also instantiated base/template classes (e.g. `ImportAwareWriteScar`), whose `scar_id` is empty — so `fscar init --all` surfaced a blank, id-less row in `fscar list`. `_register_module_scars` now skips any scar (module-level or class-scanned) with a falsy `scar_id`.

## [0.5.0] — 2026-06-04

`fscar init` now scaffolds runnable starter scars, so a plain `pip install fscars` actually fires on first run. Until now the engine only discovered scars by importing the `cookbook` package — which the published **wheel did not ship** — so a pip-installed project loaded an empty registry and nothing ever fired. Scars are now **per-project**: copied into `.fscars/scars/`, editable, and loaded by file path at runtime.

### Added

- **`fscar init` scaffolds starter scars.** Init copies the five documented WARN-level starters (`large-write-review`, `utc-timestamps`, `csv-encoding`, `avoid-negative-framing`, `subagent-coverage-report`) plus `_template.py` into `.fscars/scars/`. Re-running init never overwrites files you have edited. The advanced `import_aware_imports` scar is intentionally not scaffolded (see `docs/cookbook_import_aware.md`).
- **`ScarRegistry.load_from_dir(scars_dir)`** — discovers scars from `*.py` files by file path (`importlib.util.spec_from_file_location`), so discovery no longer requires `cookbook` to be importable. Each module is registered in `sys.modules` under a path-unique name before execution, so a scar module that defines a module-level `@dataclass` loads correctly. Files prefixed with `_` (e.g. `_template.py`) and modules that fail to import are skipped without breaking the hook run.

### Changed

- **The hook entrypoint loads the project's own `.fscars/scars/`, not the global cookbook.** `run_hook` now builds the registry from the project root (resolved via the payload `cwd`), so scars are opt-in per project instead of every packaged cookbook scar firing globally wherever `cookbook` happened to be importable.
- **`engine.run()` with no registry now runs an empty one instead of `load_builtins()`.** Now that the wheel ships `cookbook`, defaulting to the catalog would let a bare `engine.run(payload)` surprise-fire global scars after `pip install`. Callers choose the registry explicitly: `load_from_dir` for a project, `load_builtins` for the shipped catalog.
- **`fscar list`** reflects the scars actually active in the project (`.fscars/scars/`) rather than the packaged catalog, and its empty-state message points to `fscar init`.
- **The `cookbook` package now ships in the wheel** (`[tool.hatch.build.targets.wheel] packages = ["fscars", "cookbook"]`). `fscar init` reads the starter sources from its packaged resources, and the `from cookbook.scars... import` examples in the docs now work after a plain `pip install`.

### Tests

- Added a deterministic test that `_force_utf8_io()` reconfigures both `sys.stdin` and `sys.stdout` from cp1252 to UTF-8, covering the input direction of the v0.4.1 fix (a payload with accented text in `tool_input` is read as UTF-8, not cp1252 mojibake) alongside the existing output-bytes test. Closes the coverage gap noted in the #8 review.

## [0.4.1] — 2026-06-03

### Fixed

- **Windows: hook stdout/stdin are now forced to UTF-8.** On a Windows console the default encoding is cp1252, so `run_hook` wrote a scar message containing a non-ASCII character (the em-dash in the `large-write-review` starter scar) as byte `0x97` instead of the UTF-8 sequence `e2 80 94`, producing output Codex and Claude Code cannot decode. `run_hook.main()` now reconfigures `sys.stdin`/`sys.stdout` to UTF-8 before reading the payload or writing the response. Affects both adapters on Windows. Found while verifying the v0.4.0 Codex adapter against a live Codex CLI (`codex-cli 0.136.0-alpha.2`) on Windows; covered by a raw-bytes regression test (the prior tests captured strings via `capsys` and missed the encoding entirely).

## [0.4.0] — 2026-06-03

Codex **native hooks** adapter — deterministic blocking on the Codex hook surfaces, lifting the long-standing roadmap item now that OpenAI ships a stable Codex hook API.

### Added

- **Codex native-hooks installer** — `fscar init --adapter codex` now registers the single fscars entrypoint as a native `command` hook in `.codex/hooks.json` for every parity event (`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop`), with a `commandWindows` override for Windows. On the surfaces Codex supports, `PreToolUse` can deny a `Bash` / `apply_patch` / MCP call before it runs (`hookSpecificOutput.permissionDecision: "deny"`). The `AGENTS.md` block is kept as an operational fallback and audit contract; the manifest (`.codex/fscars.json`) now reports `"mode": "native-hooks"`.
- **`fscar doctor --adapter codex`** — validates that `.codex/hooks.json` registers the fscars entrypoint for every parity event, that the manifest is in native-hooks mode, and that the `AGENTS.md` notes are present. `--adapter claude_code` remains the default.
- `apply_patch` payloads are normalized to the `Edit` tool with the first touched file path extracted, so existing Write/Edit-scoped cookbook scars fire on Codex file edits.

### Changed

- `Adapter.emit_output(output)` → `Adapter.emit_output(output, payload=None)`. The Codex adapter uses the originating event to pick its response shape (`permissionDecision` on `PreToolUse`, `decision: "block"` + top-level `reason` as feedback elsewhere, `additionalContext` otherwise) and echoes `hookEventName`. The Claude Code adapter accepts the argument and is behavior-unchanged; `run_hook` passes the payload through.

### Fixed

- `fscar dashboard --brand` now fails with a clear error message instead of an unhandled exception when the palette file is unreadable, not UTF-8, not valid JSON, or not a JSON object (catches the three orthogonal file/JSON error branches plus a shape check).

### Tests

- Added an end-to-end `fscar audit --classifiers MODULE:FUNC` test (Capa 4 runs over real opportunities, not the no-op path) plus two `--brand` rejection tests for the defensive validation.
- New Codex coverage: official `Bash` / `apply_patch` / MCP payload parsing, per-event emit (deny vs feedback vs context), native `hooks.json` registration + idempotency + foreign-hook preservation across install/uninstall, `doctor --adapter codex`, and a `run_hook --adapter codex` end-to-end over an `apply_patch` write.

### Acknowledgments

- OpenAI for the [Codex hooks API](https://developers.openai.com/codex/hooks), which lifted this from a roadmap item to a shipped adapter.

### Known limitations

- Codex `PreToolUse` is a guardrail, not a complete boundary: it does not intercept every shell path yet, and WebSearch / other non-shell, non-MCP tools are not intercepted. Non-managed command hooks must be trusted once via `/hooks` in the Codex CLI before they run. fscars registers a catch-all hook (no `matcher`) per event and lets the engine filter per scar.

## [0.3.0] — 2026-06-02

Codex instruction-mode adapter + cross-platform install coverage.

### Added

- **Codex instruction-mode installer** — `fscar init --adapter codex` now writes an idempotent `AGENTS.md` block plus `.codex/fscars.json`, registers the `codex` run-hook adapter name, and documents the tested rollout plan in `docs/codex_integration_plan.md`. Native Codex pre-tool blocking remains a roadmap item until a stable hook API is available.

### Fixed

- `mypy fscars` now passes under the repository strict configuration by adding explicit JSON-row types across the validation, dashboard, IO, adapter, and hook-entrypoint modules.
- `fscar init` no longer mangles its "wired hook entry" message on Windows. The relative descriptor was run through `pathlib` (`project_root / wired`), which rewrote the `/` in `.codex/fscars.json` to `\` and broke `test_init_codex_wires_agents_and_manifest` on every Windows CI job (macOS and Linux passed because their separator is already `/`); the descriptor is now echoed verbatim.

### Tests

- Added `tests/cli/test_init_claude_code.py` so the default `claude_code` install path is exercised end-to-end through the CLI across the macOS / Linux / Windows matrix, matching the existing Codex coverage and guarding against the path-separator regression on every adapter.

### Acknowledgments

- The Codex instruction-mode adapter (`fscars/adapters/codex/`, [#6](https://github.com/VDP89/fscars/pull/6)) was designed and implemented by **OpenAI Codex**, which mapped out and built its own integration path into fscars — the `AGENTS.md` install block, the `.codex/fscars.json` manifest, and the rollout plan in `docs/codex_integration_plan.md`. fscars is built and maintained at **[DG Ingeniería SRL](https://dgingenieriasrl.com)** by **[Victor Del Puerto](https://victordelpuerto.com)**. See [CONTRIBUTORS.md](CONTRIBUTORS.md).

## [0.2.0] — 2026-05-26

Validation layers + dashboard + CLI pipeline. Spun out of seven weeks of
production operation at DG Ingenieria SRL.

### Added

- **`fscars.validation`** — three-tier loop for turning observed
  opportunities into auditable outcomes:
  - **Capa 4** (`fscars.validation.rules`) — deterministic per-scar rules
    classifier with `RulesEngine`, `apply_decisions`, `summarize`, and a
    reference `line_count_classifier` to copy-paste against.
  - **Capa 3** (`fscars.validation.llm`) — `LLMClassifier` that shells out
    to the local `claude` CLI via `subprocess.run` with UTF-8 + replace
    error handling and `shutil.which` shim resolution (Windows-safe);
    configurable model, confidence threshold, prompt template, and
    `ThreadPoolExecutor` workers. `apply_verdict` writes the decision back
    to the opportunity row, gating on threshold.
  - **Capa 5** (`fscars.validation.cross_link`) — `cross_link_fires_opps`
    pairs observed opportunities with actual fires by `(scar_id,
    session_id, timestamp window, filename)`; `real_coverage` reports
    matched / missed / coverage per scar.
  - **Outcome marker** (`fscars.validation.outcome`) — `OutcomeMarker`
    classifies and applies retroactive fire outcomes
    (`error_prevented`, `false_positive`, `error_repeated`,
    `error_despite_fire`, `unknown`), with a `mark_manually` path that
    flags rows as human-reviewed.
- **`fscars.io.safe_jsonl.safe_save_jsonl`** — file-locked atomic JSONL
  writes with field-level merge by `event_id` for concurrent pipeline
  safety. Stale locks (>120s) are auto-broken so a crashed writer cannot
  deadlock the pipeline.
- **`fscars.dashboard`** — markdown + self-contained HTML metrics
  dashboard with parametric `BRAND_COLORS` palette (`DEFAULT_BRAND` ships
  a neutral slate/blue scheme), period filtering (`all / 7d / 30d / 90d`),
  per-scar table, health flags, and LLM-cost estimation.
- **`fscars.core.opp_log`** — `read_opps`, `save_opps`, `log_opportunity`
  helpers that mirror `fscars.core.log`. `StoreLayout` now exposes
  `opps_file` at `.fscars/logs/opportunities.jsonl`.
- **CLI commands**: `fscar validate` runs Capa 4 over opportunities (with
  optional `--classifiers MODULE:FUNC` extension point); `fscar
  dashboard` renders the metrics summary; `fscar audit` chains
  validate → cross-link → dashboard end to end.
- **Cookbook**: `cookbook/scars/import_aware_imports.py` — AST-based
  detection of edits that actually import a watched package, plus a
  disabled example (`DocxImportReminderScar`) showing the pipeline-path +
  usage-hint escape hatch. Generalised from the production fix to a v1
  hook that had a 100% false-positive rate.

### Changed

- `README.md` — new "Validation layers" section and updated command table.
- `pyproject.toml` — version bumped 0.1.0 → 0.2.0.

### Tests

- 96 new tests covering `io.safe_jsonl`, every `validation` submodule, the
  dashboard renderer, opportunity log, CLI smoke tests for the three new
  commands (with a regression for `FireRecord.event_id` UUID JSON
  serialisation), and the import-aware cookbook scar. Coverage on the new
  modules: 90% global, 79%+ per module.

### Acknowledgments

The validation layer architecture in this release was developed and
validated in production at **[DG Ingenieria SRL](https://dgingenieriasrl.com)**
([Victor Del Puerto](https://victordelpuerto.com)) during May 2026: seven
weeks of operation across 915 fires and 3,785 captured opportunities, with
five bugs of instrumentation caught and patched along the way. The runtime
that produced the data set lives in the DG operator workspace; only the
domain-neutral abstractions (the engine, IO, classifier shapes, dashboard
renderer, and AST-aware hook template) are released here, free of any
project-specific paths or content.

## [0.1.0] — 2026-05-08

Initial alpha. Bootstrapped during a single session at DG Ingenieria SRL.

### Added

- Core package: `payload`, `scar`, `fire`, `log`, `engine`, `store` (Pydantic v2 models).
- Single hook entrypoint: `python -m fscars.run_hook` — replaces per-scar hook scripts.
- Claude Code adapter: parses Claude Code stdin, emits `hookSpecificOutput`,
  installs / uninstalls `.claude/settings.json` entries idempotently.
- CLI (Typer): `init`, `list`, `log`, `stats`, `disable`, `doctor`.
- Cookbook with 5 starter scars (sanitized abstractions of patterns from the
  Lucy Syndrome production case):
  - `large-write-review`
  - `utc-timestamps`
  - `csv-encoding`
  - `avoid-negative-framing`
  - `subagent-coverage-report`
- Pytest test suite covering payload, scar base, log, engine dispatch,
  Claude Code adapter, run_hook entrypoint, and all 5 cookbook scars.
- Apache 2.0 license + README + CHANGELOG + CONTRIBUTING + BRAND.
- GitHub Actions CI workflow (lint + tests on Linux/macOS/Windows × Py 3.10–3.12).

### Notes

- Versioned schema for `fires.jsonl` (`schema_version: 1`) so future readers
  can migrate older entries deterministically.
- Logging is silent on failure by design: a logging error must never break
  the host harness.
- Engine swallows scar exceptions for the same reason — a buggy scar in the
  registry does not crash the dispatch.

[Unreleased]: https://github.com/Vdp89/fscars/compare/v0.12.0...HEAD
[0.12.0]: https://github.com/Vdp89/fscars/releases/tag/v0.12.0
[0.11.0]: https://github.com/Vdp89/fscars/releases/tag/v0.11.0
[0.10.0]: https://github.com/Vdp89/fscars/releases/tag/v0.10.0
[0.2.0]: https://github.com/Vdp89/fscars/releases/tag/v0.2.0
[0.1.0]: https://github.com/Vdp89/fscars/releases/tag/v0.1.0
