"""Ruff lint (#600) with a ratchet, in the required ``unit`` job.

Rules and the reason for each are in ``[tool.ruff]`` of ``pyproject.toml``.
Findings that predate the rules are in ``tests/lint_baseline.toml`` (rule, file,
normalised line text, count; see ``tests/ratchet.py``); a new finding fails, and so does a baselined one that was fixed, so the
file only shrinks. After fixing, run ``python tests/test_lint.py --write-baseline``.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ratchet  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests" / "lint_baseline.toml"
HEADER = (
    "# Ruff findings that predate #600: a ratchet that may only shrink.\n"
    "# Regenerate with `python tests/test_lint.py --write-baseline` after fixing."
)


def run_ruff(*paths: str, root: Path = ROOT) -> ratchet.Found:
    proc = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format", "json", *paths],
        cwd=root, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode in (0, 1), proc.stderr
    items = [
        (item["code"], Path(item["filename"]).resolve().relative_to(root.resolve()).as_posix(), item["location"]["row"])
        for item in json.loads(proc.stdout)
    ]
    return ratchet.collect(root, items)


def test_lint_matches_baseline() -> None:
    problems = ratchet.diff(run_ruff("."), ratchet.load(BASELINE))
    assert not problems, "\n".join(problems)


def test_deliberate_finding_fails(tmp_path: Path) -> None:
    # On a copy: other tests read and build the real tree at the same time (#680).
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    bad = tmp_path / "tests" / "_tmp_lint_probe.py"
    bad.parent.mkdir()
    bad.write_text("import os\nopen('x')\n", encoding="utf-8")
    found = run_ruff("tests/_tmp_lint_probe.py", root=tmp_path)
    rules = {rule for rule, _, _ in found}
    assert {"F401", "PLW1514"} <= rules
    assert ratchet.diff(found, ratchet.load(BASELINE))


def test_vendored_directories_are_excluded() -> None:
    manifest = yaml.safe_load((ROOT / ".apipe" / "pipeline.yaml").read_text(encoding="utf-8"))
    excluded = set(
        tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]["extend-exclude"]
    )
    assert set(manifest["vendored"]) <= excluded


@pytest.mark.parametrize("rule", ["F", "B", "PLW1514", "S602", "S604", "BLE"])
def test_required_rules_selected(rule: str) -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert rule in cfg["tool"]["ruff"]["lint"]["select"]


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-baseline"]:
        ratchet.dump(BASELINE, HEADER, run_ruff("."))
