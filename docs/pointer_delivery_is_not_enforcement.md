# Pointer delivery is not enforcement

A scar that names a file delivers a pointer. Whether the agent then opens the file is a decision the model still makes, and whether it acts on what it read is a further one. fscars 0.10 measures the first of those decisions and filters the prompts on which it should never have been asked.

The design comes from a five-month measurement of a memory recall hook running inside a working engineering practice: *Injected Recommendations Are Not Enforcement: A Blind Census of Pointer Relevance and Pointer Use in a Failure-Derived Constraint System* (Del Puerto, 2026, [doi:10.5281/zenodo.22709602](https://doi.org/10.5281/zenodo.22709602)). All 1,234 hash-verified firings of the hook were judged blind on one question, was any recommended pointer relevant, and a deterministic pass over session transcripts recorded whether any recommended file was read afterwards.

## What the census found

| Link in the chain | Measured | Value (human prompts) |
| --- | --- | --- |
| Trigger fired on a harness-written prompt | form: first characters of the prompt | 234 of 535 before the filter (43.7 %), 0 of 699 after |
| Pointer delivered | mechanical | every firing |
| Pointer relevant | blind judgment, single model, fixed-seed re-check κ 0.837 | 683 of 1,000 (68.3 %) |
| Some recommended file read afterwards (post-filter window) | mechanical, lax | 123 of 471 relevant pointers (26.1 %) |
| The relevant file itself read afterwards | mechanical | 111 of 471 (23.6 %) |
| A recommended file read when the pointer was *not* relevant (control) | mechanical | 25 of 228 (11.0 %) |
| Corrective action applied | not measured | no data |

Reading was associated with the pointer being right (2.4 times the control rate), but three quarters of relevant pointers were followed by no read at all. The trigger is enforced; the reading is a decision.

## What fscars does with it

**Harness-written prompts are filtered before any scar runs.** A `UserPromptSubmit` whose prompt starts with `<task-notification>` or `<scheduled-task` was written by the harness (a background job notification, a scheduled task's output), not by a person. The engine consults no scar for it and logs nothing. The test is the first characters of the prompt after leading whitespace, so anyone holding a log can reproduce the count. Override the markers with the environment variable `FSCARS_AUTOMATIC_PROMPT_PREFIXES` (comma-separated; an empty string disables the filter) or, in code, `engine.run(..., automatic_prompt_prefixes=(...))`.

**A scar can declare what it pointed at.** `ScarOutput(recommended=("notes/a.md", ...))` records the names on the fire (`FireRecord.recommended`). The starter `recall_pointer.py` does this: it matches the operator's prompt against `.fscars/index.md`, one note per line, and injects the names of the closest entries. Names only; the content is never loaded by the scar.

**Reads are logged.** Every `PostToolUse` of a read tool (`Read` in Claude Code) appends one line to `.fscars/logs/reads.jsonl`: timestamp, session, normalized path. This happens whether or not any scar matched.

**`fscar pointers` joins the two.** Per scar, it reports how many fires carried pointers, how many were followed by a read of any recommended file later in the same session, the resulting rate over fires whose session has read events at all, and the files most often recommended and never opened. Fires from sessions with no read events are shown separately and do not feed the never-opened list: "no signal" and "not read" are different facts, and only the second is a finding. The metric is per fire: one read credits every earlier fire of that session that named the file. A fire whose output never reached the agent (a scar that set `recommended` but emitted no context) is not a pointer fire. The recall starter stores the first 60 characters of the matching prompt on the fire as `trigger_match`; override that method if your log should not hold prompt text.

## What the numbers mean and do not mean

The read rate is *lax*: any recommended file counts, whichever of them it was. It bounds the loss between delivery and loading. It does not say whether the pointer was right, which is a judgment; the paper describes one way to make that judgment defensible (every row, one question, blind to outcome, with a fixed-seed consistency check). It does not say whether the correction was then applied; nobody has measured that link yet, and this package does not claim to.

If the read rate for a scar is low and the pointers are right, the fix is on the mechanism, not on the wording: either inject the content itself instead of the name, or make the next step block until the file has been opened. A name in the context is information. Behaviour needs a constraint.

## Adapter note

Claude Code exposes file reads as a `Read` tool with `file_path` in
`tool_input`. Codex exposes shell and unified-exec calls to hooks as `Bash`, so
its adapter now derives read events from a deliberately small command
whitelist: `cat`, `head`, `tail`, `less`, read-only `sed -n`, `rg` / `grep`
with exactly one explicit file, and PowerShell `Get-Content` when the payload
has a Windows `cwd`. Relative paths are resolved against that `cwd`; quoted
paths with spaces and Windows paths are supported. A first pipeline stage is
credited only when every downstream stage is one of seven content pass-through
commands; aggregators and other sinks produce no read signal.

The documented `hook_event_name: "PostToolUse"` shape identifies a native
payload. Its string `tool_response` must contain output, and known shell failure
signatures on the first output line are rejected even without a structured exit
status. Local candidates must also be regular, readable files at hook time,
which filters missing targets and directories; UNC paths deliberately skip the
synchronous filesystem stat. An unrecognized failure that names an otherwise
readable local file remains indistinguishable from a successful read at this
observational boundary.

This is a precision-first signal, not a shell parser. Redirection, command
chains, globbing, recursion, command substitution, `python -c`, `sed -i`,
unsupported options, and ambiguous paths produce no read event. `apply_patch`
remains a write, not a read. A missed read leaves a fire in "no read signal";
an uncertain command is never credited as a pointer follow-through. See
[codex_integration_plan.md](codex_integration_plan.md).
