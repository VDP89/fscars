"""End-to-end test for the run_hook entrypoint."""

from __future__ import annotations

import io
import json
import sys

import pytest

from fscars import run_hook
from fscars.adapters.codex import CODEX_AUTOMATIC_PROMPT_PREFIXES, CodexAdapter
from fscars.cli.commands.init import scaffold_scars
from fscars.core.log import read_fires
from fscars.core.reads import read_reads
from fscars.core.store import default_store


def test_run_hook_with_no_input_exits_clean(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    code = run_hook.main([])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "{}"


def test_run_hook_with_unknown_event_emits_empty(monkeypatch, capsys):
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps({"hook_event_name": "Mystery"})),
    )
    code = run_hook.main([])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "{}"


def test_run_hook_with_malformed_tool_name_exits_clean(monkeypatch, capsys):
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            json.dumps(
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": ["apply_patch"],
                    "tool_input": {"command": "*** Begin Patch"},
                }
            )
        ),
    )
    code = run_hook.main(["--adapter", "codex"])
    assert code == 0
    assert capsys.readouterr().out == "{}"


@pytest.mark.parametrize("marker", CODEX_AUTOMATIC_PROMPT_PREFIXES)
def test_run_hook_codex_filters_each_adapter_marker(
    marker, monkeypatch, tmp_path, capsys
):
    """Codex automatic prompts stay silent and never create fire records.

    Shared task/schedule markers are the v0.10 census defaults
    (doi:10.5281/zenodo.22709602). The Codex-specific marker is present in
    source; whether it reaches this hook is unverified and filtering it is
    harmless if it does not:
    https://github.com/openai/codex/blob/main/
    codex-rs/core/src/context/subagent_notification.rs

    The payload field is documented at:
    https://developers.openai.com/codex/hooks
    """
    observed = []
    real_run = run_hook.engine.run

    def capture_result(*args, **kwargs):
        result = real_run(*args, **kwargs)
        observed.append(result)
        return result

    monkeypatch.setattr(run_hook.engine, "run", capture_result)
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            json.dumps(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": f"{marker} generated turn",
                    "cwd": str(tmp_path),
                    "session_id": "automatic",
                }
            )
        ),
    )
    monkeypatch.chdir(tmp_path)

    code = run_hook.main(["--adapter", "codex"])

    assert code == 0
    assert capsys.readouterr().out == "{}"
    assert len(observed) == 1 and observed[0].filtered_automatic_prompt is True
    assert read_fires(root=tmp_path / ".fscars") == []


def test_run_hook_environment_prefix_override_wins_over_codex_defaults(monkeypatch):
    adapter = CodexAdapter()
    monkeypatch.delenv("FSCARS_AUTOMATIC_PROMPT_PREFIXES", raising=False)
    assert run_hook._automatic_prompt_prefixes(adapter) == CODEX_AUTOMATIC_PROMPT_PREFIXES
    monkeypatch.setenv("FSCARS_AUTOMATIC_PROMPT_PREFIXES", "<only-this>")
    assert run_hook._automatic_prompt_prefixes(adapter) == ("<only-this>",)
    monkeypatch.setenv("FSCARS_AUTOMATIC_PROMPT_PREFIXES", "")
    assert run_hook._automatic_prompt_prefixes(adapter) is None


def test_run_hook_with_pre_tool_use_invokes_engine(monkeypatch, tmp_path, capsys):
    """A real Write event for a small file should not block, but should run."""
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": "demo/main.py", "content": "print('ok')"},
        "cwd": str(tmp_path),
        "session_id": "test",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.chdir(tmp_path)
    code = run_hook.main([])
    captured = capsys.readouterr()
    # No starter scar should fire on a 1-line file — exit 0, empty payload
    assert code == 0
    assert captured.out in ("{}", "")


def test_run_hook_does_not_fire_in_uninitialized_project(monkeypatch, tmp_path, capsys):
    """Per-project gating: a >200-line write in a project that never ran
    `fscar init` (no `.fscars/scars/`) loads an empty registry, so no scar
    fires even though the file would otherwise trip large-write-review."""
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {
            "file_path": "demo/big.py",
            "content": "\n".join(f"line_{i}" for i in range(220)),
        },
        "cwd": str(tmp_path),
        "session_id": "test",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.chdir(tmp_path)
    code = run_hook.main([])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out in ("{}", "")


def test_run_hook_fires_after_scaffold(monkeypatch, tmp_path, capsys):
    """Companion to the gating test: once `.fscars/scars/` is scaffolded the
    same oversized Write trips large-write-review (Claude Code shape)."""
    scaffold_scars(default_store(tmp_path))
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {
            "file_path": "demo/big.py",
            "content": "\n".join(f"line_{i}" for i in range(220)),
        },
        "cwd": str(tmp_path),
        "session_id": "test",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.chdir(tmp_path)
    code = run_hook.main([])
    parsed = json.loads(capsys.readouterr().out)
    assert code == 0
    assert "large-write-review" in parsed["hookSpecificOutput"]["additionalContext"]


def test_run_hook_codex_permission_request_denies(monkeypatch, tmp_path, capsys):
    """A project scar targeting PermissionRequest that blocks routes through the
    engine and emits the Codex nested deny decision."""
    scars_dir = default_store(tmp_path).scars_dir
    scars_dir.mkdir(parents=True, exist_ok=True)
    (scars_dir / "deny_rm.py").write_text(
        "from fscars.core.fire import Severity\n"
        "from fscars.core.payload import HookEventType, HookPayload\n"
        "from fscars.core.scar import FunctionalScar, ScarOutput\n"
        "\n"
        "class DenyRm(FunctionalScar):\n"
        "    scar_id = 'deny-rm-rf'\n"
        "    name = 'Deny rm -rf'\n"
        "    rule = 'never rm -rf at the root'\n"
        "    severity = Severity.BLOCK\n"
        "    event_type = HookEventType.PERMISSION_REQUEST\n"
        "    tool_matchers = ('Bash',)\n"
        "    def matches(self, payload: HookPayload) -> bool:\n"
        "        return 'rm -rf' in (payload.content or '')\n"
        "    def build_output(self, payload: HookPayload) -> ScarOutput:\n"
        "        return ScarOutput(additional_context='blocked: rm -rf', block=True)\n"
        "\n"
        "scar = DenyRm()\n",
        encoding="utf-8",
    )
    payload = {
        "hook_event_name": "PermissionRequest",
        "tool_name": "Bash",
        "tool_input": {"command": "rm -rf /"},
        "cwd": str(tmp_path),
        "session_id": "t",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.chdir(tmp_path)
    code = run_hook.main(["--adapter", "codex"])
    parsed = json.loads(capsys.readouterr().out)
    # PermissionRequest conveys the deny via JSON only — exit 0, not 2.
    assert code == 0
    decision = parsed["hookSpecificOutput"]["decision"]
    assert decision["behavior"] == "deny"
    assert "rm -rf" in decision["message"]


def test_run_hook_codex_subagent_stop_blocks(monkeypatch, tmp_path, capsys):
    """A SubagentStop scar that blocks emits the top-level decision:block shape."""
    scars_dir = default_store(tmp_path).scars_dir
    scars_dir.mkdir(parents=True, exist_ok=True)
    (scars_dir / "stop_gate.py").write_text(
        "from fscars.core.fire import Severity\n"
        "from fscars.core.payload import HookEventType, HookPayload\n"
        "from fscars.core.scar import FunctionalScar, ScarOutput\n"
        "\n"
        "class CoverageGate(FunctionalScar):\n"
        "    scar_id = 'subagent-coverage-gate'\n"
        "    name = 'Subagent must report coverage'\n"
        "    rule = 'a batch subagent must report coverage before stopping'\n"
        "    severity = Severity.BLOCK\n"
        "    event_type = HookEventType.SUBAGENT_STOP\n"
        "    def matches(self, payload: HookPayload) -> bool:\n"
        "        msg = payload.raw.get('last_assistant_message', '')\n"
        "        return 'coverage' not in msg.lower()\n"
        "    def build_output(self, payload: HookPayload) -> ScarOutput:\n"
        "        return ScarOutput(additional_context='report batch coverage first', block=True)\n"
        "\n"
        "scar = CoverageGate()\n",
        encoding="utf-8",
    )
    payload = {
        "hook_event_name": "SubagentStop",
        "cwd": str(tmp_path),
        "session_id": "t",
        "agent_type": "reviewer",
        "last_assistant_message": "all done",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.chdir(tmp_path)
    code = run_hook.main(["--adapter", "codex"])
    parsed = json.loads(capsys.readouterr().out)
    assert code == 0
    assert parsed["decision"] == "block"
    assert "coverage" in parsed["reason"].lower()


def test_run_hook_codex_apply_patch_emits_native_shape(monkeypatch, tmp_path, capsys):
    """A Codex apply_patch over a >200-line .py file routes through the engine
    (large-write-review fires) and emits the Codex native response shape."""
    scaffold_scars(default_store(tmp_path))  # project must have the scar to fire it
    body = "\n".join(f"+line_{i}" for i in range(220))
    patch = f"*** Begin Patch\n*** Update File: demo/big.py\n@@\n{body}\n*** End Patch\n"
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"command": patch},
        "cwd": str(tmp_path),
        "session_id": "test",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.chdir(tmp_path)
    code = run_hook.main(["--adapter", "codex"])
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    # large-write-review is WARN, not block → context injected, exit 0.
    assert code == 0
    assert parsed["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert "large-write-review" in parsed["hookSpecificOutput"]["additionalContext"]


def test_run_hook_codex_post_bash_logs_read_end_to_end(monkeypatch, tmp_path, capsys):
    project = tmp_path / "project"
    launcher = tmp_path / "launcher"
    project.mkdir()
    launcher.mkdir()
    notes = project / "notes"
    notes.mkdir()
    (notes / "a.md").write_text("hello", encoding="utf-8")
    payload = {
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "cat notes/a.md"},
        "tool_response": "hello\n",
        "cwd": str(project),
        "session_id": "read-session",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.chdir(launcher)

    code = run_hook.main(["--adapter", "codex"])

    assert code == 0
    assert capsys.readouterr().out == "{}"
    rows = read_reads(root=project / ".fscars")
    assert len(rows) == 1
    assert rows[0]["file_path"].endswith("/notes/a.md")
    assert rows[0]["session_id"] == "read-session"
    assert not (launcher / ".fscars").exists()


def test_run_hook_emits_utf8_even_when_stdout_defaults_to_cp1252(monkeypatch, tmp_path):
    """Regression: a scar message with a non-ASCII char (the em-dash in
    large-write-review) must be written as valid UTF-8 even when stdout
    defaults to cp1252, as it does on a Windows console. Without forcing
    UTF-8, the em-dash is written as byte 0x97 and the host agent (Codex /
    Claude Code) cannot decode the hook output."""
    scaffold_scars(default_store(tmp_path))  # project must have the scar to fire it
    raw = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(raw, encoding="cp1252", newline=""))

    body = "\n".join(f"+line_{i}" for i in range(220))
    patch = f"*** Begin Patch\n*** Update File: demo/big.py\n@@\n{body}\n*** End Patch\n"
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"command": patch},
        "cwd": str(tmp_path),
        "session_id": "t",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.chdir(tmp_path)

    run_hook.main(["--adapter", "codex"])
    sys.stdout.flush()
    out_bytes = raw.getvalue()

    out_bytes.decode("utf-8")  # must not raise
    assert b"\xe2\x80\x94" in out_bytes  # UTF-8 em-dash present
    assert b"\x97" not in out_bytes  # not the cp1252 single byte


def test_force_utf8_io_reconfigures_stdin_and_stdout(monkeypatch):
    """Regression (both directions): `_force_utf8_io` must switch stdin and
    stdout to UTF-8 so the host<->hook contract stays UTF-8 regardless of the
    platform default (cp1252 on a Windows console). This covers the input
    direction — a payload with accented text in `tool_input` is read as UTF-8,
    not misread as cp1252 mojibake — as well as the output direction."""
    in_stream = io.TextIOWrapper(io.BytesIO(b"{}"), encoding="cp1252")
    out_stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    assert in_stream.encoding == "cp1252"
    assert out_stream.encoding == "cp1252"

    monkeypatch.setattr("sys.stdin", in_stream)
    monkeypatch.setattr("sys.stdout", out_stream)
    run_hook._force_utf8_io()

    assert in_stream.encoding.replace("-", "").lower() == "utf8"
    assert out_stream.encoding.replace("-", "").lower() == "utf8"


_DENY_WRITE_SCAR = (
    "from fscars.core.fire import Severity\n"
    "from fscars.core.payload import HookEventType, HookPayload\n"
    "from fscars.core.scar import FunctionalScar, ScarOutput\n"
    "\n"
    "class DenyRaw(FunctionalScar):\n"
    "    scar_id = 'deny-raw'\n"
    "    name = 'Deny writes to data/raw'\n"
    "    rule = 'never write data/raw'\n"
    "    severity = Severity.BLOCK\n"
    "    event_type = HookEventType.PRE_TOOL_USE\n"
    "    def matches(self, payload: HookPayload) -> bool:\n"
    "        return 'data/raw' in payload.file_path\n"
    "    def build_output(self, payload: HookPayload) -> ScarOutput:\n"
    "        return ScarOutput(additional_context='Blocked: data/raw is read-only.', block=True)\n"
    "\n"
    "scar = DenyRaw()\n"
)


def test_run_hook_env_dirs_keep_project_clean_and_deny_reaches_stderr(monkeypatch, tmp_path, capsys):
    """FSCARS_SCARS_DIR / FSCARS_LOG_ROOT load scars and write logs outside the
    project; a Claude Code PreToolUse block emits the documented deny shape,
    writes the reason to stderr and exits 2."""
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    (outside / "scars").mkdir(parents=True)
    project.mkdir()
    (outside / "scars" / "deny_raw.py").write_text(_DENY_WRITE_SCAR, encoding="utf-8")
    monkeypatch.setenv("FSCARS_SCARS_DIR", str(outside / "scars"))
    monkeypatch.setenv("FSCARS_LOG_ROOT", str(outside / "store"))
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": "data/raw/x.csv", "content": "a"},
        "cwd": str(project),
        "session_id": "t",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = run_hook.main([])
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert code == 2
    assert parsed["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "read-only" in parsed["hookSpecificOutput"]["permissionDecisionReason"]
    assert "read-only" in captured.err
    assert not (project / ".fscars").exists()
    assert (outside / "store" / "logs" / "fires.jsonl").exists()


_GATE_SCAR = (
    "from fscars.core.fire import Severity\n"
    "from fscars.core.payload import HookEventType, HookPayload\n"
    "from fscars.core.scar import FunctionalScar, ScarOutput\n"
    "\n"
    "class Gate(FunctionalScar):\n"
    "    scar_id = 'gate'\n"
    "    name = 'Validate before finishing'\n"
    "    rule = 'run the validator before you finish'\n"
    "    severity = Severity.BLOCK\n"
    "    event_type = HookEventType('EVENT')\n"
    "    def matches(self, payload: HookPayload) -> bool:\n"
    "        return True\n"
    "    def build_output(self, payload: HookPayload) -> ScarOutput:\n"
    "        return ScarOutput(additional_context='Run the validator before you finish.', block=True)\n"
    "\n"
    "scar = Gate()\n"
)


def _run_gate(monkeypatch, tmp_path, capsys, adapter: str, event: str):
    scars = tmp_path / "outside" / "scars"
    scars.mkdir(parents=True)
    (scars / "gate.py").write_text(_GATE_SCAR.replace("EVENT", event), encoding="utf-8")
    monkeypatch.setenv("FSCARS_SCARS_DIR", str(scars))
    monkeypatch.setenv("FSCARS_LOG_ROOT", str(tmp_path / "outside" / "store"))
    payload = {
        "hook_event_name": event,
        "tool_name": "Bash",
        "tool_input": {"command": "echo hi"},
        "prompt": "do it",
        "cwd": str(tmp_path),
        "session_id": "t",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = run_hook.main(["--adapter", adapter])
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


_REASON = "Run the validator before you finish."


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop", "SubagentStop"])
def test_run_hook_codex_block_is_json_with_exit_zero(monkeypatch, tmp_path, capsys, event):
    """Codex ignores the JSON of a hook that exits 2, on every blocking event."""
    code, parsed, err = _run_gate(monkeypatch, tmp_path, capsys, "codex", event)
    assert code == 0
    assert err == ""
    if event == "PreToolUse":
        assert parsed["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert parsed["hookSpecificOutput"]["permissionDecisionReason"] == _REASON
    else:
        assert parsed["decision"] == "block"
        assert parsed["reason"] == _REASON


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop"])
def test_run_hook_claude_code_block_exits_two_with_reason_on_stderr(monkeypatch, tmp_path, capsys, event):
    code, _, err = _run_gate(monkeypatch, tmp_path, capsys, "claude_code", event)
    assert code == 2
    assert err == _REASON


def test_run_hook_block_reason_reaches_stderr_as_utf8(monkeypatch, tmp_path):
    """On a Windows console stderr defaults to cp1252; Claude Code reads the block reason from it as UTF-8."""
    scars = tmp_path / "scars"
    scars.mkdir()
    reason = "Falta la verificación — no cierres."
    (scars / "gate.py").write_text(_GATE_SCAR.replace("EVENT", "Stop").replace(_REASON, reason), encoding="utf-8")
    monkeypatch.setenv("FSCARS_SCARS_DIR", str(scars))
    monkeypatch.setenv("FSCARS_LOG_ROOT", str(tmp_path / "store"))
    payload = {"hook_event_name": "Stop", "cwd": str(tmp_path), "session_id": "t"}
    raw = io.BytesIO()
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr("sys.stderr", io.TextIOWrapper(raw, encoding="cp1252", errors="backslashreplace"))
    assert run_hook.main(["--adapter", "claude_code"]) == 2
    sys.stderr.flush()
    assert raw.getvalue().decode("utf-8") == reason


@pytest.mark.parametrize("adapter", ["codex", "claude_code"])
def test_run_hook_warning_exits_zero_with_empty_stderr(monkeypatch, tmp_path, capsys, adapter):
    warn = _GATE_SCAR.replace("block=True", "block=False")
    monkeypatch.setattr(sys.modules[__name__], "_GATE_SCAR", warn)
    code, parsed, err = _run_gate(monkeypatch, tmp_path, capsys, adapter, "PreToolUse")
    assert (code, err) == (0, "")
    assert parsed["hookSpecificOutput"] == {"hookEventName": "PreToolUse", "additionalContext": _REASON}


@pytest.mark.parametrize("adapter", ["codex", "claude_code"])
def test_run_hook_block_reason_falls_back_to_system_message(monkeypatch, tmp_path, capsys, adapter):
    scar = _GATE_SCAR.replace("additional_context=", "system_message=")
    assert scar != _GATE_SCAR
    monkeypatch.setattr(sys.modules[__name__], "_GATE_SCAR", scar)
    _, parsed, err = _run_gate(monkeypatch, tmp_path, capsys, adapter, "Stop")
    assert parsed == {"decision": "block", "reason": _REASON, "systemMessage": _REASON}
    assert err == ("" if adapter == "codex" else _REASON)


@pytest.mark.parametrize("adapter", ["codex", "claude_code"])
def test_run_hook_stop_block_is_top_level_only(monkeypatch, tmp_path, capsys, adapter):
    _, parsed, _ = _run_gate(monkeypatch, tmp_path, capsys, adapter, "Stop")
    assert parsed == {"decision": "block", "reason": _REASON}


def test_run_hook_codex_pretool_deny_exits_zero_with_json(monkeypatch, tmp_path, capsys):
    """Codex honors a PreToolUse deny only as JSON with exit 0 (exit 2 = failed hook, call proceeds)."""
    outside = tmp_path / "outside"
    (outside / "scars").mkdir(parents=True)
    (outside / "scars" / "deny_raw.py").write_text(_DENY_WRITE_SCAR, encoding="utf-8")
    monkeypatch.setenv("FSCARS_SCARS_DIR", str(outside / "scars"))
    monkeypatch.setenv("FSCARS_LOG_ROOT", str(outside / "store"))
    patch = "*** Begin Patch\n*** Add File: data/raw/x.csv\n+a\n*** End Patch\n"
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"command": patch, "file_path": "data/raw/x.csv"},
        "cwd": str(tmp_path),
        "session_id": "t",
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = run_hook.main(["--adapter", "codex"])
    parsed = json.loads(capsys.readouterr().out)
    assert code == 0
    assert parsed["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "read-only" in parsed["hookSpecificOutput"]["permissionDecisionReason"]
