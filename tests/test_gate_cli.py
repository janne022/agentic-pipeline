"""`hpipe gate <name> ...` runs the generic gates exactly as the vendored runner does.

R2 of the pinned-gates change: a target that pins a released wheel runs
`hpipe gate <name>` where a vendored target runs `run_gate.py <name>`. The two
must give the same exit code and the same report. They share one code path
(`hermes_pipeline.gate_entry`), so these tests also pin that the runner is a thin
shim over it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_pipeline.init import RUN_GATE_TEMPLATE, vendor_pipeline

GENERIC_GATES = (
    "g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain",
    "decision-citation",
)
_IDENT = ["-c", "user.email=t@t", "-c", "user.name=t"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *_IDENT, *args], cwd=repo, check=True, capture_output=True)


def _scratch(tmp_path: Path, name: str, *, finding: bool) -> Path:
    repo = tmp_path / name
    (repo / ".hermes").mkdir(parents=True)
    vendor_pipeline(repo)
    (repo / ".hermes" / "pipeline.yaml").write_text("version: 1\nstacks: [python]\n")
    (repo / ".gitignore").write_text(".hermes/artifacts/\n.hermes/pipeline/__pycache__/\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "a.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    # Built at run time so this test file is not itself a finding for the gates.
    marker = "raise Not" + "ImplementedError" if finding else "y = 2"
    (repo / "b.py").write_text(f"def f():\n    {marker}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "work")
    return repo


def _env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GITHUB_", "HPIPE_"))}
    env.update(HOME=str(tmp_path), PYTHONUTF8="1", HPIPE_DIFF_SOURCE="HEAD~1...HEAD")
    return env


def _vendored(repo: Path, env: dict[str, str], *gates: str):
    return subprocess.run(
        [sys.executable, str(repo / ".hermes" / "pipeline" / "run_gate.py"), *gates],
        cwd=repo, env=env, capture_output=True, text=True, timeout=120)


def _hpipe_gate(repo: Path, env: dict[str, str], *gates: str):
    return subprocess.run(
        [sys.executable, "-c",
         "import sys; from hermes_pipeline.cli import main; sys.exit(main())",
         "gate", *gates],
        cwd=repo, env=env, capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("finding", [True, False], ids=["finding", "clean"])
@pytest.mark.parametrize("gate", GENERIC_GATES)
def test_hpipe_gate_matches_the_vendored_runner(tmp_path, gate, finding):
    repo = _scratch(tmp_path, "scratch", finding=finding)
    env = _env(tmp_path)
    vendored = _vendored(repo, env, gate)
    shared = _hpipe_gate(repo, env, gate)
    assert shared.returncode == vendored.returncode, (
        vendored.stdout + vendored.stderr + "\n---\n" + shared.stdout + shared.stderr)
    assert shared.stdout == vendored.stdout
    assert shared.stderr.replace("hpipe gate:", "vendored runner:") == vendored.stderr


def test_the_finding_case_actually_finds_something(tmp_path):
    """Guards the parity test against comparing two passes."""
    repo = _scratch(tmp_path, "scratch", finding=True)
    assert _hpipe_gate(repo, _env(tmp_path), "g0-laziness").returncode == 1


def test_hpipe_gate_takes_several_names_and_records_each(tmp_path):
    repo = _scratch(tmp_path, "scratch", finding=False)
    proc = _hpipe_gate(repo, _env(tmp_path), "g0-laziness", "secrets")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    artifact = json.loads(
        (repo / ".hermes" / "artifacts" / "last-check.json").read_text(encoding="utf-8"))
    assert [g["name"] for g in artifact["gates"]] == ["g0-laziness", "secrets"]


def test_hpipe_gate_without_a_name_is_a_usage_error(tmp_path):
    repo = _scratch(tmp_path, "scratch", finding=False)
    proc = _hpipe_gate(repo, _env(tmp_path))
    assert proc.returncode == 2
    assert "gate" in proc.stderr


def test_hpipe_gate_unknown_name_exits_2_like_the_runner(tmp_path):
    repo = _scratch(tmp_path, "scratch", finding=False)
    env = _env(tmp_path)
    assert _hpipe_gate(repo, env, "no-such-gate").returncode == \
        _vendored(repo, env, "no-such-gate").returncode == 2


def test_hpipe_gate_honours_github_base_ref(tmp_path):
    """GITHUB_BASE_REF names `refs/remotes/origin/<base>...HEAD`, as in the runner."""
    repo = _scratch(tmp_path, "scratch", finding=True)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD~1")
    env = _env(tmp_path)
    del env["HPIPE_DIFF_SOURCE"]
    env["GITHUB_BASE_REF"] = "main"
    vendored = _vendored(repo, env, "g0-laziness")
    shared = _hpipe_gate(repo, env, "g0-laziness")
    assert vendored.returncode == shared.returncode == 1
    assert shared.stdout == vendored.stdout


def test_hpipe_gate_runs_in_the_repo_given_by_cwd_subdirectory(tmp_path):
    repo = _scratch(tmp_path, "scratch", finding=True)
    sub = repo / "pkg"
    sub.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c",
         "import sys; from hermes_pipeline.cli import main; sys.exit(main())",
         "gate", "g0-laziness"],
        cwd=sub, env=_env(tmp_path), capture_output=True, text=True, timeout=120)
    assert proc.returncode == 1, proc.stdout + proc.stderr


def test_runner_template_is_a_shim_over_the_shared_entry():
    """One code path: the template must not carry its own copy of the logic."""
    assert "gate_entry" in RUN_GATE_TEMPLATE
    assert "_read_diff" not in RUN_GATE_TEMPLATE
    assert "def " not in RUN_GATE_TEMPLATE
