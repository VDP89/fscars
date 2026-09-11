"""Adapter base class.

Each adapter wraps one AI coding agent platform (Claude Code, Codex CLI,
Cursor, etc.). The adapter knows:

- How to parse that platform's hook stdin payload.
- How to write the platform's settings/config so a single fscars entrypoint
  receives every hook event.
- How to format the output the platform expects.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from fscars.core.payload import AUTOMATIC_PROMPT_PREFIXES, HookPayload
from fscars.core.reads import READ_TOOL_NAMES
from fscars.core.scar import ScarOutput


class Adapter(ABC):
    """Common interface for platform adapters."""

    name: str = "abstract"
    automatic_prompt_prefixes: tuple[str, ...] = AUTOMATIC_PROMPT_PREFIXES

    def read_paths(self, payload: HookPayload) -> list[str]:
        """Paths whose contents this completed tool call loaded into context.

        Platforms with a dedicated ``Read`` tool use the canonical default.
        Adapters whose reads travel through another tool (for example Codex
        shell commands) override this method without changing ``tool_name``.
        """
        if payload.tool_name in READ_TOOL_NAMES and payload.file_path:
            return [payload.file_path]
        return []

    @abstractmethod
    def parse_stdin(self, raw: dict[str, Any]) -> HookPayload | None:
        """Translate a platform-specific JSON payload into a HookPayload.

        Returns None if the payload is malformed. The engine treats None
        as "do nothing".
        """
        ...

    @abstractmethod
    def emit_output(self, output: ScarOutput, payload: HookPayload | None = None) -> str:
        """Serialize ScarOutput in the format the platform expects on stdout.

        ``payload`` is the event being responded to. Some platforms (Codex)
        must echo the originating ``hookEventName`` and pick a per-event
        response shape, so the originating payload is passed through. Adapters
        that do not need it (Claude Code) may ignore it; it is optional so
        existing call sites and tests keep working.
        """
        ...

    @abstractmethod
    def install(self, project_root: Path) -> None:
        """Wire the entrypoint into the platform's hook config under project_root."""
        ...

    @abstractmethod
    def uninstall(self, project_root: Path) -> None:
        """Reverse install — remove the entrypoint registration."""
        ...


__all__ = ["Adapter"]
