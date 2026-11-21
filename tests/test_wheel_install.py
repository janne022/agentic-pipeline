"""Smoke test: the built wheel, installed into a clean venv, from a foreign cwd.

Steps broken by a repo-relative path (see ALLOWLIST in
``test_no_repo_relative_paths.py``) are strict xfails; fixing the path makes the
step pass, which fails the xfail and forces its removal.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TIMEOUT = 900

pytestmark = pytest.mark.skipif(shutil.which("uv") is None,
                                reason="uv is required to build and install the wheel")


def _run(cmd, *, cwd, env, stdin=None, timeout=TIMEOUT):
    return subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, input=stdin,
                          capture_output=True, text=True, timeout=timeout, check=False)


@pytest.fixture(scope="module")
def wheel_env(tmp_path_factory):
    base = tmp_path_factory.mktemp("wheel")
    dist = base / "dist"
    build = _run(["uv", "build", "--wheel", "--out-dir", dist, REPO], cwd=base, env=os.environ.copy())
    assert build.returncode == 0, build.stderr
    wheels = list(dist.glob("hermes_pipeline-*.whl"))
    assert len(wheels) == 1, wheels
    venv = base / "venv"
    r = _run(["uv", "venv", venv], cwd=base, env=os.environ.copy())
    assert r.returncode == 0, r.stderr
    bindir = venv / ("Scripts" if sys.platform == "win32" else "bin")
    exe = ".exe" if sys.platform == "win32" else ""
    py = bindir / f"python{exe}"
    r = _run(["uv", "pip", "install", "--python", py, wheels[0]], cwd=base, env=os.environ.copy())
    assert r.returncode == 0, r.stderr
    work = base / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    drop = {"HPIPE_HOME", "PYTHONPATH", "VIRTUAL_ENV"}
    drop.add("PIPELINE_" + "GUARD_" + "DISABLE")
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env["PYTHONSAFEPATH"] = "1"
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    return {"py": py, "hpipe": bindir / f"hpipe{exe}", "work": work, "env": env}


def _hpipe(w, *args):
    return _run([w["hpipe"], *args], cwd=w["work"], env=w["env"])


def test_hpipe_help(wheel_env):
    r = _hpipe(wheel_env, "--help")
    assert r.returncode == 0, r.stderr
    assert "capabilities" in r.stdout


@pytest.mark.xfail(strict=True, reason="allowlist capabilities.py:DOC (contract doc not packaged)")
def test_capabilities_json(wheel_env):
    r = _hpipe(wheel_env, "capabilities", "--json")
    assert r.returncode == 0, r.stderr
    # Exits 0 even when the doc is missing; the data then reads all "unverified".
    assert json.loads(r.stdout)["source_readable"] is True


@pytest.mark.xfail(strict=True, reason="allowlist asvs.py:ASVS_DIR (third_party data not packaged)")
def test_asvs_load(wheel_env):
    w = wheel_env
    r = _run([w["py"], "-c", "from hermes_pipeline import asvs; d = asvs.load(); "
              "assert d['requirements'], d"], cwd=w["work"], env=w["env"])
    assert r.returncode == 0, r.stderr


@pytest.mark.xfail(strict=True, reason="allowlist guard_hook.py:pipeline_root (guard not packaged)")
def test_install_claude_dry_run(wheel_env):
    r = _hpipe(wheel_env, "install", "claude", "--dry-run", "--repo", wheel_env["work"])
    assert r.returncode == 0, r.stderr


@pytest.mark.xfail(strict=True, reason="allowlist guard_hook.py:pipeline_root (guard and design "
                   "files not packaged; install_claude.design_files(root))")
def test_install_claude_design_dry_run(wheel_env):
    r = _hpipe(wheel_env, "install", "claude", "--design", "--dry-run", "--repo", wheel_env["work"])
    assert r.returncode == 0, r.stderr


def _hook(w, command):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": command}, "cwd": str(w["work"])}
    return _run([w["py"], "-m", "hermes_pipeline.guard_hook"], cwd=w["work"], env=w["env"],
                stdin=json.dumps(payload))


def test_guard_blocks_push_to_main(wheel_env):
    # Exit 2 here is also the fail-closed result when the guard sources are
    # missing; the allow case below is what distinguishes a working guard.
    assert _hook(wheel_env, "git push origin main").returncode == 2


@pytest.mark.xfail(strict=True, reason="allowlist guard_hook.py:pipeline_root (guard not "
                   "packaged, hook fails closed on every command)")
def test_guard_allows_feature_push(wheel_env):
    r = _hook(wheel_env, "git push origin HEAD:refs/heads/x")
    assert r.returncode == 0, r.stderr
