"""`fscar pointers` — was the file a scar pointed at ever opened?

Joins fires that carried ``recommended`` files to the session's later reads
(``reads.jsonl``) and reports, per scar, how many pointers were followed by
a read of something they named. A read after a pointer is the mechanical
link the hook can see; whether the pointer was the *right* one is a judgment
this command does not make.
"""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from fscars.core.log import read_fires
from fscars.core.reads import pointer_stats, read_reads
from fscars.core.store import default_store


def run(
    project: Path = typer.Option(
        Path("."),
        "--project",
        "-p",
        help="Project root.",
        file_okay=False,
        resolve_path=True,
    ),
    top: int = typer.Option(5, "--top", help="How many never-opened files to list per scar."),
) -> None:
    """Report pointer delivery versus pointer read, per scar."""
    store = default_store(project)
    fires = read_fires(root=store.root)
    reads = read_reads(root=store.root)
    stats = pointer_stats(fires, reads)

    if not stats:
        typer.echo(
            "No fires with recommended files yet. A scar records pointers by returning "
            "ScarOutput(recommended=(...)); the starter `recall-pointer` does."
        )
        return

    table = Table(title=f"fscar pointers ({len(reads)} reads on disk)", show_lines=False)
    table.add_column("scar_id")
    table.add_column("fires with pointers", justify="right")
    table.add_column("followed by a read", justify="right")
    table.add_column("read rate", justify="right")
    table.add_column("no read signal", justify="right")

    for st in stats:
        measured = st.fires_with_pointers - st.without_read_signal
        rate = f"{st.followed_by_read / measured:.1%}" if measured else "-"
        table.add_row(
            st.scar_id,
            str(st.fires_with_pointers),
            str(st.followed_by_read),
            rate,
            str(st.without_read_signal),
        )

    console = Console()
    console.print(table)
    console.print(
        "read rate = fires followed by a read of any recommended file, over fires "
        "whose session has read events. It bounds the loss between delivery and "
        "loading; it does not say whether the pointer was right."
    )
    for st in stats:
        if not st.unread_files:
            continue
        ranked = sorted(st.unread_files.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
        console.print(f"\n{st.scar_id}: most often recommended and not opened")
        for name, n in ranked:
            console.print(f"  {n:>4}  {name}")
