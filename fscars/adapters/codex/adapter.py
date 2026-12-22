"""Codex adapter — OpenAI's Codex coding agent.

Codex now exposes a native hook contract (``~/.codex/hooks.json`` or a repo
``.codex/hooks.json``) with the same matcher-group shape Claude Code uses.
``install`` registers a single fscars entrypoint as a native ``command`` hook
for every parity event, so scars can block deterministically on the surfaces
Codex supports. Two deny surfaces are wired: ``PreToolUse`` (deny a
``Bash``/``apply_patch``/MCP call before it runs) and ``PermissionRequest``
(the dedicated approval surface — a scar's ``deny`` keeps the request from
being approved). The ``AGENTS.md`` block is kept as an operational fallback and
audit-loop contract, not the primary mechanism.

Reference: https://developers.openai.com/codex/hooks

Limitations carried from upstream: Codex ``PreToolUse`` is a guardrail, not a
complete boundary — it does not intercept every shell path yet, and WebSearch
and other non-shell/non-MCP tools are not intercepted. Non-managed command
hooks must be trusted once via ``/hooks`` in the Codex CLI before they run.
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
import re
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fscars.adapters.base import Adapter
from fscars.core.payload import AUTOMATIC_PROMPT_PREFIXES, HookEventType, HookPayload
from fscars.core.reads import normalize_path
from fscars.core.scar import ScarOutput

_CODEX_TO_CANONICAL = {
    "SessionStart": HookEventType.SESSION_START,
    "SessionEnd": HookEventType.SESSION_END,
    "UserPromptSubmit": HookEventType.USER_PROMPT_SUBMIT,
    "PreToolUse": HookEventType.PRE_TOOL_USE,
    "PostToolUse": HookEventType.POST_TOOL_USE,
    "PermissionRequest": HookEventType.PERMISSION_REQUEST,
    "Stop": HookEventType.STOP,
    "SubagentStart": HookEventType.SUBAGENT_START,
    "SubagentStop": HookEventType.SUBAGENT_STOP,
    "PreCompact": HookEventType.PRE_COMPACT,
    "PostCompact": HookEventType.POST_COMPACT,
    "Notification": HookEventType.NOTIFICATION,
    # Lowercase aliases are convenient for wrapper scripts and tests.
    "session_start": HookEventType.SESSION_START,
    "session_end": HookEventType.SESSION_END,
    "user_prompt_submit": HookEventType.USER_PROMPT_SUBMIT,
    "pre_tool_use": HookEventType.PRE_TOOL_USE,
    "post_tool_use": HookEventType.POST_TOOL_USE,
    "permission_request": HookEventType.PERMISSION_REQUEST,
    "stop": HookEventType.STOP,
    "subagent_start": HookEventType.SUBAGENT_START,
    "subagent_stop": HookEventType.SUBAGENT_STOP,
    "pre_compact": HookEventType.PRE_COMPACT,
    "post_compact": HookEventType.POST_COMPACT,
    "notification": HookEventType.NOTIFICATION,
}

# Codex edits files through `apply_patch`. The cookbook scars target the
# Write/Edit tool names, so we present apply_patch as "Edit" while keeping the
# original Codex tool name in `raw`.
_APPLY_PATCH_NAMES = {"apply_patch", "applyPatch"}

# Codex's own context layer emits completed subagent results as a user-role
# fragment with this marker. The two shared markers remain for compatibility
# with harnesses already covered by the engine default.
# Source: https://github.com/openai/codex/blob/main/
# codex-rs/core/src/context/subagent_notification.rs
CODEX_AUTOMATIC_PROMPT_PREFIXES: tuple[str, ...] = (
    *AUTOMATIC_PROMPT_PREFIXES,
    "<subagent_notification>",
)

# Official Codex hooks expose shell commands and unified exec as canonical
# `Bash`. Lowercase/wrapper aliases keep direct adapter use compatible without
# changing the strict command grammar below.
_CODEX_SHELL_NAMES = frozenset({"bash", "shell", "exec_command"})
_WINDOWS_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SED_PRINT_RE = re.compile(
    r"\s*(?:(?:\d+|\$)(?:\s*,\s*(?:\d+|\$))?)?\s*p\s*"
)

_CAT_FLAGS = frozenset(
    {
        "-a",
        "-b",
        "-e",
        "-n",
        "-s",
        "-t",
        "-u",
        "-v",
        "--number",
        "--number-nonblank",
        "--show-all",
        "--show-ends",
        "--show-nonprinting",
        "--show-tabs",
        "--squeeze-blank",
    }
)
_HEAD_TAIL_FLAGS = frozenset({"-q", "-v", "--quiet", "--silent", "--verbose"})
_HEAD_TAIL_VALUE_OPTIONS = frozenset({"-c", "-n", "--bytes", "--lines"})
_LESS_FLAGS = frozenset(
    {
        "-f",
        "-n",
        "-r",
        "-s",
        "--chop-long-lines",
        "--line-numbers",
        "--no-init",
        "--quit-if-one-screen",
        "--raw-control-chars",
    }
)
_SEARCH_FLAGS_BY_TOOL = {
    "rg": frozenset(
        {
            "--case-sensitive",
            "--fixed-strings",
            "--ignore-case",
            "--invert-match",
            "--line-number",
            "--line-regexp",
            "--no-heading",
            "--no-line-number",
            "--smart-case",
            "--with-filename",
            "--word-regexp",
        }
    ),
    "grep": frozenset(
        {
            "--fixed-strings",
            "--ignore-case",
            "--invert-match",
            "--line-number",
            "--line-regexp",
            "--with-filename",
            "--word-regexp",
        }
    ),
}
_SEARCH_SHORT_FLAGS_BY_TOOL = {
    "rg": frozenset("FHINPinSsvwx"),
    "grep": frozenset("EFHPhinsvwx"),
}
_SEARCH_VALUE_OPTIONS = frozenset(
    {"--after-context", "--before-context", "--context", "--max-count"}
)
_PIPELINE_PASSTHROUGH_COMMANDS = frozenset(
    {"head", "tail", "less", "more", "cat", "tee", "nl"}
)
_SHELL_FAILURE_FRAGMENTS = (
    "is not recognized as the name of a cmdlet",
    "command not found",
    "parameter cannot be found",
    "no such file or directory",
)


def _pipeline_stages(command: str) -> list[str] | None:
    """Return every simple pipeline stage, or ``None`` for unsafe syntax."""
    stages: list[str] = []
    start = 0
    quote = ""
    for index, char in enumerate(command):
        if quote:
            if char == quote:
                quote = ""
            continue
        if char in ("'", '"'):
            quote = char
        elif char == "|":
            stage = command[start:index].strip()
            if not stage:
                return None
            stages.append(stage)
            start = index + 1
        elif char in ";>&<`\r\n" or (
            char == "#" and (index == 0 or command[index - 1].isspace())
        ):
            return None
    if quote:
        return None
    stage = command[start:].strip()
    if not stage:
        return None
    stages.append(stage)
    return stages


def _native_post_tool_payload(payload: HookPayload) -> bool:
    """Identify the documented native payload by its event shape."""
    return (
        isinstance(payload.raw, dict)
        and payload.raw.get("hook_event_name") == "PostToolUse"
    )


def _native_response_failed(payload: HookPayload) -> bool:
    """Fail closed when no output, or an obvious shell error, reached Codex."""
    response = payload.raw.get("tool_response")
    if not isinstance(response, str) or not response.strip():
        return True
    first_line = response.lstrip().splitlines()[0].casefold()
    return any(fragment in first_line for fragment in _SHELL_FAILURE_FRAGMENTS)


def _is_unc_path(path: str) -> bool:
    return path.startswith(("\\\\", "//"))


def _shell_tokens(command: str) -> list[str] | None:
    """Tokenize whitespace and simple single/double quotes, preserving backslashes."""
    tokens: list[str] = []
    current: list[str] = []
    quote = ""
    started = False
    for char in command:
        if quote:
            if char == quote:
                quote = ""
            else:
                current.append(char)
            started = True
            continue
        if char in ("'", '"'):
            quote = char
            started = True
        elif char.isspace():
            if started:
                tokens.append("".join(current))
                current = []
                started = False
        else:
            current.append(char)
            started = True
    if quote:
        return None
    if started:
        tokens.append("".join(current))
    return tokens


def _command_name(token: str) -> str:
    name = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _simple_reader_paths(name: str, args: list[str]) -> list[str]:
    paths: list[str] = []
    options = True
    for arg in args:
        if options and arg == "--":
            options = False
        elif options and arg.startswith(("-", "+")):
            if name == "cat" and arg.lower() in _CAT_FLAGS:
                continue
            if name == "cat" and len(arg) > 2 and set(arg[1:].lower()) <= set("abenstuv"):
                continue
            if name == "less" and arg.lower() in _LESS_FLAGS:
                continue
            return []
        else:
            paths.append(arg)
    return paths


def _head_tail_paths(args: list[str]) -> list[str]:
    paths: list[str] = []
    options = True
    index = 0
    while index < len(args):
        arg = args[index]
        lower = arg.lower()
        if options and arg == "--":
            options = False
        elif options and lower in _HEAD_TAIL_FLAGS:
            pass
        elif options and lower in _HEAD_TAIL_VALUE_OPTIONS:
            index += 1
            if index >= len(args) or not re.fullmatch(r"[+-]?\d+", args[index]):
                return []
        elif options and (
            re.fullmatch(r"-[cn][+-]?\d+", lower)
            or re.fullmatch(r"-\d+", lower)
            or re.fullmatch(r"--(?:bytes|lines)=[+-]?\d+", lower)
        ):
            pass
        elif options and arg.startswith(("-", "+")):
            return []
        else:
            paths.append(arg)
        index += 1
    return paths


def _sed_paths(args: list[str]) -> list[str]:
    quiet = False
    scripts: list[str] = []
    positional: list[str] = []
    options = True
    index = 0
    while index < len(args):
        arg = args[index]
        lower = arg.lower()
        if options and arg == "--":
            options = False
        elif options and lower in ("-n", "--quiet", "--silent"):
            quiet = True
        elif options and lower in ("-e", "--expression"):
            index += 1
            if index >= len(args):
                return []
            scripts.append(args[index])
        elif options and lower.startswith("--expression="):
            scripts.append(arg.split("=", 1)[1])
        elif options and arg.startswith("-"):
            # Includes every in-place form (`-i`, `-i.bak`, `--in-place`).
            return []
        else:
            positional.append(arg)
        index += 1

    if not quiet:
        return []
    if not scripts:
        if not positional:
            return []
        scripts = [positional.pop(0)]
    if len(scripts) != 1 or _SED_PRINT_RE.fullmatch(scripts[0]) is None:
        return []
    return positional


def _search_paths(name: str, args: list[str]) -> list[str]:
    explicit_patterns = 0
    positional: list[str] = []
    options = True
    index = 0
    while index < len(args):
        arg = args[index]
        if options and arg == "--":
            options = False
        elif options and arg in ("-e", "--regexp"):
            index += 1
            if index >= len(args):
                return []
            explicit_patterns += 1
        elif options and arg.startswith("--regexp="):
            explicit_patterns += 1
        elif options and arg in _SEARCH_FLAGS_BY_TOOL[name]:
            pass
        elif options and (arg in _SEARCH_VALUE_OPTIONS or arg in ("-A", "-B", "-C", "-m")):
            index += 1
            if index >= len(args) or not re.fullmatch(r"\d+", args[index]):
                return []
        elif options and re.fullmatch(r"-(?:[ABC]|m)\d+", arg):
            pass
        elif options and arg.startswith("-"):
            short = arg[1:]
            if not short or not set(short) <= _SEARCH_SHORT_FLAGS_BY_TOOL[name]:
                return []
        else:
            positional.append(arg)
        index += 1

    if explicit_patterns:
        return positional if len(positional) == 1 else []
    return [positional[1]] if len(positional) == 2 else []


def _get_content_paths(args: list[str]) -> list[str]:
    paths: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        lower = arg.lower()
        if lower in ("-literalpath", "-path"):
            index += 1
            if index >= len(args):
                return []
            paths.append(args[index])
        elif lower in ("-raw", "-force"):
            pass
        elif lower in ("-encoding", "-readcount", "-tail", "-totalcount"):
            index += 1
            if index >= len(args):
                return []
        elif arg.startswith("-"):
            return []
        else:
            paths.append(arg)
        index += 1
    return paths


def _safe_path(path: str) -> bool:
    if not path or path in (".", "..", "-") or path.startswith("-"):
        return False
    if path.endswith(("/", "\\")):
        return False
    return not any(char in path for char in "*?[]{}$%~!;|><`\r\n,")


def _resolved_native_path(path: str, cwd: str) -> str:
    """Resolve a supported path without changing its case or separator style."""
    if not _safe_path(path):
        return ""
    windows_cwd = bool(_WINDOWS_ABSOLUTE_RE.match(cwd) or cwd.startswith("\\\\"))
    windows_path = bool(_WINDOWS_ABSOLUTE_RE.match(path) or path.startswith("\\\\"))
    if windows_path:
        resolved = ntpath.normpath(path)
    elif path.startswith("/"):
        resolved = posixpath.normpath(path)
    elif not cwd:
        return ""
    elif windows_cwd:
        resolved = ntpath.normpath(ntpath.join(cwd, path))
    else:
        if "\\" in path:
            # Unquoted backslashes are escapes in POSIX shell, not separators.
            return ""
        resolved = posixpath.normpath(posixpath.join(cwd, path))
    return resolved


# `*** Add File: path`, `*** Update File: path`, `*** Delete File: path`
_PATCH_PATH_RE = re.compile(
    r"^\*\*\*\s+(?:Add|Update|Delete)\s+File:\s+(.+?)\s*$",
    re.MULTILINE,
)


class CodexAdapter(Adapter):
    """Adapter for OpenAI Codex with native hook support.

    * ``install``/``uninstall`` register a native ``command`` hook in
      ``.codex/hooks.json`` and keep an ``AGENTS.md`` operating block as a
      fallback/audit contract.
    * ``parse_stdin``/``emit_output`` implement the Codex hook payload and the
      Codex response schema (``permissionDecision``/``additionalContext``).
    """

    name = "codex"
    automatic_prompt_prefixes = CODEX_AUTOMATIC_PROMPT_PREFIXES

    AGENTS_FILE = "AGENTS.md"
    MANIFEST_FILE = ".codex/fscars.json"
    HOOKS_FILE = ".codex/hooks.json"
    HOOK_COMMAND = "python -m fscars.run_hook --adapter codex"
    HOOK_COMMAND_WINDOWS = "py -3 -m fscars.run_hook --adapter codex"
    STATUS_MESSAGE = "fscars functional-scar check"
    BLOCK_START = "<!-- fscars:codex:start -->"
    BLOCK_END = "<!-- fscars:codex:end -->"

    # Same five surfaces the Claude Code adapter wires.
    WANTED_EVENTS: tuple[str, ...] = (
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PermissionRequest",
        "Stop",
        "SubagentStart",
        "SubagentStop",
        "PreCompact",
        "PostCompact",
    )

    # ------------------------------------------------------------------
    # Hook-facing contract
    # ------------------------------------------------------------------

    def read_paths(self, payload: HookPayload) -> list[str]:
        """Derive files whose content a completed, whitelisted shell read exposed.

        The first stage is credited only when every later pipeline stage is a
        whitelisted pass-through. Ambiguous shell syntax, redirection, globbing,
        command substitution, recursive search and unsupported options all fail
        closed to no read signal. Native PostToolUse payloads also require output
        to have reached the transcript and local candidates to still be regular,
        readable files before telemetry is emitted.
        """
        if payload.event_type != HookEventType.POST_TOOL_USE:
            return []
        tool_name = payload.tool_name
        if not isinstance(tool_name, str) or tool_name.lower() not in _CODEX_SHELL_NAMES:
            return super().read_paths(payload)
        command = payload.tool_input.get("command")
        if not isinstance(command, str):
            return []
        command = command.strip()
        if not command:
            return []

        try:
            native_payload = _native_post_tool_payload(payload)
            if native_payload and _native_response_failed(payload):
                return []

            stages = _pipeline_stages(command)
            if not stages:
                return []
            for downstream in stages[1:]:
                downstream_tokens = _shell_tokens(downstream)
                if (
                    not downstream_tokens
                    or _command_name(downstream_tokens[0])
                    not in _PIPELINE_PASSTHROUGH_COMMANDS
                ):
                    return []

            tokens = _shell_tokens(stages[0])
            if not tokens:
                return []
            name = _command_name(tokens[0])
            args = tokens[1:]
            if name in ("cat", "less"):
                raw_paths = _simple_reader_paths(name, args)
            elif name in ("head", "tail"):
                raw_paths = _head_tail_paths(args)
            elif name == "sed":
                raw_paths = _sed_paths(args)
            elif name in ("rg", "grep"):
                raw_paths = _search_paths(name, args)
            elif name in ("get-content", "gc") and (
                _WINDOWS_ABSOLUTE_RE.match(payload.cwd) or payload.cwd.startswith("\\\\")
            ):
                raw_paths = _get_content_paths(args)
            else:
                return []

            resolved: list[str] = []
            for raw_path in raw_paths:
                native_path = _resolved_native_path(raw_path, payload.cwd)
                if not native_path:
                    return []
                if native_payload and not _is_unc_path(native_path):
                    try:
                        if not Path(native_path).is_file() or not os.access(native_path, os.R_OK):
                            continue
                    except OSError:
                        continue
                path = normalize_path(native_path)
                if path not in resolved:
                    resolved.append(path)
            return resolved
        except Exception:
            # Telemetry must never change the host's outcome.
            return []

    def parse_stdin(self, raw: dict[str, Any]) -> HookPayload | None:
        """Convert a Codex hook JSON payload to a normalized HookPayload."""
        if not isinstance(raw, dict):
            return None
        event_name = (
            raw.get("hook_event_name")
            or raw.get("event")
            or raw.get("hookEventName")
            or raw.get("type")
            or ""
        )
        canonical = _CODEX_TO_CANONICAL.get(str(event_name))
        if canonical is None:
            return None

        tool_name = raw.get("tool_name") or raw.get("toolName")
        tool_input_raw = raw.get("tool_input") or raw.get("toolInput") or {}
        tool_input = dict(tool_input_raw) if isinstance(tool_input_raw, dict) else {}

        # Surface a concrete file_path so path-scoped scars can match, and bridge
        # apply_patch into the Write/Edit world the cross-platform cookbook scars
        # expect. The rename is skipped for PermissionRequest: that surface is
        # Codex-specific, so a scar there matches on Codex's canonical tool name
        # (`apply_patch`) — renaming it to "Edit" would make tool_matchers
        # =("apply_patch",) silently miss.
        if isinstance(tool_name, str) and tool_name in _APPLY_PATCH_NAMES:
            patched = self._first_patched_path(tool_input)
            if patched and not tool_input.get("file_path"):
                tool_input["file_path"] = patched
            if canonical != HookEventType.PERMISSION_REQUEST:
                tool_name = "Edit"

        try:
            return HookPayload(
                event_type=canonical,
                tool_name=tool_name,
                tool_input=tool_input,
                prompt=raw.get("prompt"),
                cwd=raw.get("cwd") or raw.get("workspace") or "",
                session_id=raw.get("session_id") or raw.get("sessionId") or "",
                raw=raw,
            )
        except Exception:
            return None

    @staticmethod
    def _first_patched_path(tool_input: dict[str, Any]) -> str:
        """Pull the first file path out of an apply_patch payload."""
        patch = tool_input.get("command") or tool_input.get("patch") or tool_input.get("input")
        if not patch:
            return ""
        match = _PATCH_PATH_RE.search(str(patch))
        return match.group(1).strip() if match else ""

    def emit_output(self, output: ScarOutput, payload: HookPayload | None = None) -> str:
        """Serialize ScarOutput in Codex's native hook response schema.

        * ``PermissionRequest`` block → nested ``decision: {"behavior": "deny",
          "message": ...}`` (the dedicated approval surface; any matching hook's
          ``deny`` wins). fscars never returns ``allow`` — that would suppress
          the user's approval prompt, which is not a scar's call to make — so a
          non-blocking PermissionRequest emits nothing.
        * ``PreToolUse`` block → ``permissionDecision: "deny"`` (the call is
          denied before it runs).
        * ``SubagentStop`` block → top-level ``decision: "block"`` + ``reason``
          only (its output schema is ``additionalProperties: false`` with no
          ``hookSpecificOutput``); ``systemMessage`` is the surface's only context
          channel. ``Stop`` shares this shape.
        * ``SubagentStart`` → context only: ``hookSpecificOutput.additionalContext``
          + ``systemMessage``; its schema has no ``decision``, so it cannot block.
        * ``PreCompact`` / ``PostCompact`` → context only via top-level
          ``systemMessage`` (their schema forbids ``hookSpecificOutput``,
          ``additionalContext`` and ``decision``).
        * Any other event block → ``decision: "block"`` feedback with the
          originating event echoed in ``hookSpecificOutput``; the tool already ran.
        * Non-blocking context is injected via ``additionalContext``.

        The JSON carries the decision: ``run_hook`` always exits 0 for Codex.
        """
        if output.is_empty:
            return "{}"

        event_type = payload.event_type if payload is not None else HookEventType.PRE_TOOL_USE
        event_name = event_type.value

        if event_type == HookEventType.PERMISSION_REQUEST:
            if not output.block:
                # Deny-or-nothing: stay silent so Codex's normal approval flow
                # is untouched (no `allow`, no context injection on this surface).
                return "{}"
            message = (
                output.additional_context
                or output.system_message
                or "fscars: blocked by a functional scar."
            )
            decision_result: dict[str, Any] = {
                "hookSpecificOutput": {
                    "hookEventName": event_name,
                    "decision": {"behavior": "deny", "message": message},
                }
            }
            if output.system_message:
                decision_result["systemMessage"] = output.system_message
            return json.dumps(decision_result, ensure_ascii=False)

        if event_type in (HookEventType.SUBAGENT_STOP, HookEventType.STOP):
            # Strict output schemas (additionalProperties: false, NO
            # hookSpecificOutput): only top-level fields are valid. A block uses
            # decision/reason; systemMessage is the surface's only context channel.
            # See codex-rs/hooks/schema/generated/subagent-stop.command.output.schema.json
            # and stop.command.output.schema.json
            stop_result: dict[str, Any] = {}
            if output.block:
                stop_result["decision"] = "block"
                stop_result["reason"] = (
                    output.additional_context
                    or output.system_message
                    or "fscars: blocked by a functional scar."
                )
            surface_message = output.system_message or (
                "" if output.block else output.additional_context
            )
            if surface_message:
                stop_result["systemMessage"] = surface_message
            return json.dumps(stop_result, ensure_ascii=False) if stop_result else "{}"

        if event_type == HookEventType.SUBAGENT_START:
            # Context-injection only. Schema allows hookSpecificOutput
            # .additionalContext + systemMessage but NO decision — a scar here
            # cannot block. See subagent-start.command.output.schema.json
            start_result: dict[str, Any] = {}
            if output.additional_context:
                start_result["hookSpecificOutput"] = {
                    "hookEventName": event_name,
                    "additionalContext": output.additional_context,
                }
            if output.system_message:
                start_result["systemMessage"] = output.system_message
            return json.dumps(start_result, ensure_ascii=False) if start_result else "{}"

        if event_type in (HookEventType.PRE_COMPACT, HookEventType.POST_COMPACT):
            # Strictest schema: only continue/stopReason/suppressOutput/
            # systemMessage — NO hookSpecificOutput, NO additionalContext, NO
            # decision. systemMessage is the only context channel; a scar here
            # cannot block. See pre-compact/post-compact output schemas.
            message = output.system_message or output.additional_context
            return (
                json.dumps({"systemMessage": message}, ensure_ascii=False)
                if message
                else "{}"
            )

        is_pre_tool = event_type == HookEventType.PRE_TOOL_USE

        hook_specific: dict[str, Any] = {"hookEventName": event_name}
        result: dict[str, Any] = {}

        if output.block:
            if is_pre_tool:
                hook_specific["permissionDecision"] = "deny"
                hook_specific["permissionDecisionReason"] = (
                    output.additional_context
                    or output.system_message
                    or "fscars: blocked by a functional scar."
                )
            else:
                # The tool already ran (or there is no tool). Surface as
                # feedback: `decision: "block"` + top-level `reason` per the
                # official examples, mirrored into additionalContext.
                reason = (
                    output.additional_context
                    or output.system_message
                    or "fscars: blocked by a functional scar."
                )
                result["decision"] = "block"
                result["reason"] = reason
                if output.additional_context:
                    hook_specific["additionalContext"] = output.additional_context
        elif output.additional_context:
            hook_specific["additionalContext"] = output.additional_context

        result["hookSpecificOutput"] = hook_specific
        if output.system_message:
            result["systemMessage"] = output.system_message
        return json.dumps(result, ensure_ascii=False)

    # ------------------------------------------------------------------
    # install / uninstall
    # ------------------------------------------------------------------

    def install(self, project_root: Path) -> None:
        """Register native Codex hooks and keep the AGENTS.md fallback block.

        Idempotent: re-running install does not duplicate hooks or the block,
        and it preserves any non-fscars hooks already in ``.codex/hooks.json``.
        """
        project_root.mkdir(parents=True, exist_ok=True)

        # 1. AGENTS.md operating notes (fallback / audit contract).
        agents_path = project_root / self.AGENTS_FILE
        current = agents_path.read_text(encoding="utf-8") if agents_path.exists() else ""
        agents_path.write_text(
            self._replace_or_append_block(current, self._agents_block()),
            encoding="utf-8",
        )

        # 2. Native hooks.json registration.
        hooks_path = project_root / self.HOOKS_FILE
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        config = self._load_hooks_config(hooks_path)
        self._merge_fscars_hooks(config)
        hooks_path.write_text(
            json.dumps(config, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        # 3. Machine-readable manifest.
        manifest_path = project_root / self.MANIFEST_FILE
        manifest = {
            "schema_version": 2,
            "adapter": self.name,
            "mode": "native-hooks",
            "installed_at": datetime.now(timezone.utc).isoformat(),
            "agents_file": self.AGENTS_FILE,
            "hooks_file": self.HOOKS_FILE,
            "hook_command": self.HOOK_COMMAND,
            "events": list(self.WANTED_EVENTS),
            "native_hook_status": "installed_pending_codex_trust_review",
        }
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def uninstall(self, project_root: Path) -> None:
        """Remove fscars hooks, the AGENTS.md block, and the manifest.

        Other hooks in ``.codex/hooks.json`` are left untouched.
        """
        # AGENTS.md block.
        agents_path = project_root / self.AGENTS_FILE
        if agents_path.exists():
            current = agents_path.read_text(encoding="utf-8")
            updated = self._remove_block(current).strip()
            if updated:
                agents_path.write_text(updated + "\n", encoding="utf-8")
            else:
                agents_path.unlink()

        # hooks.json — strip only fscars handlers.
        hooks_path = project_root / self.HOOKS_FILE
        if hooks_path.exists():
            config = self._load_hooks_config(hooks_path)
            if self._strip_fscars_hooks(config):
                hooks_path.unlink()
            else:
                hooks_path.write_text(
                    json.dumps(config, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )

        # Manifest.
        manifest_path = project_root / self.MANIFEST_FILE
        if manifest_path.exists():
            manifest_path.unlink()

        # Drop .codex/ only if we emptied it.
        codex_dir = project_root / ".codex"
        if codex_dir.is_dir():
            with suppress(OSError):
                codex_dir.rmdir()

    # ------------------------------------------------------------------
    # hooks.json helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _load_hooks_config(path: Path) -> dict[str, Any]:
        """Read hooks.json defensively; an unreadable/invalid file → empty."""
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _handler(self) -> dict[str, Any]:
        return {
            "type": "command",
            "command": self.HOOK_COMMAND,
            "commandWindows": self.HOOK_COMMAND_WINDOWS,
            "statusMessage": self.STATUS_MESSAGE,
        }

    @staticmethod
    def _is_fscars_handler(handler: Any) -> bool:
        return isinstance(handler, dict) and "fscars.run_hook" in str(handler.get("command", ""))

    def _group_has_fscars(self, group: Any) -> bool:
        if not isinstance(group, dict):
            return False
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            return False
        return any(self._is_fscars_handler(h) for h in handlers)

    def _merge_fscars_hooks(self, config: dict[str, Any]) -> None:
        """Add the fscars handler to each parity event, idempotently."""
        hooks = config.get("hooks")
        if not isinstance(hooks, dict):
            hooks = {}
            config["hooks"] = hooks

        for event in self.WANTED_EVENTS:
            groups = hooks.get(event)
            if not isinstance(groups, list):
                groups = []
            if not any(self._group_has_fscars(g) for g in groups):
                groups.append({"hooks": [self._handler()]})
            hooks[event] = groups

    def _strip_fscars_hooks(self, config: dict[str, Any]) -> bool:
        """Remove fscars handlers from config in place.

        Returns True if the whole config is now empty (caller deletes the file).
        """
        hooks = config.get("hooks")
        if isinstance(hooks, dict):
            for event, groups in list(hooks.items()):
                if not isinstance(groups, list):
                    continue
                kept_groups: list[Any] = []
                for group in groups:
                    if not isinstance(group, dict):
                        kept_groups.append(group)
                        continue
                    handlers = group.get("hooks")
                    if not isinstance(handlers, list):
                        kept_groups.append(group)
                        continue
                    kept = [h for h in handlers if not self._is_fscars_handler(h)]
                    if kept:
                        group["hooks"] = kept
                        kept_groups.append(group)
                    # else: the group held only fscars handlers → drop it.
                if kept_groups:
                    hooks[event] = kept_groups
                else:
                    hooks.pop(event)
            if hooks:
                config["hooks"] = hooks
            else:
                config.pop("hooks", None)
        return not config

    # ------------------------------------------------------------------
    # AGENTS.md block (fallback / audit-loop contract)
    # ------------------------------------------------------------------

    @classmethod
    def _agents_block(cls) -> str:
        return "\n".join(
            [
                cls.BLOCK_START,
                "## Functional Scars for Codex",
                "",
                "This repository uses `fscars` with **native Codex hooks** "
                "(see `.codex/hooks.json`).",
                "Run `/hooks` in the Codex CLI once to review and trust them; "
                "Codex does not run non-managed hooks until you approve them.",
                "",
                "These notes are the operational fallback and audit contract:",
                "",
                "- Before final delivery, run `fscar audit --period 30d` when `.fscars/` exists.",
                "- If a task edits scar-sensitive files, inspect `.fscars/logs/fires.jsonl` and",
                "  `.fscars/logs/opportunities.jsonl` before summarizing results.",
                "- When you find a repeated, binary correction, propose or add a new scar under",
                "  `cookbook/scars/` and cover it with tests.",
                "- Do not ignore a scar warning silently: either fix the issue or mention why the",
                "  warning is a false positive in the final response.",
                "- Native hook entrypoint registered in `.codex/hooks.json`:",
                f"  `{cls.HOOK_COMMAND}`.",
                cls.BLOCK_END,
                "",
            ]
        )

    @classmethod
    def _replace_or_append_block(cls, current: str, block: str) -> str:
        current = current.replace("\r\n", "\n")
        start = current.find(cls.BLOCK_START)
        end = current.find(cls.BLOCK_END)
        if start != -1 and end != -1 and end > start:
            end += len(cls.BLOCK_END)
            updated = current[:start].rstrip() + "\n\n" + block.rstrip() + current[end:].rstrip()
            return updated.rstrip() + "\n"
        if current.strip():
            return current.rstrip() + "\n\n" + block
        return block

    @classmethod
    def _remove_block(cls, current: str) -> str:
        current = current.replace("\r\n", "\n")
        start = current.find(cls.BLOCK_START)
        end = current.find(cls.BLOCK_END)
        if start == -1 or end == -1 or end <= start:
            return current
        end += len(cls.BLOCK_END)
        return current[:start].rstrip() + "\n\n" + current[end:].lstrip()


__all__ = ["CodexAdapter"]
