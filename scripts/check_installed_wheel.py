"""Install the built wheel in an empty environment and check that a scar fires.

The test suite runs from the repository, where every package is importable, so it
cannot see what the wheel leaves out. From v0.1.0 to v0.4.1 the wheel shipped without
`cookbook`: `pip install fscars` succeeded and no scar ever fired.

This check uses only what a user gets: the wheel, the `fscar` command, and the hook
command that `fscar init` writes to `.claude/settings.json`.

    python -m build
    python scripts/check_installed_wheel.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCAR_ID = "large-write-review"


def main() -> None:
    wheels = list(Path("dist").resolve().glob("*.whl"))
    if len(wheels) != 1:
        sys.exit(f"[FAIL] expected exactly one wheel in dist/, found {len(wheels)}")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        venv, project = Path(tmp, "venv"), Path(tmp, "project")
        project.mkdir()
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)

        # PYTHON* could put the source tree on the path or hide an encoding bug;
        # FSCARS_* could point the hook at scars outside the project.
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "FSCARS_"))}
        env["PATH"] = str(venv / ("Scripts" if os.name == "nt" else "bin")) + os.pathsep + env["PATH"]
        env["COLUMNS"] = "200"  # keep `fscar list` from wrapping the scar ids

        def run(command: str, stdin: str = "") -> str:
            """Run a shell command from the empty project, as the user or the host agent does."""
            print(f"$ {command}", flush=True)
            result = subprocess.run(
                command, shell=True, cwd=project, env=env, input=stdin, stdout=subprocess.PIPE, encoding="utf-8"
            )
            print(result.stdout, flush=True)
            if result.returncode != 0:
                sys.exit(f"[FAIL] exit code {result.returncode}: {command}")
            return result.stdout

        run(f'python -m pip install --quiet --disable-pip-version-check "{wheels[0]}"')
        run("fscar init")
        if SCAR_ID not in run("fscar list"):
            sys.exit(f"[FAIL] `fscar list` does not show {SCAR_ID}: the wheel loads no starter scars")

        settings = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))
        hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        event = {
            "session_id": "wheel-check",
            "cwd": str(project),
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "tool_input": {"file_path": "big.py", "content": "x = 1\n" * 250},
        }
        reply = json.loads(run(hook, stdin=json.dumps(event)))
        if SCAR_ID not in reply.get("hookSpecificOutput", {}).get("additionalContext", ""):
            sys.exit(f"[FAIL] a 250-line write did not fire {SCAR_ID}")

        # A failed log write is silent by design, so the row itself is the only evidence.
        log = project / ".fscars" / "logs" / "fires.jsonl"
        if not log.exists() or SCAR_ID not in log.read_text(encoding="utf-8"):
            sys.exit(f"[FAIL] {SCAR_ID} fired but left no row in .fscars/logs/fires.jsonl")

    print(f"[OK] {wheels[0].name}: installed, scars loaded, {SCAR_ID} fired and logged")


if __name__ == "__main__":
    main()
