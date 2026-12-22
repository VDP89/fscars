"""Single hook entrypoint — `python -m fscars.run_hook`.

Reads the hook payload from stdin, dispatches through the adapter and the
engine, and writes the platform-formatted output to stdout. On a block,
Claude Code gets exit code 2 plus the reason on stderr; Codex gets exit code 0,
because JSON with exit 0 is the block path it honors on every platform tested.

This replaces the per-scar hook script architecture from the original
Lucy Syndrome reference: settings.json wires this single command for every
event type, and the engine routes to whichever Scars match.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

from fscars.adapters.base import Adapter
from fscars.adapters.claude_code import ClaudeCodeAdapter
from fscars.adapters.codex import CodexAdapter
from fscars.core import engine
from fscars.core.engine import ScarRegistry
from fscars.core.payload import AUTOMATIC_PROMPT_PREFIXES
from fscars.core.store import default_store

_ADAPTERS: dict[str, type[Adapter]] = {
    "claude_code": ClaudeCodeAdapter,
    "codex": CodexAdapter,
}


def _force_utf8_io() -> None:
    """Force stdin/stdout/stderr to UTF-8 regardless of platform.

    On Windows the default console encoding is cp1252, so a scar message with
    a non-ASCII character (e.g. the em-dash in the ``large-write-review``
    starter scar) would be written as bytes the host agent cannot decode —
    byte ``0x97`` instead of the UTF-8 sequence ``e2 80 94``. Codex and Claude
    Code both read hook stdout as UTF-8, so without this the hook output is
    corrupted on Windows. Likewise an incoming payload with accented text in
    ``tool_input`` must be read as UTF-8, not cp1252. stderr carries the block
    reason that Claude Code reads.
    """
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with suppress(ValueError, OSError):  # exotic/non-reconfigurable streams
                reconfigure(encoding="utf-8")


def _automatic_prompt_prefixes(adapter: Adapter | None = None) -> tuple[str, ...] | None:
    """Markers that make a UserPromptSubmit a harness-written prompt.

    ``FSCARS_AUTOMATIC_PROMPT_PREFIXES`` overrides the default, comma-separated;
    set it to an empty string to disable the filter. Unset means the active
    adapter's defaults (or the engine defaults when no adapter is supplied).
    """
    raw = os.environ.get("FSCARS_AUTOMATIC_PROMPT_PREFIXES")
    if raw is None:
        return (
            adapter.automatic_prompt_prefixes
            if adapter is not None
            else AUTOMATIC_PROMPT_PREFIXES
        )
    prefixes = tuple(p.strip() for p in raw.split(",") if p.strip())
    return prefixes or None


def _read_stdin() -> dict[str, Any] | None:
    try:
        raw = sys.stdin.read()
    except Exception:
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        return cast(dict[str, Any], data)
    except json.JSONDecodeError:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fscars.run_hook", add_help=True)
    parser.add_argument(
        "--adapter",
        default="claude_code",
        choices=sorted(_ADAPTERS),
        help="Which AI coding agent's hook payload to expect on stdin.",
    )
    args = parser.parse_args(argv)

    _force_utf8_io()

    raw = _read_stdin()
    if raw is None:
        # Cannot read or parse input — exit silently so we never break the host.
        sys.stdout.write("{}")
        return 0

    adapter_cls = _ADAPTERS[args.adapter]
    adapter = adapter_cls()
    payload = adapter.parse_stdin(raw)
    if payload is None:
        sys.stdout.write("{}")
        return 0

    # Discover the project's own scars (scaffolded by `fscar init`) rather than
    # the packaged cookbook catalog: scars are per-project and opt-in, and this
    # works in a plain `pip install` where `cookbook` is not importable.
    # FSCARS_SCARS_DIR / FSCARS_LOG_ROOT move the scars and the logs outside the
    # project (an experiment harness must not write inside the agent's repo).
    project_root = Path(payload.cwd) if payload.cwd else Path.cwd()
    store = default_store(project_root)
    scars_dir = Path(os.environ["FSCARS_SCARS_DIR"]) if os.environ.get("FSCARS_SCARS_DIR") else store.scars_dir
    log_root = Path(os.environ["FSCARS_LOG_ROOT"]) if os.environ.get("FSCARS_LOG_ROOT") else store.root
    registry = ScarRegistry.load_from_dir(scars_dir)
    result = engine.run(
        payload,
        registry=registry,
        log_root=log_root,
        automatic_prompt_prefixes=_automatic_prompt_prefixes(adapter),
        adapter=adapter,
    )
    sys.stdout.write(adapter.emit_output(result.output, payload))

    # Codex ignores the JSON of a hook that exits 2: it needs the reason on stderr, and on Windows
    # (codex-cli 0.166.0-alpha.6) even that did not block. JSON with exit 0 blocked on Windows and on
    # Linux (0.172.0). Live results per event: docs/codex_integration_plan.md, "Exit code".
    if args.adapter == "codex":
        return 0
    if result.output.block:
        # On exit 2 Claude Code reads the reason from stderr.
        sys.stderr.write(
            result.output.additional_context
            or result.output.system_message
            or "fscars: blocked by a functional scar."
        )

    return result.exit_code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
