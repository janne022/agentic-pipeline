"""The whole install path on a new repository, as a user types it (#773).

`apipe init`, commit the reviewed manifest, `apipe install claude`, `apipe install
doctor`. Every step is a real CLI process with its home directory redirected, so
nothing is patched and the user's home is not touched. There is no Windows CI
runner yet: on Windows this is run by hand.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import guard_hook

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.mark.skipif(shutil.which("sh") is None,
                    reason="the installed hook command runs under POSIX sh (Git Bash on Windows)")
def test_init_commit_install_doctor_on_a_new_repository(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "target"
    repo.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "PIPELINE_GUARD_DISABLE"}  # g0:allow:secrets #265 env var name, not a credential
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               APIPE_HOME=str(guard_hook.pipeline_root()), PYTHONPATH=str(SRC), PYTHONUTF8="1")

    def run(*argv: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(list(argv), cwd=repo, env=env, input=stdin, text=True,
                              encoding="utf-8", capture_output=True, timeout=600)

    def ok(*argv: str) -> str:
        done = run(*argv)
        assert done.returncode == 0, f"{argv}\n{done.stdout}{done.stderr}"
        return done.stdout

    def apipe(*args: str) -> str:
        # What the `apipe` console script runs, from this source tree.
        return ok(sys.executable, "-c",
                  "import sys; from agentic_pipeline.cli import main; sys.exit(main())", *args)

    ok("git", "init", "-q")
    apipe("init", "--repo", ".")
    proposed = repo / ".apipe" / "pipeline.yaml.proposed"
    (repo / ".apipe" / "pipeline.yaml").write_bytes(proposed.read_bytes())
    ok("git", "add", ".apipe/pipeline.yaml")
    ok("git", "-c", "user.name=t", "-c", "user.email=t@example.com",
       "commit", "-q", "-m", "manifest")
    apipe("install", "claude", "--no-graph", "--repo", ".")
    assert (repo / ".github" / "workflows" / "pipeline.yml").is_file()
    apipe("install", "doctor", "--harness", "claude", "--repo", ".")

    # The command the doctor accepted also has to run: it blocks and it allows.
    settings = json.loads((repo / ".claude" / "settings.json").read_text(encoding="utf-8"))
    command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]

    def hook(shell_command: str) -> subprocess.CompletedProcess[str]:
        payload = {"tool_name": "Bash", "tool_input": {"command": shell_command},
                   "cwd": str(repo)}
        return run(str(shutil.which("sh")), "-c", command, stdin=json.dumps(payload))

    blocked = hook("git push origin main")
    assert blocked.returncode == 2, blocked.stderr
    allowed = hook("ls")
    assert allowed.returncode == 0, allowed.stderr
    assert list(home.iterdir()) == []
