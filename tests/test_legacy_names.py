"""Legacy project names must not return (decision `agentic-pipeline-rename`, #622)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

SCAN = ("src", "docs", "skills", "scripts", "AGENTS.md", "CLAUDE.md", "README*", "NORTH-STAR.md")

LEGACY = re.compile(r"hpipe|hermes_pipeline|hermes-pipeline", re.IGNORECASE)

# path -> reason. Every entry must match at least once, or the test fails.
ALLOW: dict[str, str] = {
    "docs/decisions/agentic-pipeline-rename.md": "decision record describing the rename",
    "src/agentic_pipeline/install_claude.py": (
        "recognises pre-rename guard hook entries in existing settings so they can be replaced"
    ),
}


def find_hits(root: Path, files: list[str]) -> dict[str, list[int]]:
    hits: dict[str, list[int]] = {}
    for rel in files:
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        lines = [i for i, line in enumerate(text.splitlines(), 1) if LEGACY.search(line)]
        if lines:
            hits[rel] = lines
    return hits


def check(hits: dict[str, list[int]], allow: dict[str, str]) -> list[str]:
    problems = [f"{p}:{lines}: legacy name" for p, lines in sorted(hits.items()) if p not in allow]
    problems += [f"stale allow-list entry: {p}" for p in sorted(allow) if p not in hits]
    return problems


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *SCAN],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [f for f in out.split("\0") if f]


def test_no_legacy_names_in_tracked_files() -> None:
    assert check(find_hits(REPO, tracked_files()), ALLOW) == []


def test_inserted_legacy_name_is_found(tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text("import hermes_pipeline\n", encoding="utf-8")
    problems = check(find_hits(tmp_path, ["ok.py", "bad.py"]), {})
    assert problems == ["bad.py:[1]: legacy name"]


@pytest.mark.parametrize("text", ["HPIPE_HOME", "hpipe-guard", "hermes-pipeline"])
def test_patterns_match_case_insensitively(text: str) -> None:
    assert LEGACY.search(text)


def test_stale_allow_list_entry_fails(tmp_path: Path) -> None:
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    problems = check(find_hits(tmp_path, ["ok.py"]), {"ok.py": "no longer needed"})
    assert problems == ["stale allow-list entry: ok.py"]
