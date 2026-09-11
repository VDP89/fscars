"""Starter scar — point the agent at the notes that may apply to this prompt.

Sanitized abstraction of the memory recall hook measured in
*Injected Recommendations Are Not Enforcement* (doi:10.5281/zenodo.22709602).
On every prompt the operator types, the scar matches the prompt against an
index of one-line notes and injects the *names* of the closest files. It
never injects their content: a name is a pointer, and whether the agent
opens the file is a separate event that `fscar pointers` measures.

Index format (`.fscars/index.md`, one note per line; anything else ignored,
including `<!-- ... -->` comment blocks spanning several lines). A path with
spaces or parentheses cannot be indexed; rename the note or link it through
a path without them:

    - [project-x](notes/project_x.md) — client X, retaining wall, cost report due Friday
    - notes/csv_encoding.md — pandas.read_csv needs encoding="utf-8" on this dataset

The scar scores each line by the words it shares with the prompt (four or
more letters, case- and accent-insensitive) and recommends the top ``top_k``
lines that share at least ``min_overlap`` words. With no index file, or an
index with no entries, it never fires.

The first 60 characters of the matching prompt are stored on the fire as
``trigger_match``, in the local ``fires.jsonl``; override ``trigger_match``
if that is more than the log should hold.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from fscars.core.fire import Severity
from fscars.core.payload import HookEventType, HookPayload
from fscars.core.scar import FunctionalScar, ScarOutput

_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\)")
# a word: a letter or digit first, then letters, digits or hyphens (no underscores
# at the edges, so `__init__` and `init` meet)
_WORD_RE = re.compile(r"[^\W_](?:[\w\-]*[^\W_])?", re.UNICODE)
_STOP = frozenset(
    {
        "this", "that", "with", "from", "have", "what", "when", "which", "there",
        "their", "about", "into", "than", "then", "them", "they", "will", "would",
        "should", "could", "does", "done", "make", "made", "need", "needs",
        "para", "como", "pero", "este", "esta", "esto", "sobre", "tiene", "hacer",
        "file", "files", "note", "notes", "please", "also", "just", "only",
    }
)


def _fold(text: str) -> str:
    """Lowercase and strip diacritics so `diseño` and `diseno` meet."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _words(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(_fold(text)) if len(w) >= 4 and w not in _STOP}


def _parse_index(text: str) -> list[tuple[str, set[str]]]:
    """(file, words) per index line.

    A line names a file via a markdown link or as its first token; lines
    without a recognizable file are skipped, as is everything inside an HTML
    comment block, whether it opens and closes on one line or spans many.
    """
    entries: list[tuple[str, set[str]]] = []
    in_comment = False
    for raw in text.splitlines():
        line = raw
        if in_comment:
            end = line.find("-->")
            if end < 0:
                continue
            line = line[end + 3 :]
            in_comment = False
        while "<!--" in line:
            start = line.find("<!--")
            end = line.find("-->", start + 4)
            if end < 0:
                line = line[:start]
                in_comment = True
                break
            line = line[:start] + line[end + 3 :]
        line = line.strip().lstrip("-*").strip()
        if not line or line.startswith("#"):
            continue
        m = _LINK_RE.search(line)
        if m:
            target = m.group(1)
        else:
            # bare path first: needs a file extension made of letters/digits
            # that is not a plain number (`v1.2` is a version, not a file)
            head = line.split()[0]
            stem, dot, ext = head.rpartition(".")
            if not dot or not stem or not ext.isalnum() or ext.isdigit():
                continue
            target = head
        entries.append((target, _words(line)))
    return entries


class RecallPointerScar(FunctionalScar):
    scar_id = "recall-pointer"
    name = "Point the agent at the notes that may apply"
    rule = (
        "On each operator prompt, name the index entries that share words with "
        "it. Names only: the agent decides whether to open them, and that "
        "decision is what `fscar pointers` measures."
    )
    severity = Severity.INFO
    event_type = HookEventType.USER_PROMPT_SUBMIT

    index_file = ".fscars/index.md"
    top_k = 3
    min_overlap = 2

    def __init__(self) -> None:
        # `matches` and `build_output` run back to back on the same payload;
        # the index is read once and the ranking reused.
        self._last: tuple[tuple[int, str, str], list[str]] | None = None

    def _index_path(self, payload: HookPayload) -> Path:
        base = Path(payload.cwd) if payload.cwd else Path.cwd()
        return base / self.index_file

    def _candidates(self, payload: HookPayload) -> list[str]:
        # `id()` alone is not a key: a freed payload's id is reused by the next
        # one, so the prompt and cwd are part of it.
        key = (id(payload), payload.prompt or "", payload.cwd or "")
        if self._last is not None and self._last[0] == key:
            return self._last[1]
        result = self._rank(payload)
        self._last = (key, result)
        return result

    def _rank(self, payload: HookPayload) -> list[str]:
        path = self._index_path(payload)
        if not path.is_file():
            return []
        try:
            entries = _parse_index(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return []
        prompt_words = _words(payload.prompt or "")
        if not prompt_words or not entries:
            return []
        scored = [
            (len(prompt_words & words), target)
            for target, words in entries
            if len(prompt_words & words) >= self.min_overlap
        ]
        scored.sort(key=lambda t: (-t[0], t[1]))
        seen: list[str] = []
        for _, target in scored:
            if target not in seen:
                seen.append(target)
            if len(seen) == self.top_k:
                break
        return seen

    def matches(self, payload: HookPayload) -> bool:
        if payload.event_type != HookEventType.USER_PROMPT_SUBMIT:
            return False
        return bool(self._candidates(payload))

    def build_output(self, payload: HookPayload) -> ScarOutput:
        files = self._candidates(payload)
        if not files:
            return ScarOutput()
        names = ", ".join(files)
        return ScarOutput(
            additional_context=(
                f"[{self.scar_id}] Notes that may apply to this prompt (names only, "
                f"content not loaded): {names}. Open the relevant one before acting."
            ),
            recommended=tuple(files),
        )

    def trigger_match(self, payload: HookPayload) -> str:
        return (payload.prompt or "")[:60].replace("\n", " ")


scar = RecallPointerScar()
