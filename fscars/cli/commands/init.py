"""`fscar init` — wire fscars into the current project."""

from __future__ import annotations

import importlib.resources as resources
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from fscars.adapters.claude_code import ClaudeCodeAdapter
from fscars.adapters.codex import CodexAdapter
from fscars.core.store import StoreLayout, default_store

if TYPE_CHECKING:
    # Annotation only — `from __future__ import annotations` keeps it a string at
    # runtime, so we avoid importing the (3.14-deprecated) `importlib.abc` symbol.
    from importlib.abc import Traversable

# Starter scars copied into `.fscars/scars/` on init by default. These are the
# documented WARN-level starters — enough to feel the system fire without being
# noisy. `import_aware_imports.py` is intentionally excluded from the default set
# (advanced, domain-specific; see docs/cookbook_import_aware.md) and only copied
# with `--all`. `_template.py` is copied so users have a local starting point,
# but the `_` prefix keeps the engine from loading it.
STARTER_SCARS = (
    "large_write_review.py",
    "utc_timestamps.py",
    "csv_encoding.py",
    "avoid_negative_framing.py",
    "subagent_coverage_report.py",
    "recall_pointer.py",
    "_template.py",
)

# Seed for the recall-pointer index. The scar never fires while the file has
# no entries, so scaffolding it is inert until the operator adds a line.
INDEX_TEMPLATE = """\
<!-- fscars recall index: one note per line. The recall-pointer scar names the
     entries that share words with your prompt; it never loads their content.
     Formats:
     - [name](path/to/note.md) — one line saying what the note settles
     - path/to/note.md — one line saying what the note settles
-->
"""


def scaffold_index(store: StoreLayout) -> bool:
    """Write the recall index template next to the store. Returns True if written."""
    dest = store.root / "index.md"
    if dest.exists():
        return False
    dest.write_text(INDEX_TEMPLATE, encoding="utf-8")
    return True


def _all_scar_filenames(source: Traversable) -> list[str]:
    """Every ``*.py`` scar file in the packaged cookbook, except ``__init__.py``."""
    return sorted(
        item.name
        for item in source.iterdir()
        if item.name.endswith(".py") and item.name != "__init__.py"
    )


def scaffold_scars(store: StoreLayout, *, include_all: bool = False) -> list[str]:
    """Copy the starter scars into the project's ``.fscars/scars/`` directory.

    By default copies the curated :data:`STARTER_SCARS`. With ``include_all`` it
    copies the entire packaged cookbook (including the advanced
    ``import_aware_imports.py``). Returns the filenames newly written. Existing
    files are left untouched so a user's edits survive a re-run of ``fscar init``.
    """
    store.scars_dir.mkdir(parents=True, exist_ok=True)
    try:
        source = resources.files("cookbook.scars")
    except (ModuleNotFoundError, ImportError):
        # Cookbook package not installed (broken/partial install) — wire the
        # hook anyway rather than crash init. Unexpected once shipped in the wheel.
        return []
    names = _all_scar_filenames(source) if include_all else list(STARTER_SCARS)
    written: list[str] = []
    for name in names:
        dest = store.scars_dir / name
        if dest.exists():
            continue
        try:
            text = (source / name).read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            # Cookbook resource missing (unexpected once shipped in the wheel) —
            # skip rather than break init.
            continue
        dest.write_text(text, encoding="utf-8")
        written.append(name)
    return written


def run(
    path: Path = typer.Argument(
        Path("."),
        help="Project root (defaults to the current directory).",
        file_okay=False,
        resolve_path=True,
    ),
    adapter: str = typer.Option(
        "claude_code",
        "--adapter",
        "-a",
        help="Which AI coding agent to wire up.",
    ),
    no_scars: bool = typer.Option(
        False,
        "--no-scars",
        help="Wire the hook but do not scaffold any starter scars.",
    ),
    all_scars: bool = typer.Option(
        False,
        "--all",
        help="Scaffold the full cookbook, including advanced scars.",
    ),
) -> None:
    """Create .fscars/ and register the hook entrypoint with the chosen adapter."""
    if no_scars and all_scars:
        raise typer.BadParameter("--no-scars and --all are mutually exclusive.")

    project_root = path
    project_root.mkdir(parents=True, exist_ok=True)

    store = default_store(project_root)
    fresh = not store.exists()
    store.initialize()
    scaffolded = [] if no_scars else scaffold_scars(store, include_all=all_scars)
    if not no_scars:
        scaffold_index(store)

    trust_hint = ""
    try:
        if adapter == "claude_code":
            ClaudeCodeAdapter().install(project_root)
            wired = ".claude/settings.json"
        elif adapter == "codex":
            CodexAdapter().install(project_root)
            wired = ".codex/hooks.json + AGENTS.md (+ .codex/fscars.json)"
            trust_hint = "Run `/hooks` in the Codex CLI once to review and trust the fscars hooks."
        else:
            raise typer.BadParameter(f"Unknown adapter: {adapter}")
    except ValueError as exc:
        typer.secho(f"[X] {exc}. The file was left as it is: fix it and run `fscar init` again.", fg=typer.colors.RED)
        raise typer.Exit(1) from exc

    if fresh:
        typer.secho(
            f"[OK] Initialized fscars at {store.root}",
            fg=typer.colors.GREEN,
        )
    else:
        typer.echo(f"[OK] fscars already initialized at {store.root}")
    typer.echo(f"[OK] Wired hook entry into {wired}")
    if no_scars:
        typer.echo(f"[OK] Skipped starter scars (--no-scars). Add your own under {store.scars_dir}")
    elif scaffolded:
        active = [n for n in scaffolded if not n.startswith("_")]
        typer.secho(
            f"[OK] Scaffolded {len(active)} starter scars into {store.scars_dir}",
            fg=typer.colors.GREEN,
        )
    elif any(p.name != "_template.py" for p in store.scars_dir.glob("*.py")):
        typer.echo(f"[OK] Starter scars already present in {store.scars_dir}")
    else:
        # scaffold_scars found no cookbook resources to copy (broken install).
        typer.secho(
            "[!] Could not scaffold starter scars (cookbook resources "
            "unavailable). The hook is wired; add scars manually.",
            fg=typer.colors.YELLOW,
        )
    if trust_hint:
        typer.secho(f"[!] {trust_hint}", fg=typer.colors.YELLOW)
    typer.echo("")
    typer.echo("Next: run `fscar list` to see the active scars, edit or delete")
    typer.echo(f"      any under {store.scars_dir}, or copy `_template.py` to add one.")
    if not no_scars:
        typer.echo(f"      Add one line per note to {store.root / 'index.md'} and the")
        typer.echo("      recall-pointer scar starts naming them; `fscar pointers` tells you")
        typer.echo("      how often the agent then opened one.")
