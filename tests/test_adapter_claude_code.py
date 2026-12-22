"""Unit tests for the Claude Code adapter."""

from __future__ import annotations

import json
from pathlib import Path

from fscars.adapters.claude_code import ClaudeCodeAdapter
from fscars.core.payload import HookEventType, HookPayload
from fscars.core.scar import ScarOutput


def test_parse_pre_tool_use():
    raw = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": "src/main.py", "content": "print('hi')"},
        "cwd": "/tmp/p",
        "session_id": "abc",
    }
    payload = ClaudeCodeAdapter().parse_stdin(raw)
    assert payload is not None
    assert payload.event_type == HookEventType.PRE_TOOL_USE
    assert payload.tool_name == "Write"
    assert payload.file_path == "src/main.py"
    assert payload.session_id == "abc"


def test_parse_unknown_event_returns_none():
    payload = ClaudeCodeAdapter().parse_stdin({"hook_event_name": "MysteryEvent"})
    assert payload is None


def test_parse_user_prompt_submit():
    payload = ClaudeCodeAdapter().parse_stdin(
        {"hook_event_name": "UserPromptSubmit", "prompt": "do thing", "cwd": "/tmp/x"}
    )
    assert payload is not None
    assert payload.event_type == HookEventType.USER_PROMPT_SUBMIT
    assert payload.prompt == "do thing"


def test_emit_empty_output_is_compact():
    out = ClaudeCodeAdapter().emit_output(ScarOutput())
    assert out == "{}"


def _payload(event: str) -> HookPayload:
    return ClaudeCodeAdapter().parse_stdin(
        {"hook_event_name": event, "tool_name": "Write", "tool_input": {}, "cwd": ".", "session_id": "s"}
    )


def test_emit_output_pretool_block_is_documented_deny():
    out = ClaudeCodeAdapter().emit_output(
        ScarOutput(additional_context="some context", system_message="sys", block=True),
        _payload("PreToolUse"),
    )
    parsed = json.loads(out)
    hs = parsed["hookSpecificOutput"]
    assert hs["hookEventName"] == "PreToolUse"
    assert hs["permissionDecision"] == "deny"
    assert hs["permissionDecisionReason"] == "some context"
    assert "decision" not in hs
    assert parsed["systemMessage"] == "sys"


def test_emit_output_pretool_warn_carries_event_name():
    out = ClaudeCodeAdapter().emit_output(ScarOutput(additional_context="ctx"), _payload("PreToolUse"))
    parsed = json.loads(out)
    assert parsed == {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "ctx"}}


def test_emit_output_stop_block_is_top_level():
    out = ClaudeCodeAdapter().emit_output(ScarOutput(additional_context="run the validator", block=True), _payload("Stop"))
    parsed = json.loads(out)
    assert parsed == {"decision": "block", "reason": "run the validator"}


def test_emit_output_stop_without_block_injects_nothing():
    out = ClaudeCodeAdapter().emit_output(ScarOutput(additional_context="ctx"), _payload("Stop"))
    assert out == "{}"


def test_emit_output_posttool_context_and_block():
    out = ClaudeCodeAdapter().emit_output(ScarOutput(additional_context="ctx", block=True), _payload("PostToolUse"))
    parsed = json.loads(out)
    assert parsed["decision"] == "block"
    assert parsed["reason"] == "ctx"
    assert parsed["hookSpecificOutput"] == {"hookEventName": "PostToolUse", "additionalContext": "ctx"}


_HANDLER = {"type": "command", "command": ClaudeCodeAdapter.HOOK_COMMAND}
_GROUP = {"hooks": [_HANDLER]}
_FLAT = {"command": ClaudeCodeAdapter.HOOK_COMMAND}  # written up to v0.11.0; Claude Code rejects the whole file
_OTHER = {"matcher": "Bash", "hooks": [{"type": "command", "command": "some-other-hook"}]}


def _write_settings(project: Path, settings: dict) -> Path:
    path = project / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    return path


def test_install_migrates_flat_entries_and_keeps_the_rest(tmp_project: Path):
    permissions = {"deny": ["Bash(rm:*)"]}
    path = _write_settings(tmp_project, {"permissions": permissions, "hooks": {"PreToolUse": [_OTHER, _FLAT]}})
    ClaudeCodeAdapter().install(tmp_project)
    settings = json.loads(path.read_text(encoding="utf-8"))
    assert settings["permissions"] == permissions
    assert settings["hooks"]["PreToolUse"] == [_OTHER, _GROUP]


def test_install_keeps_a_handler_the_user_customized(tmp_project: Path):
    custom = {"matcher": "Write", "hooks": [{**_HANDLER, "command": "/venv/bin/python -m fscars.run_hook", "timeout": 5}]}
    path = _write_settings(tmp_project, {"hooks": {"PreToolUse": [custom]}})
    ClaudeCodeAdapter().install(tmp_project)
    assert json.loads(path.read_text(encoding="utf-8"))["hooks"]["PreToolUse"] == [custom]


def test_uninstall_removes_nested_and_flat_entries(tmp_project: Path):
    shared = {"hooks": [{"type": "command", "command": "mine"}, _HANDLER]}
    path = _write_settings(tmp_project, {"hooks": {"PreToolUse": [_OTHER, _FLAT, _GROUP, shared], "Stop": [_GROUP]}})
    ClaudeCodeAdapter().uninstall(tmp_project)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "hooks": {"PreToolUse": [_OTHER, {"hooks": [{"type": "command", "command": "mine"}]}]}
    }


def test_install_creates_settings(tmp_project: Path):
    adapter = ClaudeCodeAdapter()
    adapter.install(tmp_project)

    settings_path = tmp_project / ".claude" / "settings.json"
    assert settings_path.exists()
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings["hooks"] == {event: [_GROUP] for event in ClaudeCodeAdapter.WANTED_EVENTS}


def test_install_is_idempotent(tmp_project: Path):
    adapter = ClaudeCodeAdapter()
    adapter.install(tmp_project)
    adapter.install(tmp_project)

    settings = json.loads(
        (tmp_project / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    assert settings["hooks"]["PreToolUse"] == [_GROUP]


def test_uninstall_removes_only_fscars_entries(tmp_project: Path):
    adapter = ClaudeCodeAdapter()
    settings_path = tmp_project / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"command": "some-other-hook"},
                        {"command": ClaudeCodeAdapter.HOOK_COMMAND},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    adapter.uninstall(tmp_project)
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    pre = settings["hooks"]["PreToolUse"]
    assert pre == [{"command": "some-other-hook"}]
