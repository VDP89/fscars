"""HookPayload — normalized representation of an inbound hook event.

Each AI coding agent (Claude Code, Codex CLI, etc.) emits a different JSON
shape on its hook stdin. The adapter layer parses that shape and builds
a HookPayload, which is what the engine and Scars consume.
"""

from __future__ import annotations

import json
import sys
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class HookEventType(str, Enum):
    """Canonical event types across adapters.

    Adapters map their platform-specific event names to these.
    """

    SESSION_START = "SessionStart"
    SESSION_END = "SessionEnd"
    USER_PROMPT_SUBMIT = "UserPromptSubmit"
    PRE_TOOL_USE = "PreToolUse"
    POST_TOOL_USE = "PostToolUse"
    PERMISSION_REQUEST = "PermissionRequest"
    STOP = "Stop"
    SUBAGENT_START = "SubagentStart"
    SUBAGENT_STOP = "SubagentStop"
    PRE_COMPACT = "PreCompact"
    POST_COMPACT = "PostCompact"
    NOTIFICATION = "Notification"


# Prompts that begin with one of these markers were written by the harness,
# not by a person: background task notifications and scheduled-task output
# arrive on the same channel as the operator's prompts. In a five-month
# production measurement (doi:10.5281/zenodo.22709602), 43.7 % of a recall
# scar's firings landed on such prompts before this filter and 0 % after it.
AUTOMATIC_PROMPT_PREFIXES: tuple[str, ...] = ("<task-notification>", "<scheduled-task")


class HookPayload(BaseModel):
    """Normalized payload that Scars and the engine consume.

    Attributes
    ----------
    event_type
        Canonical event type (see HookEventType).
    tool_name
        Name of the tool being invoked (PreToolUse / PostToolUse only).
    tool_input
        Raw arguments passed to the tool. Adapter-agnostic dict.
    prompt
        Raw user prompt text (UserPromptSubmit only).
    cwd
        Working directory at the time of the event.
    session_id
        Stable identifier for this session (set by the adapter).
    raw
        The original platform-specific dict, kept for adapters that need
        to read non-standard fields.
    """

    model_config = ConfigDict(extra="ignore", frozen=False)

    event_type: HookEventType
    tool_name: str | None = None
    tool_input: dict[str, Any] = Field(default_factory=dict)
    prompt: str | None = None
    cwd: str = ""
    session_id: str = ""
    raw: dict[str, Any] = Field(default_factory=dict)

    # ----- Convenience accessors used by Scars -----------------------------

    @property
    def file_path(self) -> str:
        """Lowercase normalized file path from tool_input, if any."""
        raw = self.tool_input.get("file_path")
        if not isinstance(raw, str):
            return ""
        return raw.replace("\\", "/").lower()

    @property
    def content(self) -> str:
        """Best-effort retrieval of the content being written.

        Different tools use different keys ("content" for Write,
        "new_string" for Edit, etc.). This collapses them.
        """
        for key in ("content", "new_string", "command"):
            value = self.tool_input.get(key)
            if value:
                return str(value)
        return ""

    @property
    def line_count(self) -> int:
        """Number of newlines in the content (rough proxy for size)."""
        c = self.content
        if not c:
            return 0
        return c.count("\n") + 1

    def is_automatic_prompt(self, prefixes: tuple[str, ...] | None = None) -> bool:
        """True when this is a UserPromptSubmit whose prompt starts with a harness marker.

        The test is a form, the first characters of the prompt after leading
        whitespace, so anyone holding the log can reproduce it. A prompt that
        merely *contains* a marker later in its body is not automatic: the
        markers are only tested at the start.
        """
        if self.event_type != HookEventType.USER_PROMPT_SUBMIT:
            return False
        text = (self.prompt or "").lstrip()
        if not text:
            return False
        return text.startswith(prefixes if prefixes is not None else AUTOMATIC_PROMPT_PREFIXES)

    # ----- Constructors ----------------------------------------------------

    @classmethod
    def from_stdin(cls) -> HookPayload | None:
        """Parse a JSON payload from stdin. Returns None on failure.

        This is the standard entry point for the run_hook script. Failure
        is silent on purpose: a hook must never crash the host harness.
        """
        try:
            raw = json.load(sys.stdin)
        except (json.JSONDecodeError, ValueError):
            return None
        except Exception:  # pragma: no cover — last-ditch resilience
            return None
        if not isinstance(raw, dict):
            return None
        # NB: the engine expects callers to set event_type explicitly because
        # adapter-specific names need to be normalized first. This factory
        # is only used by tests and CLI.
        try:
            return cls(**raw)
        except Exception:
            return None
