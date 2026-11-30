"""Run the installed toolkit, never resolve it through the target's uv project."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import mergerepo


@pytest.mark.parametrize("artifact, exit_code, expected", [
    ('{"gates": [{"name": "unit", "status": "PASS"}]}', 0, [("unit", "PASS")]),
    ('{"gates": [{"name": "unit", "status": "FAIL"}]}', 1, [("unit", "FAIL")]),
    (None, 0, [("artifact", "missing after exit 0")]),
    ("not JSON", 0, [("artifact", "unreadable")]),
    ("missing executable", 2, None),
    ("not executable", 2, None),
])
def test_ladder_uses_toolkit_executable_with_uv_available(
    monkeypatch, tmp_path, artifact, exit_code, expected
):
    toolkit = tmp_path / "toolkit" / "bin"
    toolkit.mkdir(parents=True)
    target = tmp_path / "target"
    target.mkdir()
    record = tmp_path / "invocation.json"
    apipe = toolkit / "apipe"
    if artifact != "missing executable":
        apipe.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\nfrom pathlib import Path\n"
            f"Path({str(record)!r}).write_text(json.dumps({{"
            "'argv': sys.argv, 'cwd': str(Path.cwd())}))\n"
            f"artifact = {artifact!r}\n"
            "if artifact is not None:\n"
            "    path = Path('.apipe/artifacts/last-check.json')\n"
            "    path.parent.mkdir(parents=True, exist_ok=True)\n"
            "    path.write_text(artifact)\n"
            f"sys.exit({exit_code})\n"
        )
        apipe.chmod(0o644 if artifact == "not executable" else 0o755)
    uv = toolkit / "uv"
    uv.write_text("#!/bin/sh\nexit 99\n")
    uv.chmod(0o755)
    monkeypatch.setenv("PATH", str(toolkit))
    assert mergerepo.shutil.which("uv") == str(uv)
    monkeypatch.setattr(mergerepo.sys, "executable", str(toolkit / "python"))
    monkeypatch.setattr(mergerepo, "fetch_base", lambda *args: (True, ""))
    worktrees = []

    def git_plumbing(argv):
        if "add" in argv:
            worktree = Path(argv[-2])
            worktree.mkdir()
            worktrees.append(worktree)
            assert argv[-1] == "a" * 40
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mergerepo, "_run", git_plumbing)
    rc, checks = mergerepo._run_ladder_in_worktree(target, "a" * 40, "origin/release")
    assert rc == exit_code
    assert worktrees and not worktrees[0].exists()
    if expected is None:
        assert not record.exists()
        assert checks[0][0] == "ladder"
        assert checks[0][1].startswith("FAIL:")
        assert str(apipe) in checks[0][1]
    else:
        assert checks == expected
        invocation = json.loads(record.read_text())
        assert invocation == {
            "argv": [str(apipe), "check", "--base", "origin/release"],
            "cwd": str(worktrees[0]),
        }
