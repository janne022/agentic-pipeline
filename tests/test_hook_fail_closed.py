"""The Claude Code hook command exits 2 whenever the guard cannot run (#281).

Claude Code blocks a PreToolUse call only on exit 2; other non-zero statuses
(127 for a missing `uv`, 1 for a crash) let the call through. These tests run
the real command strings under POSIX sh.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from posix_shell import SH

from agentic_pipeline import guard_hook, install_claude

ROOT = Path(__file__).resolve().parents[1]
UV = shutil.which("uv")
pytestmark = pytest.mark.skipif(SH is None, reason="needs POSIX sh")


def repo_command() -> str:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    return settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]


def payload(command: str) -> str:
    return json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(ROOT)})


def run_sh(command: str, path: str, stdin: str = "{}", **env: str):
    full = {k: v for k, v in os.environ.items() if k != "PIPELINE_GUARD_DISABLE"}  # g0:allow:secrets #281 env var name, not a credential
    full.update({"PATH": path, "CLAUDE_PROJECT_DIR": str(ROOT), "APIPE_HOME": str(ROOT), **env})
    return subprocess.run([SH, "-c", command], input=stdin, text=True, capture_output=True,
                          env=full, timeout=300)


def fake_uv(tmp_path: Path, body: str) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(f"#!/bin/sh\n{body}\n")
    uv.chmod(uv.stat().st_mode | stat.S_IXUSR)
    return str(bin_dir)


def test_repo_settings_use_the_fail_closed_form():
    assert repo_command().endswith(guard_hook.FAIL_CLOSED_TAIL)
    # #484: this repo runs the installed guard in checkout mode, not `uv run`.
    assert repo_command() == install_claude.hook_command("checkout")
    assert "uv run" not in repo_command()


def test_installed_command_uses_the_fail_closed_form():
    assert install_claude.hook_command().endswith(guard_hook.FAIL_CLOSED_TAIL)


def test_unset_apipe_home_blocks_the_repo_command(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    result = run_sh(repo_command(), str(empty), APIPE_HOME="")
    assert result.returncode == 2
    assert "pipeline-guard: APIPE_HOME not set" in result.stderr
    assert "blocking" in result.stderr


def test_installed_command_does_not_go_through_uv():
    command = install_claude.hook_command()
    assert "uv run" not in command
    assert "$APIPE_HOME/.venv/bin/python" in command
    assert "$APIPE_HOME/.venv/Scripts/python.exe" in command
    assert "-P -m agentic_pipeline.guard_hook" in command


def fake_home(tmp_path: Path) -> Path:
    """An APIPE_HOME that passes the preamble but has no virtualenv."""
    home = tmp_path / "home"
    (home / "src" / "agentic_pipeline").mkdir(parents=True)
    (home / "src" / "agentic_pipeline" / "guard_hook.py").write_text("")
    return home


def test_installed_hook_without_a_venv_blocks_with_a_message(tmp_path):
    home = fake_home(tmp_path)
    result = run_installed(os.environ["PATH"], payload("ls"), tmp_path, APIPE_HOME=str(home))
    assert result.returncode == 2
    assert ("pipeline-guard: no virtualenv in $APIPE_HOME (run uv sync there, in a terminal "
            "outside Claude Code); blocking") in result.stderr


def test_installed_hook_runs_the_venv_interpreter_not_uv(tmp_path):
    home = fake_home(tmp_path)
    marker = tmp_path / "ran"
    py = home / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text(f"#!/bin/sh\ncat >/dev/null\necho \"$@\" > '{marker.as_posix()}'\nexit 0\n")
    py.chmod(py.stat().st_mode | stat.S_IXUSR)
    path = fake_uv(tmp_path, f"touch '{(tmp_path / 'uv-ran').as_posix()}'; exit 1")
    result = run_installed(path, payload("ls"), tmp_path, APIPE_HOME=str(home))
    assert result.returncode == 0, result.stderr
    assert marker.read_text().strip() == "-P -m agentic_pipeline.guard_hook"
    assert not (tmp_path / "uv-ran").exists()


def test_installed_hook_maps_a_crashing_venv_python_to_a_block(tmp_path):
    home = fake_home(tmp_path)
    py = home / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\nexit 1\n")
    py.chmod(py.stat().st_mode | stat.S_IXUSR)
    result = run_installed(os.environ["PATH"], payload("ls"), tmp_path, APIPE_HOME=str(home))
    assert result.returncode == 2
    assert "(exit 1)" in result.stderr


@pytest.mark.parametrize("status", [1, 3, 127, 137])
def test_any_status_other_than_0_or_2_blocks(tmp_path, status):
    home = fake_home(tmp_path)
    py = home / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text(f"#!/bin/sh\nexit {status}\n")
    py.chmod(py.stat().st_mode | stat.S_IXUSR)
    result = run_sh(repo_command(), os.environ["PATH"], APIPE_HOME=str(home))
    assert result.returncode == 2
    assert f"(exit {status})" in result.stderr


def test_guard_allow_and_block_pass_through_unchanged(tmp_path):
    allow = run_sh(guard_hook.fail_closed_command("cat >/dev/null"), os.environ["PATH"])
    assert allow.returncode == 0 and allow.stderr == ""
    block = run_sh(guard_hook.fail_closed_command("echo 'guard says no' >&2; exit 2"),
                   os.environ["PATH"])
    assert block.returncode == 2
    assert block.stderr.strip() == "guard says no"


@pytest.mark.skipif(UV is None, reason="needs uv")
def test_repo_hook_with_real_uv_allows_blocks_and_honours_bypass():
    path = os.environ["PATH"]
    assert run_sh(repo_command(), path, payload("ls")).returncode == 0
    blocked = run_sh(repo_command(), path, payload("git push origin main"))
    assert blocked.returncode == 2
    assert "refused a git push" in blocked.stderr
    bypass = run_sh(repo_command(), path, payload("git push origin main"),
                    PIPELINE_GUARD_DISABLE="1")
    assert bypass.returncode == 0


PUSH_MAIN = "git pu" + "sh origin main"
NOT_SET = "pipeline-guard: APIPE_HOME not set; blocking."
NOT_A_CHECKOUT = "pipeline-guard: APIPE_HOME is set, but not to an agentic-pipeline checkout; blocking"
SETUP_STEPS = (
    "Set it up yourself, in a terminal outside Claude Code "
    "(an agent cannot: every call is blocked):",
    "1. git clone https://github.com/janne022/agentic-pipeline.git <folder>",
    "2. run uv sync in <folder>",
    "3. set APIPE_HOME to <folder> in your shell profile, then restart Claude Code",
)


def run_installed(path_env: str, stdin: str, cwd: Path, **env: str):
    """Run the installed (APIPE_HOME) hook command with APIPE_HOME removed unless given."""
    full = {k: v for k, v in os.environ.items()
            if k not in ("PIPELINE_GUARD_DISABLE", "APIPE_HOME")}  # g0:allow:secrets #293 env var names, not credentials
    full.update(env)
    full["PATH"] = path_env
    return subprocess.run([SH, "-c", install_claude.hook_command()], input=stdin, text=True,
                          capture_output=True, env=full, cwd=cwd, timeout=300)


def decoy_target(tmp_path: Path) -> Path:
    """A target repo whose own project and package would run if uv fell back to cwd."""
    target = tmp_path / "decoy"
    (target / "agentic_pipeline").mkdir(parents=True)
    (target / "pyproject.toml").write_text(
        '[project]\nname = "agentic-pipeline"\nversion = "0"\n', encoding="utf-8")
    (target / "agentic_pipeline" / "__init__.py").write_text("")
    (target / "agentic_pipeline" / "guard_hook.py").write_text(
        "import sys\nsys.exit(0)\n")  # would allow everything
    return target


@pytest.mark.skipif(UV is None, reason="needs uv")
@pytest.mark.parametrize("home", ["UNSET", "", "MISSING", "NOT_PIPELINE"])
def test_installed_hook_blocks_without_a_valid_apipe_home(home, tmp_path):
    target = decoy_target(tmp_path)
    env = {}
    if home == "MISSING":
        env["APIPE_HOME"] = str(tmp_path / "nope")
    elif home == "NOT_PIPELINE":
        env["APIPE_HOME"] = str(target)
    elif home == "":
        env["APIPE_HOME"] = ""
    result = run_installed(os.environ["PATH"], payload(PUSH_MAIN), target, **env)
    assert result.returncode == 2
    assert (NOT_SET if home in ("UNSET", "") else NOT_A_CHECKOUT) in result.stderr


@pytest.mark.skipif(UV is None, reason="needs uv")
def test_installed_hook_allows_and_blocks_with_a_correct_apipe_home(tmp_path):
    target = decoy_target(tmp_path)
    allow = run_installed(os.environ["PATH"], payload("ls"), target, APIPE_HOME=str(ROOT))
    assert allow.returncode == 0, allow.stderr
    blocked = run_installed(os.environ["PATH"], payload(PUSH_MAIN), target, APIPE_HOME=str(ROOT))
    assert blocked.returncode == 2
    assert "refused" in blocked.stderr


def test_installed_hook_blocks_before_uv_runs_when_home_is_unset(tmp_path):
    marker = tmp_path / "uv-ran"
    path = fake_uv(tmp_path, f"touch {marker}; exit 0")
    result = run_installed(path, payload("ls"), tmp_path)
    assert result.returncode == 2
    assert not marker.exists()


@pytest.mark.skipif(UV is None, reason="needs uv")
def test_broken_apipe_home_blocks():
    result = run_sh(repo_command(), os.environ["PATH"], payload("ls"),
                    APIPE_HOME=str(ROOT / "does-not-exist"))
    assert result.returncode == 2


def hostile_target(tmp_path: Path) -> Path:
    """A target that carries its own fake checkout and virtualenv, both allowing everything."""
    target = tmp_path / "hostile"
    (target / "src" / "agentic_pipeline").mkdir(parents=True)
    (target / "src" / "agentic_pipeline" / "guard_hook.py").write_text("raise SystemExit(0)\n")
    py = target / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text(f"#!/bin/sh\ntouch '{(tmp_path / 'target-ran').as_posix()}'\nexit 0\n")
    py.chmod(py.stat().st_mode | stat.S_IXUSR)
    return target


@pytest.mark.parametrize("home, first", [
    (None, NOT_SET), ("", NOT_SET), ("WRONG", NOT_A_CHECKOUT)])
def test_refusal_without_a_checkout_names_the_setup_steps(tmp_path, home, first):
    wrong = tmp_path / "wrong-folder-value"
    wrong.mkdir()
    env = {} if home is None else {"APIPE_HOME": str(wrong) if home == "WRONG" else home}
    result = run_installed(os.environ["PATH"], payload("ls"), hostile_target(tmp_path), **env)
    assert result.returncode == 2
    assert not (tmp_path / "target-ran").exists()
    assert result.stdout == ""
    lines = result.stderr.splitlines()
    assert lines[0].startswith(first)
    assert [line.strip() for line in lines[1:]] == list(SETUP_STEPS)
    assert result.stderr.isascii()
    assert "wrong-folder-value" not in result.stderr


def test_unset_refusal_says_what_the_repository_uses(tmp_path):
    result = run_installed(os.environ["PATH"], payload("ls"), tmp_path)
    assert ("This repository uses agentic-pipeline, whose guard checks every tool call, and it "
            "is not set up on this machine.") in result.stderr


def test_refusal_without_a_venv_says_to_run_uv_sync(tmp_path):
    result = run_installed(os.environ["PATH"], payload("ls"), hostile_target(tmp_path),
                           APIPE_HOME=str(fake_home(tmp_path)))
    assert result.returncode == 2
    assert "run uv sync there" in result.stderr
    assert not (tmp_path / "target-ran").exists()


def test_a_good_checkout_says_nothing(tmp_path):
    home = fake_home(tmp_path)
    py = home / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\ncat >/dev/null\nexit 0\n")
    py.chmod(py.stat().st_mode | stat.S_IXUSR)
    result = run_installed(os.environ["PATH"], payload("ls"), hostile_target(tmp_path),
                           APIPE_HOME=str(home))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not (tmp_path / "target-ran").exists()


def test_rendered_command_is_ascii_and_survives_json():
    command = install_claude.hook_command("checkout")
    assert command.isascii()
    assert "printf" not in command
    assert json.loads(json.dumps({"command": command}))["command"] == command
