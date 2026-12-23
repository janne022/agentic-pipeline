"""Legacy project names must not return (decision `agentic-pipeline-rename`, #622)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

SCAN = (
    "src",
    "docs",
    "skills",
    "scripts",
    "AGENTS.md",
    "CLAUDE.md",
    "README*",
    "NORTH-STAR.md",
    "tests",
    ".apipe",
    "plugins",
    ".github",
)

# Tracked under SCAN but not config: run output and tickets (which quote old names).
EXCLUDE_PREFIXES = (".apipe/artifacts/", ".apipe/tickets/")

BINARY_EXTENSIONS = frozenset(
    {"png", "jpg", "gif", "ico", "pdf", "woff", "woff2", "ttf", "zip", "gz", "db", "sqlite", "duckdb"}
)

LEGACY = re.compile(r"hpipe|hermes_pipeline|hermes-pipeline", re.IGNORECASE)

# path -> reason. Every entry must match at least once, or the test fails.
ALLOW: dict[str, str] = {
    "docs/decisions/agentic-pipeline-rename.md": "decision record describing the rename",
    "src/agentic_pipeline/install_claude.py": (
        "recognises pre-rename guard hook entries in existing settings so they can be replaced"
    ),
    "tests/test_legacy_names.py": "this test names the legacy patterns it searches for",
    "tests/fixtures/pr_template/v0_1_0.md": (
        "byte copy of the PR template v0.1.0 wrote into targets, which `apipe init` must recognise"
    ),
    "tests/test_install_claude.py": (
        "fixture of pre-rename guard hook entries that install must recognise and replace"
    ),
}


def find_hits(
    root: Path, files: list[str], undecodable: list[str] | None = None
) -> dict[str, list[int]]:
    """Lines with a legacy name per file; files that cannot be read go to `undecodable`."""
    hits: dict[str, list[int]] = {}
    for rel in files:
        path = root / rel
        if path.suffix.lower().lstrip(".") in BINARY_EXTENSIONS:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            if undecodable is not None:
                undecodable.append(rel)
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
    return [f for f in out.split("\0") if f and not f.startswith(EXCLUDE_PREFIXES)]


def test_no_legacy_names_in_tracked_files() -> None:
    undecodable: list[str] = []
    hits = find_hits(REPO, tracked_files(), undecodable)
    assert undecodable == [], f"cannot decode as UTF-8 (add to BINARY_EXTENSIONS?): {undecodable}"
    assert check(hits, ALLOW) == []


def test_undecodable_non_binary_file_is_reported(tmp_path: Path) -> None:
    (tmp_path / "bad.txt").write_bytes(b"\xff\xfe\x00 not utf-8 \x80")
    (tmp_path / "img.png").write_bytes(b"\x89PNG\xff\xff")
    undecodable: list[str] = []
    find_hits(tmp_path, ["bad.txt", "img.png"], undecodable)
    assert undecodable == ["bad.txt"]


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
