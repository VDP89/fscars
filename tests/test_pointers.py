"""Pointer delivery versus pointer read: filter, reads log, join, CLI."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from fscars.cli.main import app
from fscars.core import engine
from fscars.core.engine import ScarRegistry
from fscars.core.fire import Action as FireAction
from fscars.core.fire import Fire, FireRecord, Severity
from fscars.core.log import read_fires
from fscars.core.payload import AUTOMATIC_PROMPT_PREFIXES, HookEventType, HookPayload
from fscars.core.reads import log_read, pointer_stats, read_reads, reads_path
from fscars.core.scar import FunctionalScar, ScarOutput

runner = CliRunner()


class PointingScar(FunctionalScar):
    scar_id = "points-at-notes"
    name = "points"
    rule = "names two notes on every prompt"
    severity = Severity.INFO
    event_type = HookEventType.USER_PROMPT_SUBMIT

    def matches(self, payload: HookPayload) -> bool:
        return True

    def build_output(self, payload: HookPayload) -> ScarOutput:
        return ScarOutput(
            additional_context="see notes/a.md, notes/b.md",
            recommended=("notes/a.md", "notes/b.md"),
        )


def _registry(*scars: FunctionalScar) -> ScarRegistry:
    reg = ScarRegistry()
    for s in scars:
        reg.register(s)
    return reg


def _prompt(text: str, session: str = "s1") -> HookPayload:
    return HookPayload(
        event_type=HookEventType.USER_PROMPT_SUBMIT, prompt=text, cwd="/tmp/p", session_id=session
    )


def _read(path: str, session: str = "s1") -> HookPayload:
    return HookPayload(
        event_type=HookEventType.POST_TOOL_USE,
        tool_name="Read",
        tool_input={"file_path": path},
        cwd="/tmp/p",
        session_id=session,
    )


# --- automatic-prompt filter -------------------------------------------------


def test_automatic_prompt_predicate_tests_only_the_start():
    assert _prompt("<task-notification> job 42 finished").is_automatic_prompt()
    assert _prompt("   <scheduled-task id=7> output").is_automatic_prompt()
    assert not _prompt("please look at the <task-notification> I pasted").is_automatic_prompt()
    assert not _prompt("").is_automatic_prompt()
    assert not _read("x.md").is_automatic_prompt()
    assert AUTOMATIC_PROMPT_PREFIXES == ("<task-notification>", "<scheduled-task")


def test_engine_skips_automatic_prompts_without_consulting_scars(tmp_project: Path):
    store = tmp_project / ".fscars"
    result = engine.run(
        _prompt("<task-notification> build done"), registry=_registry(PointingScar()), log_root=store
    )
    assert result.filtered_automatic_prompt is True
    assert result.fires == [] and result.matched_scars == []
    assert result.output.is_empty
    assert read_fires(root=store) == []


def test_engine_filter_can_be_disabled(tmp_project: Path):
    store = tmp_project / ".fscars"
    result = engine.run(
        _prompt("<task-notification> build done"),
        registry=_registry(PointingScar()),
        log_root=store,
        automatic_prompt_prefixes=None,
    )
    assert result.filtered_automatic_prompt is False
    assert result.matched_scars == ["points-at-notes"]


def test_human_prompt_still_fires_and_records_recommended(tmp_project: Path):
    store = tmp_project / ".fscars"
    result = engine.run(_prompt("hola"), registry=_registry(PointingScar()), log_root=store)
    assert result.matched_scars == ["points-at-notes"]
    fires = read_fires(root=store)
    assert len(fires) == 1
    assert fires[0].recommended == ["notes/a.md", "notes/b.md"]


# --- reads log ---------------------------------------------------------------


def test_engine_logs_read_tool_use_even_with_no_scar(tmp_project: Path):
    store = tmp_project / ".fscars"
    result = engine.run(_read("D:\\Work\\Notes\\A.md"), registry=ScarRegistry(), log_root=store)
    assert result.fires == []
    reads = read_reads(root=store)
    assert len(reads) == 1
    assert reads[0]["file_path"] == "d:/work/notes/a.md"
    assert reads[0]["session_id"] == "s1"
    assert reads_path(store).exists()


def test_engine_ignores_non_read_tools_for_the_reads_log(tmp_project: Path):
    store = tmp_project / ".fscars"
    payload = HookPayload(
        event_type=HookEventType.POST_TOOL_USE,
        tool_name="Write",
        tool_input={"file_path": "notes/a.md", "content": "x"},
        cwd="/tmp/p",
        session_id="s1",
    )
    engine.run(payload, registry=ScarRegistry(), log_root=store)
    assert read_reads(root=store) == []


def test_log_read_never_raises_and_skips_empty(tmp_project: Path):
    assert log_read(session_id="", file_path="a.md", root=tmp_project / ".fscars") is False
    assert log_read(session_id="s", file_path="", root=tmp_project / ".fscars") is False
    # unwritable root: a file where the directory should be
    blocker = tmp_project / "blocked"
    blocker.write_text("x", encoding="utf-8")
    assert log_read(session_id="s", file_path="a.md", root=blocker) is False


def test_read_reads_skips_corrupt_lines(tmp_project: Path):
    store = tmp_project / ".fscars"
    p = reads_path(store)
    p.parent.mkdir(parents=True)
    p.write_text(
        "not json\n"
        + json.dumps({"session_id": "s1", "file_path": "a.md", "timestamp": "2026-01-01T00:00:00+00:00"})
        + "\n"
        + json.dumps({"session_id": "", "file_path": "b.md"})
        + "\n",
        encoding="utf-8",
    )
    assert [r["file_path"] for r in read_reads(root=store)] == ["a.md"]


# --- the join ----------------------------------------------------------------


def _fire(scar_id: str, session: str, ts: str, recommended: list[str]) -> FireRecord:
    return FireRecord(
        timestamp=ts,
        session_id=session,
        project_id="p",
        scar_id=scar_id,
        scar_name=scar_id,
        scar_version="1",
        event_type=HookEventType.USER_PROMPT_SUBMIT,
        severity=Severity.INFO,
        action=FireAction.INJECTED,
        recommended=recommended,
    )


def _rd(session: str, ts: str, path: str) -> dict:
    return {"session_id": session, "timestamp": ts, "file_path": path}


def test_pointer_stats_counts_a_later_read_of_any_recommended_file():
    fires = [
        _fire("rp", "s1", "2026-09-11T10:00:00+00:00", ["notes/a.md", "notes/b.md"]),
        _fire("rp", "s1", "2026-09-11T11:00:00+00:00", ["notes/c.md"]),
        _fire("rp", "s2", "2026-09-11T10:00:00+00:00", ["notes/a.md"]),
        _fire("other", "s1", "2026-09-11T10:00:00+00:00", []),  # no pointers: not counted
    ]
    reads = [
        _rd("s1", "2026-09-11T10:05:00+00:00", "/home/me/proj/notes/b.md"),  # after fire 1: hit
        _rd("s1", "2026-09-11T09:00:00+00:00", "/home/me/proj/notes/c.md"),  # before fire 2: miss
        _rd("s2", "2026-09-11T10:30:00+00:00", "/home/me/proj/notes/zz_a.md"),  # different file
    ]
    [st] = pointer_stats(fires, reads)
    assert st.scar_id == "rp"
    assert st.fires_with_pointers == 3
    assert st.followed_by_read == 1
    assert st.without_read_signal == 0
    assert st.recommended_total == 4
    assert st.unread_files == {"notes/c.md": 1, "notes/a.md": 1}
    assert st.read_rate == 1 / 3


def test_pointer_stats_separates_no_signal_from_not_read():
    fires = [_fire("rp", "s-quiet", "2026-09-11T10:00:00+00:00", ["a.md"])]
    [st] = pointer_stats(fires, reads=[])
    assert st.fires_with_pointers == 1
    assert st.followed_by_read == 0
    assert st.without_read_signal == 1


def test_pointer_stats_matches_bare_names_by_path_suffix_only():
    fires = [_fire("rp", "s1", "2026-09-11T10:00:00+00:00", ["a.md"])]
    # `zza.md` ends with `a.md` but is a different file; `x/a.md` is the file.
    assert pointer_stats(fires, [_rd("s1", "2026-09-11T10:01:00+00:00", "x/zza.md")])[0].followed_by_read == 0
    assert pointer_stats(fires, [_rd("s1", "2026-09-11T10:01:00+00:00", "x/a.md")])[0].followed_by_read == 1
    assert pointer_stats(fires, [_rd("s1", "2026-09-11T10:01:00+00:00", "a.md")])[0].followed_by_read == 1


def test_fire_record_without_recommended_still_validates():
    rec = FireRecord.model_validate(
        {
            "timestamp": "2026-09-11T10:00:00+00:00",
            "session_id": "s",
            "project_id": "p",
            "scar_id": "x",
            "scar_name": "x",
            "scar_version": "1",
            "event_type": "PreToolUse",
            "severity": "warn",
            "action": "logged",
        }
    )
    assert rec.recommended == []


def test_fire_helper_carries_recommended_into_record():
    payload = _prompt("hola")
    fire = Fire(
        scar_id="x",
        scar_name="x",
        scar_version="1",
        severity=Severity.INFO,
        action=FireAction.INJECTED,
        payload=payload,
        recommended=["a.md"],
    )
    assert fire.to_record().recommended == ["a.md"]


# --- CLI ---------------------------------------------------------------------


def test_pointers_cli_reports_rate_and_unread_files(tmp_project: Path):
    store = tmp_project / ".fscars"
    reg = _registry(PointingScar())
    engine.run(_prompt("first"), registry=reg, log_root=store)
    engine.run(_read("/tmp/p/notes/a.md"), registry=reg, log_root=store)
    engine.run(_prompt("second", session="s2"), registry=reg, log_root=store)
    engine.run(_read("/tmp/p/other.md", session="s2"), registry=reg, log_root=store)

    result = runner.invoke(app, ["pointers", "--project", str(tmp_project)])
    assert result.exit_code == 0, result.output
    assert "points-at-notes" in result.output
    assert "50.0%" in result.output
    assert "notes/b.md" in result.output  # recommended twice, never opened


def test_pointers_cli_with_nothing_recorded(tmp_project: Path):
    result = runner.invoke(app, ["pointers", "--project", str(tmp_project)])
    assert result.exit_code == 0, result.output
    assert "No fires with recommended files yet" in result.output
