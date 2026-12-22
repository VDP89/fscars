"""Claude Code adapter — Anthropic's claude-code CLI.

Reads JSON from stdin in the shape Claude Code uses and writes
hookSpecificOutput in the shape it expects.

Reference: Claude Code hooks documentation
https://docs.anthropic.com/claude/docs/claude-code/hooks
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fscars.adapters.base import Adapter
from fscars.core.payload import HookEventType, HookPayload
from fscars.core.scar import ScarOutput

# Map Claude Code event names → canonical fscars event types
_CC_TO_CANONICAL = {
    "SessionStart": HookEventType.SESSION_START,
    "SessionEnd": HookEventType.SESSION_END,
    "UserPromptSubmit": HookEventType.USER_PROMPT_SUBMIT,
    "PreToolUse": HookEventType.PRE_TOOL_USE,
    "PostToolUse": HookEventType.POST_TOOL_USE,
    "Stop": HookEventType.STOP,
    "Notification": HookEventType.NOTIFICATION,
}


class ClaudeCodeAdapter(Adapter):
    """Adapter for Anthropic Claude Code."""

    name = "claude_code"

    def parse_stdin(self, raw: dict[str, Any]) -> HookPayload | None:
        """Convert Claude Code's stdin payload to a normalized HookPayload."""
        if not isinstance(raw, dict):
            return None

        # Claude Code sometimes uses "hook_event_name", sometimes "event"
        event_name = (
            raw.get("hook_event_name")
            or raw.get("event")
            or raw.get("hookEventName")
            or ""
        )
        canonical = _CC_TO_CANONICAL.get(event_name)
        if canonical is None:
            return None

        try:
            return HookPayload(
                event_type=canonical,
                tool_name=raw.get("tool_name"),
                tool_input=raw.get("tool_input") or {},
                prompt=raw.get("prompt"),
                cwd=raw.get("cwd") or raw.get("workspace") or "",
                session_id=raw.get("session_id") or "",
                raw=raw,
            )
        except Exception:
            return None

    def emit_output(self, output: ScarOutput, payload: HookPayload | None = None) -> str:
        """Build the JSON string Claude Code expects on stdout.

        Shapes follow the Claude Code hooks reference:

        * PreToolUse: ``hookSpecificOutput`` with ``hookEventName``; a block is
          ``permissionDecision: "deny"`` + ``permissionDecisionReason`` (the
          reason reaches the model); a warning is ``additionalContext``.
        * Stop / SubagentStop: a block is top-level ``decision: "block"`` +
          ``reason``. A non-blocking Stop emits no model-visible context: Stop
          context would keep the conversation going, which is a block in effect.
        * Other events: a block is top-level ``decision``/``reason``; context is
          ``hookSpecificOutput.additionalContext`` with ``hookEventName``.

        ``run_hook`` also writes the block reason to stderr and exits 2, so the
        reason reaches the model on either documented block path.
        """
        if output.is_empty:
            return "{}"

        event_type = payload.event_type if payload is not None else HookEventType.PRE_TOOL_USE
        event_name = event_type.value
        reason = (
            output.additional_context
            or output.system_message
            or "fscars: blocked by a functional scar."
        )
        result: dict[str, Any] = {}

        if event_type == HookEventType.PRE_TOOL_USE:
            hook_specific: dict[str, Any] = {"hookEventName": event_name}
            if output.block:
                hook_specific["permissionDecision"] = "deny"
                hook_specific["permissionDecisionReason"] = reason
            elif output.additional_context:
                hook_specific["additionalContext"] = output.additional_context
            if len(hook_specific) > 1:
                result["hookSpecificOutput"] = hook_specific
        elif event_type in (HookEventType.STOP, HookEventType.SUBAGENT_STOP):
            if output.block:
                result["decision"] = "block"
                result["reason"] = reason
        else:
            if output.block:
                result["decision"] = "block"
                result["reason"] = reason
            if output.additional_context:
                result["hookSpecificOutput"] = {
                    "hookEventName": event_name,
                    "additionalContext": output.additional_context,
                }

        if output.system_message:
            result["systemMessage"] = output.system_message
        return json.dumps(result, ensure_ascii=False) if result else "{}"

    # -----------------------------------------------------------------
    # install / uninstall — wire up `.claude/settings.json`
    # -----------------------------------------------------------------

    SETTINGS_FILE = ".claude/settings.json"
    HOOK_COMMAND = "python -m fscars.run_hook --adapter claude_code"
    WANTED_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")

    @staticmethod
    def _is_fscars(handler: Any) -> bool:
        return isinstance(handler, dict) and "fscars.run_hook" in str(handler.get("command", ""))

    def install(self, project_root: Path) -> None:
        """Add fscars entries to .claude/settings.json under project_root.

        Idempotent. Replaces the flat ``{"command": ...}`` entries written up to
        v0.11.0: Claude Code rejects the whole settings file because of them.
        """
        settings_path = project_root / self.SETTINGS_FILE
        settings_path.parent.mkdir(parents=True, exist_ok=True)

        if settings_path.exists():
            try:
                settings = json.loads(settings_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                settings = {}
        else:
            settings = {}

        hooks = settings.setdefault("hooks", {})

        for event in self.WANTED_EVENTS:
            current = hooks.get(event) or []
            if not isinstance(current, list):
                current = [current]
            groups = [g for g in current if not self._is_fscars(g)]
            if not any(self._is_fscars(h) for g in groups if isinstance(g, dict) for h in g.get("hooks") or []):
                groups.append({"hooks": [{"type": "command", "command": self.HOOK_COMMAND}]})
            hooks[event] = groups

        settings_path.write_text(
            json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def uninstall(self, project_root: Path) -> None:
        """Remove fscars entries from .claude/settings.json. Leaves other hooks alone."""
        settings_path = project_root / self.SETTINGS_FILE
        if not settings_path.exists():
            return
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return

        hooks = settings.get("hooks") or {}
        for event, entries in list(hooks.items()):
            if not isinstance(entries, list):
                continue
            kept = []
            for entry in entries:
                if self._is_fscars(entry):
                    continue
                handlers = entry.get("hooks") if isinstance(entry, dict) else None
                if isinstance(handlers, list) and any(self._is_fscars(h) for h in handlers):
                    entry["hooks"] = [h for h in handlers if not self._is_fscars(h)]
                    if not entry["hooks"]:
                        continue
                kept.append(entry)
            if kept:
                hooks[event] = kept
            else:
                hooks.pop(event)
        if hooks:
            settings["hooks"] = hooks
        elif "hooks" in settings:
            settings.pop("hooks")

        settings_path.write_text(
            json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


__all__ = ["ClaudeCodeAdapter"]
