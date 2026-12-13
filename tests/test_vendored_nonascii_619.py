"""The vendored gate runner on a diff with non-ASCII text, on every platform (#619).

The diff adds a file with ``Í`` (C3 8D), an invalid UTF-8 byte (FF) and an ASCII
finding. The vendored ``run_gate.py`` runs as a subprocess in a scratch repository
and must neither crash nor miss the ASCII finding. No skip on Windows.
Trigger text is built at run time so the repo's own gates do not flag this file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

VENDORED = Path(__file__).resolve().parent.parent / ".apipe" / "pipeline"
_IDENT = ["-c", "user.email=t@t", "-c", "user.name=t"]
LAZY = "raise Not" + "ImplementedError"
SECRET = "AK" + "IA" + "Q7ZX4M2WJ9PLK3VB"
BODY = (
    b"def f():\n"
    b"    pass  # \xc3\x8d \xff\n"
    b"    " + LAZY.encode() + b"\n"
    b"k = '" + SECRET.encode() + b"'\n"
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *_IDENT, *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "r"
    (r / ".apipe").mkdir(parents=True)
    shutil.copytree(VENDORED, r / ".apipe" / "pipeline",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (r / ".apipe" / "pipeline.yaml").write_text("version: 1\nstacks: [python]\n")
    (r / ".gitignore").write_text(".apipe/artifacts/\n__pycache__/\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    (r / "a.py").write_text("x = 1\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "base")
    (r / "c.py").write_bytes(BODY)
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "work")
    return r


def _run(repo: Path, tmp_path: Path, gate: str) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GITHUB_", "APIPE_", "PYTHONUTF8", "PYTHONIOENCODING"))}
    env.update(HOME=str(tmp_path), APIPE_DIFF_SOURCE="HEAD~1...HEAD")
    proc = subprocess.run(
        [sys.executable, str(repo / ".apipe" / "pipeline" / "run_gate.py"), gate],
        cwd=repo, env=env, capture_output=True, timeout=120)
    return proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", "replace")


@pytest.mark.parametrize("gate,line", [("secrets", "c.py:4"), ("g0-laziness", "c.py:3")])
def test_vendored_runner_reports_the_ascii_finding_next_to_non_ascii(repo, tmp_path, gate, line):
    code, text = _run(repo, tmp_path, gate)
    assert "Traceback" not in text, text
    assert code == 1, text
    assert line in text, text
