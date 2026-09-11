"""Reads log and pointer-read rates: the mechanical link after a recall fire.

A scar that names a file delivers a pointer. Whether the agent then opens
that file is a separate, observable event: a later ``Read`` tool call in the
same session. This module records those reads (one JSON line each, appended
by the hook on every ``PostToolUse`` of a read tool) and joins them to the
fires that carried ``recommended`` files, so ``fscar pointers`` can report
how often a pointer was followed by a read of something it pointed at.

The join is deliberately *lax*: any recommended file read later in the same
session counts, whichever of the recommended files it was, and one read
credits every earlier fire of that session that named the file (the metric
is per fire, not per read). Whether the pointer was the *right* one is a
judgment this module does not make. The production measurement behind this
design (doi:10.5281/zenodo.22709602) found the relevant file opened after
23.6 % of relevant pointers, with an 11.0 % read rate when the pointer was
wrong, so a read rate alone does not separate the two; it bounds the loss at
this link.

Failures are silent on purpose: nothing here may ever break a hook.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fscars.core.fire import FireRecord

# Tool names whose PostToolUse means "the agent loaded this file into context".
# Claude Code exposes a `Read` tool with `file_path` in its input. Codex reads
# files through shell commands, which this table does not cover (see
# docs/pointer_delivery_is_not_enforcement.md for the adapter note).
READ_TOOL_NAMES: tuple[str, ...] = ("Read",)

# A fire whose output reached the agent. A scar that set `recommended` but
# emitted nothing (`action == logged`) never delivered its pointer, so it is
# not a pointer fire for the purposes of the join.
_DELIVERED_ACTIONS = frozenset({"injected", "blocked"})


def reads_path(root: Path | None = None) -> Path:
    """Path to reads.jsonl under the project store (same layout as fires.jsonl)."""
    base = root if root is not None else Path.cwd() / ".fscars"
    return base / "logs" / "reads.jsonl"


def normalize_path(path: str) -> str:
    """Lowercase, forward-slash form used on both sides of the join."""
    return str(path or "").replace("\\", "/").strip().lower()


def log_read(*, session_id: str, file_path: str, root: Path | None = None) -> bool:
    """Append one read event. Returns True on success; never raises."""
    if not session_id or not file_path:
        return False
    try:
        path = reads_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {
                "timestamp": datetime.now(timezone.utc).astimezone().isoformat(),
                "session_id": session_id,
                "file_path": normalize_path(file_path),
            },
            ensure_ascii=False,
        )
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return True
    except Exception:
        return False


def read_reads(*, root: Path | None = None) -> list[dict[str, Any]]:
    """All read events on disk, corrupt lines skipped."""
    path = reads_path(root)
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and data.get("session_id") and data.get("file_path"):
                out.append(data)
    return out


def _instant(ts: str) -> datetime | None:
    """Aware datetime for an ISO-8601 stamp, or None when it does not parse.

    Fires and reads are stamped with the host's local offset; a DST change or
    a machine move inside one session makes the string order and the time
    order disagree, so the comparison is done on instants when it can be.
    """
    try:
        dt = datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _not_before(read_ts: str, fire_ts: str, read_at: datetime | None, fire_at: datetime | None) -> bool:
    """Instant order when both stamps parse; string order as the fallback."""
    if read_at is not None and fire_at is not None:
        return read_at >= fire_at
    return str(read_ts) >= str(fire_ts)


def _recommended_was_read(recommended: str, read_path: str) -> bool:
    """A recommended entry matches a read when the read path is it or ends with ``/it``.

    Recommended entries are usually bare names (``project_x.md``) or short
    relative paths; the read path is whatever the tool received, normalized.
    A bare name therefore matches that name in any folder (lax by design).
    """
    rec = normalize_path(recommended)
    while rec.startswith("./"):
        rec = rec[2:]
    if not rec:
        return False
    return read_path == rec or read_path.endswith("/" + rec)


@dataclass
class PointerStats:
    """Per-scar pointer delivery versus pointer read."""

    scar_id: str
    fires_with_pointers: int = 0
    followed_by_read: int = 0
    # fires whose session has no read event at all (signal absent, not "not read")
    without_read_signal: int = 0
    recommended_total: int = 0
    # recommended and not opened, counted only where a read signal exists
    unread_files: dict[str, int] = field(default_factory=dict)

    @property
    def measured(self) -> int:
        """Fires whose session carries read events: the denominator of the rate."""
        return self.fires_with_pointers - self.without_read_signal

    @property
    def read_rate(self) -> float | None:
        """followed_by_read over measured fires; None when nothing was measurable."""
        if self.measured <= 0:
            return None
        return self.followed_by_read / self.measured


def pointer_stats(fires: list[FireRecord], reads: list[dict[str, Any]]) -> list[PointerStats]:
    """Join fires that carried recommendations to later reads in the same session.

    A fire counts as *followed by a read* when at least one of its recommended
    files appears in a read event of the same session at or after the fire's
    instant. Fires from sessions with no read events at all are counted
    separately and contribute nothing to ``unread_files``: "no signal" and
    "not read" are different facts and only the second one is a finding.
    Fires whose output never reached the agent (``action == logged``) are
    skipped: they delivered no pointer.
    """
    # (stamp, parsed instant, path) per read; parsed once here, not per fire
    by_session: dict[str, list[tuple[str, datetime | None, str]]] = {}
    for r in reads:
        ts = str(r.get("timestamp", ""))
        by_session.setdefault(str(r["session_id"]), []).append((ts, _instant(ts), str(r["file_path"])))
    sessions_with_reads = set(by_session)

    stats: dict[str, PointerStats] = {}
    for f in fires:
        if not f.recommended:
            continue
        action = f.action if isinstance(f.action, str) else f.action.value
        if action not in _DELIVERED_ACTIONS:
            continue
        st = stats.setdefault(f.scar_id, PointerStats(scar_id=f.scar_id))
        st.fires_with_pointers += 1
        st.recommended_total += len(f.recommended)
        if f.session_id not in sessions_with_reads:
            st.without_read_signal += 1
            continue
        fire_at = _instant(f.timestamp)
        later = [
            p
            for ts, at, p in by_session[f.session_id]
            if _not_before(ts, f.timestamp, at, fire_at)
        ]
        hit = any(_recommended_was_read(rec, p) for rec in f.recommended for p in later)
        if hit:
            st.followed_by_read += 1
        else:
            for rec in f.recommended:
                st.unread_files[rec] = st.unread_files.get(rec, 0) + 1
    return sorted(stats.values(), key=lambda s: -s.fires_with_pointers)


__all__ = [
    "READ_TOOL_NAMES",
    "PointerStats",
    "log_read",
    "normalize_path",
    "pointer_stats",
    "read_reads",
    "reads_path",
]
