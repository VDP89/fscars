"""Cases the cold audit of 0.10.0 asked for: template inertia, one rate, instants, guards."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from cookbook.scars.recall_pointer import RecallPointerScar, _parse_index
from fscars.adapters.codex import CodexAdapter
from fscars.cli.commands.init import INDEX_TEMPLATE, scaffold_index
from fscars.cli.main import app
from fscars.core import engine
from fscars.core.engine import ScarRegistry
from fscars.core.fire import Action as FireAction
from fscars.core.fire import FireRecord, Severity
from fscars.core.log import read_fires
from fscars.core.payload import HookEventType, HookPayload
from fscars.core.reads import pointer_stats
from fscars.core.scar import FunctionalScar, ScarOutput
from fscars.core.store import default_store
from fscars.run_hook import _automatic_prompt_prefixes

runner = CliRunner()


# --- P0-1: the seeded index must be inert ------------------------------------


def test_index_template_parses_to_no_entries():
    assert _parse_index(INDEX_TEMPLATE) == []


def test_parse_index_handles_comment_blocks_and_versions():
    text = (
        "<!-- opening\n"
        "- [x](ghost/a.md) — inside the block, ignored\n"
        "closing --> - [y](real/b.md) — after the block on the same line\n"
        "<!-- one line --> notes/c.md — bare path after an inline comment\n"
        "v1.2 release notes about drainage and backfill\n"
        "- [t](notes/t.md \"Title\") — link with a title\n"
    )
    assert [e[0] for e in _parse_index(text)] == ["real/b.md", "notes/c.md", "notes/t.md"]


def test_fresh_init_never_fires_on_a_plain_prompt(tmp_path: Path):
    result = runner.invoke(app, ["init", str(tmp_path), "--adapter", "claude_code"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".fscars" / "index.md").exists()
    reg = ScarRegistry.load_from_dir(default_store(tmp_path).scars_dir)
    assert "recall-pointer" in [s.scar_id for s in reg.all()]
    payload = HookPayload(
        event_type=HookEventType.USER_PROMPT_SUBMIT,
        prompt="rename the path on line 12 saying what the note settles",
        cwd=str(tmp_path),
        session_id="s1",
    )
    out = engine.run(payload, registry=reg, log_root=tmp_path / ".fscars")
    assert out.matched_scars == []
    assert read_fires(root=tmp_path / ".fscars") == []


def test_scaffold_index_does_not_overwrite(tmp_path: Path):
    store = default_store(tmp_path)
    store.initialize()
    assert scaffold_index(store) is True
    (store.root / "index.md").write_text("- notes/mine.md — my own line\n", encoding="utf-8")
    assert scaffold_index(store) is False
    assert (store.root / "index.md").read_text(encoding="utf-8").startswith("- notes/mine.md")


def test_init_no_scars_skips_the_index(tmp_path: Path):
    result = runner.invoke(app, ["init", str(tmp_path), "--no-scars"])
    assert result.exit_code == 0, result.output
    assert not (tmp_path / ".fscars" / "index.md").exists()


def test_recall_folds_accents_and_reuses_the_ranking(tmp_path: Path):
    (tmp_path / ".fscars").mkdir()
    (tmp_path / ".fscars" / "index.md").write_text(
        "- notas/hidraulica.md — cálculo hidráulico del canal según diseño\n", encoding="utf-8"
    )
    scar = RecallPointerScar()
    p1 = HookPayload(
        event_type=HookEventType.USER_PROMPT_SUBMIT,
        prompt="revisar el calculo hidraulico del diseno",
        cwd=str(tmp_path),
        session_id="s1",
    )
    assert scar.matches(p1)
    assert scar.build_output(p1).recommended == ("notas/hidraulica.md",)
    # a different payload is ranked afresh, never served from the previous one
    p2 = HookPayload(
        event_type=HookEventType.USER_PROMPT_SUBMIT, prompt="nada", cwd=str(tmp_path), session_id="s1"
    )
    assert not scar.matches(p2)


# --- P1-1: one definition of the rate ---------------------------------------


def _fire(scar_id: str, session: str, ts: str, recommended: list[str], action=FireAction.INJECTED) -> FireRecord:
    return FireRecord(
        timestamp=ts,
        session_id=session,
        project_id="p",
        scar_id=scar_id,
        scar_name=scar_id,
        scar_version="1",
        event_type=HookEventType.USER_PROMPT_SUBMIT,
        severity=Severity.INFO,
        action=action,
        recommended=recommended,
    )


def _rd(session: str, ts: str, path: str) -> dict:
    return {"session_id": session, "timestamp": ts, "file_path": path}


def test_read_rate_uses_measured_denominator_like_the_cli():
    fires = [
        _fire("rp", "loud", "2026-09-11T10:00:00+00:00", ["a.md"]),
        _fire("rp", "mute", "2026-09-11T10:00:00+00:00", ["a.md"]),
    ]
    [st] = pointer_stats(fires, [_rd("loud", "2026-09-11T10:01:00+00:00", "x/a.md")])
    assert st.measured == 1
    assert st.read_rate == 1.0
    assert st.unread_files == {}  # the mute session is no signal, not "not read"


def test_read_rate_is_none_when_nothing_measurable():
    [st] = pointer_stats([_fire("rp", "mute", "2026-09-11T10:00:00+00:00", ["a.md"])], [])
    assert st.read_rate is None and st.measured == 0


def test_pointers_cli_prints_the_library_rate(tmp_path: Path):
    store = tmp_path / ".fscars"
    (store / "logs").mkdir(parents=True)
    fires = [
        _fire("rp", "loud", "2026-09-11T10:00:00+00:00", ["a.md"]),
        _fire("rp", "mute", "2026-09-11T10:00:00+00:00", ["a.md"]),
    ]
    (store / "logs" / "fires.jsonl").write_text(
        "".join(f.model_dump_json() + "\n" for f in fires), encoding="utf-8"
    )
    (store / "logs" / "reads.jsonl").write_text(
        json.dumps(_rd("loud", "2026-09-11T10:01:00+00:00", "x/a.md")) + "\n", encoding="utf-8"
    )
    result = runner.invoke(app, ["pointers", "--project", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "100.0%" in result.output


# --- P2: instants, logged-only fires, str recommended, guards ----------------


def test_join_compares_instants_not_strings():
    # fire at 10:00 local (-03:00) = 13:00Z; read at 12:30Z happened BEFORE it
    fires = [_fire("rp", "s", "2026-09-11T10:00:00-03:00", ["a.md"])]
    [st] = pointer_stats(fires, [_rd("s", "2026-09-11T12:30:00+00:00", "a.md")])
    assert st.followed_by_read == 0
    [st] = pointer_stats(fires, [_rd("s", "2026-09-11T13:30:00+00:00", "a.md")])
    assert st.followed_by_read == 1


def test_logged_only_fire_is_not_a_pointer_fire():
    fires = [_fire("rp", "s", "2026-09-11T10:00:00+00:00", ["a.md"], action=FireAction.LOGGED)]
    assert pointer_stats(fires, [_rd("s", "2026-09-11T10:01:00+00:00", "a.md")]) == []


def test_scar_output_recommended_accepts_a_lone_string():
    assert ScarOutput(recommended="a.md").recommended == ("a.md",)
    assert ScarOutput(recommended=["a.md", "b.md"]).recommended == ("a.md", "b.md")


class PointOnly(FunctionalScar):
    scar_id = "point-only"
    name = "point-only"
    rule = "recommends without saying anything"
    severity = Severity.INFO
    event_type = HookEventType.USER_PROMPT_SUBMIT

    def matches(self, payload: HookPayload) -> bool:
        return True

    def build_output(self, payload: HookPayload) -> ScarOutput:
        return ScarOutput(additional_context="see a.md", recommended=("a.md",))


def test_engine_combined_output_carries_recommended(tmp_path: Path):
    reg = ScarRegistry()
    reg.register(PointOnly())
    payload = HookPayload(
        event_type=HookEventType.USER_PROMPT_SUBMIT, prompt="x", cwd="/tmp/p", session_id="s"
    )
    result = engine.run(payload, registry=reg, log_root=tmp_path / ".fscars")
    assert result.output.recommended == ("a.md",)


def test_non_string_file_path_is_no_path():
    payload = HookPayload(
        event_type=HookEventType.POST_TOOL_USE,
        tool_name="Read",
        tool_input={"file_path": ["a.md", "b.md"]},
        cwd="/tmp/p",
        session_id="s",
    )
    assert payload.file_path == ""


def test_codex_adapter_survives_a_non_dict_tool_input():
    payload = CodexAdapter().parse_stdin(
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": "oops", "cwd": "/tmp"}
    )
    assert payload is not None and payload.tool_input == {}


def test_env_override_of_automatic_prefixes(monkeypatch):
    monkeypatch.delenv("FSCARS_AUTOMATIC_PROMPT_PREFIXES", raising=False)
    assert _automatic_prompt_prefixes() == ("<task-notification>", "<scheduled-task")
    monkeypatch.setenv("FSCARS_AUTOMATIC_PROMPT_PREFIXES", "<bot>, <cron>")
    assert _automatic_prompt_prefixes() == ("<bot>", "<cron>")
    monkeypatch.setenv("FSCARS_AUTOMATIC_PROMPT_PREFIXES", "")
    assert _automatic_prompt_prefixes() is None
