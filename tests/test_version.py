"""The version is declared on three surfaces; nothing tied them together.

`RELEASE.md` step 1 mentions only `pyproject.toml`, and the 0.9.0 release got
all three right from memory. This pins them so the next one does not have to.
"""

from __future__ import annotations

import re
from pathlib import Path

import fscars

_ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    """Read the version without tomllib: it is stdlib only from 3.11, and
    `requires-python` is >=3.10. A test that pins the version must not be the
    thing that breaks the 3.10 CI jobs."""
    text = (_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, "no version declared in pyproject.toml"
    return match.group(1)


def test_package_version_matches_pyproject():
    assert fscars.__version__ == _pyproject_version()


def test_readme_status_line_matches_pyproject():
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    found = re.findall(r"\*\*alpha \(v([0-9]+\.[0-9]+\.[0-9]+)\)\*\*", readme)
    assert found, "README status line no longer declares a version"
    assert set(found) == {_pyproject_version()}


def test_changelog_has_an_entry_for_the_current_version():
    changelog = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{_pyproject_version()}]" in changelog
