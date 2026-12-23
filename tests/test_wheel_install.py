"""Smoke test: the built wheel, installed into a clean venv, from a foreign cwd.

Steps broken by a repo-relative path (see ALLOWLIST in
``test_no_repo_relative_paths.py``) are strict xfails; fixing the path makes the
step pass, which fails the xfail and forces its removal. With the assets packaged
(B2) none are left; the release-mode install is exercised end to end below.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from posix_shell import SH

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
    wheels = list(dist.glob("agentic_pipeline-*.whl"))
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
    drop = {"APIPE_HOME", "PYTHONPATH", "VIRTUAL_ENV"}
    drop.add("PIPELINE_" + "GUARD_" + "DISABLE")
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env["PYTHONSAFEPATH"] = "1"
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    return {"py": py, "apipe": bindir / f"apipe{exe}", "work": work, "env": env,
            "wheel": wheels[0], "bindir": bindir, "exe": exe, "base": base}


def _apipe(w, *args):
    return _run([w["apipe"], *args], cwd=w["work"], env=w["env"])


def test_apipe_help(wheel_env):
    r = _apipe(wheel_env, "--help")
    assert r.returncode == 0, r.stderr
    assert "capabilities" in r.stdout


def test_capabilities_json(wheel_env):
    r = _apipe(wheel_env, "capabilities", "--json")
    assert r.returncode == 0, r.stderr
    # Exits 0 even when the doc is missing; the data then reads all "unverified".
    assert json.loads(r.stdout)["source_readable"] is True


def test_asvs_load(wheel_env):
    w = wheel_env
    r = _run([w["py"], "-c", "from agentic_pipeline import asvs; d = asvs.load(); "
              "assert d['requirements'], d"], cwd=w["work"], env=w["env"])
    assert r.returncode == 0, r.stderr


def test_install_claude_dry_run(wheel_env):
    r = _apipe(wheel_env, "install", "claude", "--dry-run", "--repo", wheel_env["work"])
    assert r.returncode == 0, r.stderr


def test_install_claude_design_dry_run(wheel_env):
    r = _apipe(wheel_env, "install", "claude", "--design", "--dry-run", "--repo", wheel_env["work"])
    assert r.returncode == 0, r.stderr


def test_wheel_carries_every_first_party_skill(wheel_env):
    from agentic_pipeline.install_claude import FIRST_PARTY_SKILLS

    with zipfile.ZipFile(wheel_env["wheel"]) as z:
        names = set(z.namelist())
    for skill in FIRST_PARTY_SKILLS:
        assert f"agentic_pipeline/assets/.claude/skills/{skill}/SKILL.md" in names, skill


def test_installed_wheel_reads_every_skill_it_installs(wheel_env):
    w = wheel_env
    r = _run([w["py"], "-c", "from agentic_pipeline import install_claude as i; "
              "f = i.skill_files(); assert len({p.split('/')[2] for p in f}) == "
              "len(i.FIRST_PARTY_SKILLS), f"], cwd=w["work"], env=w["env"])
    assert r.returncode == 0, r.stderr


def _hook(w, command):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": command}, "cwd": str(w["work"])}
    return _run([w["py"], "-m", "agentic_pipeline.guard_hook"], cwd=w["work"], env=w["env"],
                stdin=json.dumps(payload))


def test_guard_blocks_push_to_main(wheel_env):
    # Exit 2 here is also the fail-closed result when the guard sources are
    # missing; the allow case below is what distinguishes a working guard.
    assert _hook(wheel_env, "git push origin main").returncode == 2


def test_guard_allows_feature_push(wheel_env):
    r = _hook(wheel_env, "git push origin HEAD:refs/heads/x")
    assert r.returncode == 0, r.stderr


def test_wheel_lists_the_design_assets_asvs_and_contract_table(wheel_env):
    with zipfile.ZipFile(wheel_env["wheel"]) as z:
        names = set(z.namelist())
    pre = "agentic_pipeline/assets/"
    for need in (".claude/skills/impeccable/VENDORED.md",
                 ".claude/skills/impeccable/SKILL.md",
                 ".claude/agents/impeccable-documenter.md",
                 "third_party/owasp-asvs-5.0/VENDORED.md",
                 "third_party/owasp-asvs-5.0/OWASP_Application_Security_Verification_"
                 "Standard_5.0.0_en.json",
                 "docs/portable-lifecycle-contract.md"):
        assert pre + need in names, need
    assert not any("__pycache__" in n for n in names if n.startswith(pre))


@pytest.mark.skipif(SH is None,
                    reason="the hook command runs under POSIX sh (Git Bash on Windows)")
def test_release_install_writes_a_hook_that_guards_and_doctor_is_clean(wheel_env):
    w = wheel_env
    scratch = w["base"] / "scratch"
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", str(scratch)], check=True)
    r = _run([w["apipe"], "install", "claude", "--no-graph", "--repo", scratch],
             cwd=w["work"], env=w["env"])
    assert r.returncode == 0, r.stderr
    settings = json.loads((scratch / ".claude" / "settings.json").read_text(encoding="utf-8"))
    command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    guard = w["bindir"] / f"apipe-guard{w['exe']}"
    assert guard.is_file()
    assert (scratch / ".claude" / "skills" / "testing-unit" / "SKILL.md").is_file()
    assert guard.as_posix() in command and "APIPE_HOME" not in command

    def hook(cmd):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": cmd}, "cwd": str(scratch)}
        return _run([SH, "-c", command], cwd=scratch, env=w["env"], stdin=json.dumps(payload))

    assert hook("git push origin main").returncode == 2
    ok = hook("ls")
    assert ok.returncode == 0, ok.stderr
    record = json.loads((scratch / ".apipe" / "station.json").read_text(encoding="utf-8"))
    assert record["source"] == "release" and record["commit"] is None
    (scratch / ".apipe" / "pipeline.yaml").write_text(
        (scratch / ".apipe" / "pipeline.yaml.proposed").read_text(encoding="utf-8"),
        encoding="utf-8")
    d = _run([w["apipe"], "install", "doctor", "--harness", "claude", "--repo", scratch],
             cwd=w["work"], env=w["env"])
    assert d.returncode == 0, d.stdout + d.stderr
    # a missing executable blocks (exit 2) instead of failing open
    guard.rename(guard.with_name("moved"))
    try:
        assert hook("ls").returncode == 2
    finally:
        guard.with_name("moved").rename(guard)
