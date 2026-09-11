"""Conservative Codex shell-read recognition and reads-log bridge."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fscars.adapters.codex import CodexAdapter
from fscars.core import engine
from fscars.core.engine import ScarRegistry
from fscars.core.payload import HookEventType, HookPayload
from fscars.core.reads import read_reads

POSIX_CWD = "/repo"
WINDOWS_CWD = "D:\\repo"


def _shell_payload(
    command: Any,
    *,
    cwd: str = POSIX_CWD,
    tool_name: str = "Bash",
    event_type: HookEventType = HookEventType.POST_TOOL_USE,
) -> HookPayload:
    return HookPayload(
        event_type=event_type,
        tool_name=tool_name,
        tool_input={"command": command},
        cwd=cwd,
        session_id="s",
    )


READ_COMMAND_CASES = [
    ("cat notes/a.md", POSIX_CWD, "Bash", ["/repo/notes/a.md"]),
    ("cat -n notes/a.md", POSIX_CWD, "Bash", ["/repo/notes/a.md"]),
    ("cat -nE a.md b.md", POSIX_CWD, "Bash", ["/repo/a.md", "/repo/b.md"]),
    ('cat "notes/a b.md"', POSIX_CWD, "Bash", ["/repo/notes/a b.md"]),
    ("/bin/cat ./a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ('cat "C:\\Work Area\\A.md"', POSIX_CWD, "Bash", ["c:/work area/a.md"]),
    ("sed -n '1,20p' notes/a.md", POSIX_CWD, "Bash", ["/repo/notes/a.md"]),
    ("sed --quiet -e '1p' a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("head a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("head -n 5 a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("head -n5 a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("tail -20 a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("tail --lines=10 a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("less a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("rg needle a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ('rg -n -F "two words" "a b.md"', POSIX_CWD, "Bash", ["/repo/a b.md"]),
    ("rg -e needle a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("grep needle a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("grep -n -A 2 needle a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("cat a.md | tee b.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("cat a.md | head -n 5", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("cat a.md\n", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("cat a.md", POSIX_CWD, "shell", ["/repo/a.md"]),
    ("cat a.md", POSIX_CWD, "exec_command", ["/repo/a.md"]),
    (
        "Get-Content -Raw -LiteralPath 'docs\\a b.md'",
        WINDOWS_CWD,
        "Bash",
        ["d:/repo/docs/a b.md"],
    ),
    ("gc -Tail 5 -Path a.md", WINDOWS_CWD, "Bash", ["d:/repo/a.md"]),
    ("echo x > a.md", POSIX_CWD, "Bash", []),
    ("cat a.md > b.md", POSIX_CWD, "Bash", []),
    ("tee b.md", POSIX_CWD, "Bash", []),
    ('python -c "open(\'a.md\').read()"', POSIX_CWD, "Bash", []),
    ("rg needle", POSIX_CWD, "Bash", []),
    ("rg needle a.md b.md", POSIX_CWD, "Bash", []),
    ("rg --files", POSIX_CWD, "Bash", []),
    ("rg -h needle a.md", POSIX_CWD, "Bash", []),
    ("rg -V needle a.md", POSIX_CWD, "Bash", []),
    ("grep -V needle a.md", POSIX_CWD, "Bash", []),
    ("grep -E 'a|b' a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("grep -P 'a[0-9]' a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("rg -I needle a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("rg -P 'a[0-9]' a.md", POSIX_CWD, "Bash", ["/repo/a.md"]),
    ("rg -l needle a.md", POSIX_CWD, "Bash", []),
    ("rg -c needle a.md", POSIX_CWD, "Bash", []),
    ("rg -q needle a.md", POSIX_CWD, "Bash", []),
    ("grep -l needle a.md", POSIX_CWD, "Bash", []),
    ("grep -c needle a.md", POSIX_CWD, "Bash", []),
    ("grep -q needle a.md", POSIX_CWD, "Bash", []),
    ("grep -r needle docs", POSIX_CWD, "Bash", []),
    ("sed -i 's/a/b/' a.md", POSIX_CWD, "Bash", []),
    ("sed '1,20p' a.md", POSIX_CWD, "Bash", []),
    ("sed -n '1,20d' a.md", POSIX_CWD, "Bash", []),
    ("sed -n 'w out.txt' a.md", POSIX_CWD, "Bash", []),
    ("head -f a.md", POSIX_CWD, "Bash", []),
    ("head +5 a.md", POSIX_CWD, "Bash", []),
    ("tail -f a.md", POSIX_CWD, "Bash", []),
    ("tail +5 a.md", POSIX_CWD, "Bash", []),
    ("less +F a.md", POSIX_CWD, "Bash", []),
    ("cat -- -weird.md", POSIX_CWD, "Bash", []),
    ("cat *.md", POSIX_CWD, "Bash", []),
    ("cat $FILE", POSIX_CWD, "Bash", []),
    ('cat "unterminated', POSIX_CWD, "Bash", []),
    ("bash -lc 'cat a.md'", POSIX_CWD, "Bash", []),
    ("Get-Content a.md", POSIX_CWD, "Bash", []),
    ("echo x | cat a.md", POSIX_CWD, "Bash", []),
    ("cat a.md | wc -l", POSIX_CWD, "Bash", []),
    ("grep x a.md | wc -l", POSIX_CWD, "Bash", []),
    ("cat a.md | rg needle b.md", POSIX_CWD, "Bash", []),
    ("cat a.md; echo done", POSIX_CWD, "Bash", []),
    ("cat a.md && echo done", POSIX_CWD, "Bash", []),
    ("cat a.md", "", "Bash", []),
    ("cat a.md", POSIX_CWD, "apply_patch", []),
    ("Get-Content -Wait a.md", WINDOWS_CWD, "Bash", []),
]


@pytest.mark.parametrize(("command", "cwd", "tool_name", "expected"), READ_COMMAND_CASES)
def test_codex_read_paths_table(
    command: str, cwd: str, tool_name: str, expected: list[str]
):
    """The whitelist is based on the canonical Bash hook input contract.

    Source: https://developers.openai.com/codex/hooks documents both
    shell and unified exec as `Bash`, with the command in `tool_input.command`.
    """
    assert CodexAdapter().read_paths(
        _shell_payload(command, cwd=cwd, tool_name=tool_name)
    ) == expected


@pytest.mark.parametrize("command", [None, 7, [], {}, ""])
def test_codex_read_paths_non_string_or_empty_command_is_safe(command: Any):
    assert CodexAdapter().read_paths(_shell_payload(command)) == []


@pytest.mark.parametrize("tool_input", [None, 7, [], ["cat a.md"], "cat a.md"])
def test_codex_post_payload_non_dict_tool_input_is_safe(tool_input: Any):
    payload = CodexAdapter().parse_stdin(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": tool_input,
            "cwd": POSIX_CWD,
        }
    )
    assert payload is not None
    assert payload.tool_input == {}
    assert CodexAdapter().read_paths(payload) == []


def test_codex_read_paths_pre_tool_use_is_not_a_completed_read():
    payload = _shell_payload("cat a.md", event_type=HookEventType.PRE_TOOL_USE)
    assert CodexAdapter().read_paths(payload) == []


def test_engine_logs_each_codex_shell_read_without_renaming_tool(tmp_path: Path):
    (tmp_path / "a.md").write_text("a", encoding="utf-8")
    (tmp_path / "b.md").write_text("b", encoding="utf-8")
    payload = _shell_payload("cat a.md b.md", cwd=str(tmp_path))
    payload.raw = {
        "hook_event_name": "PostToolUse",
        "tool_response": "a\nb\n",
    }
    store = tmp_path / ".fscars"
    result = engine.run(
        payload,
        registry=ScarRegistry(),
        log_root=store,
        adapter=CodexAdapter(),
    )
    assert result.fires == []
    assert payload.tool_name == "Bash"
    assert [row["file_path"] for row in read_reads(root=store)] == [
        f"{str(tmp_path).replace(chr(92), '/').lower()}/a.md",
        f"{str(tmp_path).replace(chr(92), '/').lower()}/b.md",
    ]


def test_codex_official_post_payload_rejects_missing_files_and_directories(tmp_path: Path):
    (tmp_path / "present.md").write_text("content", encoding="utf-8")
    (tmp_path / "folder").mkdir()
    payload = _shell_payload("cat present.md missing.md folder", cwd=str(tmp_path))
    payload.raw = {
        "hook_event_name": "PostToolUse",
        "tool_response": "content\ncat: missing.md: no such file\n",
    }
    assert CodexAdapter().read_paths(payload) == [
        f"{str(tmp_path).replace(chr(92), '/').lower()}/present.md"
    ]


def test_engine_swallows_adapter_read_path_failure(tmp_path: Path, monkeypatch):
    adapter = CodexAdapter()

    def fail(_payload: HookPayload) -> list[str]:
        raise RuntimeError("telemetry failed")

    monkeypatch.setattr(adapter, "read_paths", fail)
    result = engine.run(
        _shell_payload("cat a.md", cwd=str(tmp_path)),
        registry=ScarRegistry(),
        log_root=tmp_path / ".fscars",
        adapter=adapter,
    )
    assert result.exit_code == 0
    assert read_reads(root=tmp_path / ".fscars") == []


@pytest.mark.parametrize(
    "tool_response",
    [
        "",
        "   \r\n",
        "cat : The term 'cat' is not recognized as the name of a cmdlet",
        "bash: cat: command not found",
        "Get-Content: A parameter cannot be found that matches parameter name 'x'",
        "Get-Content : A positional parameter cannot be found that accepts argument 'b.md'.",
        "cat: a.md: No such file or directory",
    ],
)
def test_codex_native_post_requires_transcript_output_without_shell_failure(
    tmp_path: Path, tool_response: str
):
    (tmp_path / "a.md").write_text("content", encoding="utf-8")
    payload = _shell_payload("cat a.md", cwd=str(tmp_path))
    payload.raw = {
        "hook_event_name": "PostToolUse",
        "tool_response": tool_response,
    }
    assert CodexAdapter().read_paths(payload) == []


def test_codex_native_gate_uses_event_shape_not_response_key(tmp_path: Path):
    path = f"{str(tmp_path).replace(chr(92), '/').lower()}/missing.md"
    synthetic = _shell_payload("cat missing.md", cwd=str(tmp_path))
    synthetic.raw = {"tool_response": "synthetic output"}
    assert CodexAdapter().read_paths(synthetic) == [path]

    native = _shell_payload("cat missing.md", cwd=str(tmp_path))
    native.raw = {"hook_event_name": "PostToolUse"}
    assert CodexAdapter().read_paths(native) == []


def test_codex_native_unc_path_does_not_stat_network_share(monkeypatch):
    payload = _shell_payload(r"cat \\server\share\a.md", cwd=WINDOWS_CWD)
    payload.raw = {
        "hook_event_name": "PostToolUse",
        "tool_response": "content",
    }

    def fail_stat(_path: Path) -> bool:
        raise AssertionError("UNC reads must not stat a network share")

    monkeypatch.setattr(Path, "is_file", fail_stat)
    assert CodexAdapter().read_paths(payload) == ["//server/share/a.md"]


@pytest.mark.parametrize("adapter_result", [None, [None, 7], "a.md"])
def test_engine_normalizes_malformed_adapter_read_paths(
    tmp_path: Path, monkeypatch, adapter_result: Any
):
    adapter = CodexAdapter()
    monkeypatch.setattr(adapter, "read_paths", lambda _payload: adapter_result)
    result = engine.run(
        _shell_payload("cat a.md", cwd=str(tmp_path)),
        registry=ScarRegistry(),
        log_root=tmp_path / ".fscars",
        adapter=adapter,
    )
    assert result.exit_code == 0
    assert read_reads(root=tmp_path / ".fscars") == []
