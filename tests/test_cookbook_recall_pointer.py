"""Starter scar `recall-pointer`: names index entries, never their content."""

from __future__ import annotations

from pathlib import Path

from cookbook.scars.recall_pointer import RecallPointerScar, _parse_index
from fscars.core import engine
from fscars.core.engine import ScarRegistry
from fscars.core.log import read_fires
from fscars.core.payload import HookEventType, HookPayload

INDEX = """\
<!-- comment line, ignored -->
# heading, ignored
- [retaining-wall](notes/retaining_wall.md) — client X retaining wall, backfill drainage, cost report
- notes/csv_encoding.md — pandas read_csv needs explicit utf-8 encoding on the survey dataset
- a line with no file in it at all
- [Something](notes/unrelated.md) — kitchen inventory and menu planning
"""


def _project(tmp_path: Path) -> Path:
    (tmp_path / ".fscars").mkdir()
    (tmp_path / ".fscars" / "index.md").write_text(INDEX, encoding="utf-8")
    return tmp_path


def _prompt(text: str, cwd: Path) -> HookPayload:
    return HookPayload(
        event_type=HookEventType.USER_PROMPT_SUBMIT, prompt=text, cwd=str(cwd), session_id="s1"
    )


def test_parse_index_keeps_only_lines_that_name_a_file():
    entries = _parse_index(INDEX)
    assert [e[0] for e in entries] == [
        "notes/retaining_wall.md",
        "notes/csv_encoding.md",
        "notes/unrelated.md",
    ]
    assert "drainage" in entries[0][1]
    assert "encoding" in entries[1][1]


def test_recall_names_the_matching_entries_only(tmp_path: Path):
    root = _project(tmp_path)
    scar = RecallPointerScar()
    payload = _prompt("update the retaining wall cost report with the backfill drainage change", root)
    assert scar.matches(payload)
    out = scar.build_output(payload)
    assert out.recommended == ("notes/retaining_wall.md",)
    assert "notes/retaining_wall.md" in out.additional_context
    assert "content not loaded" in out.additional_context
    assert "kitchen" not in out.additional_context


def test_recall_requires_min_overlap(tmp_path: Path):
    root = _project(tmp_path)
    scar = RecallPointerScar()
    # one shared word ("dataset") is below min_overlap=2
    assert not scar.matches(_prompt("plot the dataset", root))
    # two shared words fire
    assert scar.matches(_prompt("the survey dataset read_csv step fails", root))


def test_recall_is_inert_without_an_index(tmp_path: Path):
    scar = RecallPointerScar()
    assert not scar.matches(_prompt("retaining wall cost report drainage", tmp_path))


def test_recall_fire_records_recommended_and_prompt_head(tmp_path: Path):
    root = _project(tmp_path)
    reg = ScarRegistry()
    reg.register(RecallPointerScar())
    store = root / ".fscars"
    result = engine.run(
        _prompt("retaining wall backfill drainage question", root), registry=reg, log_root=store
    )
    assert result.matched_scars == ["recall-pointer"]
    [fire] = read_fires(root=store)
    assert fire.recommended == ["notes/retaining_wall.md"]
    assert fire.trigger_match.startswith("retaining wall backfill")


def test_recall_does_not_fire_on_automatic_prompts(tmp_path: Path):
    root = _project(tmp_path)
    reg = ScarRegistry()
    reg.register(RecallPointerScar())
    result = engine.run(
        _prompt("<task-notification> retaining wall drainage report finished", root),
        registry=reg,
        log_root=root / ".fscars",
    )
    assert result.filtered_automatic_prompt and result.matched_scars == []


def test_recall_caps_at_top_k(tmp_path: Path):
    root = tmp_path
    (root / ".fscars").mkdir()
    lines = [f"- notes/n{i}.md — shared words alpha beta gamma delta {i}" for i in range(6)]
    (root / ".fscars" / "index.md").write_text("\n".join(lines), encoding="utf-8")
    out = RecallPointerScar().build_output(_prompt("alpha beta gamma delta", root))
    assert len(out.recommended) == 3
