"""The net below the tests (#829): ``merge_guard`` refuses a real merge. Nothing real is started here:
``PATH`` holds no ``gh`` of this machine, and the repository and number named do not exist."""
from __future__ import annotations

import contextlib
import os
import subprocess
import threading

import pytest

import merge_guard
from agentic_pipeline import gh_run, mergedecide

MERGE = ["gh", "pr", "merge", "0", "--repo", "invalid/invalid", "--rebase"]


@pytest.fixture(autouse=True)
def bin_dir(tmp_path, monkeypatch):
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    return folder


def _merge_command():
    subprocess.run(MERGE, check=False)


def _merge_exec():
    mergedecide.merge_exec("invalid/invalid", 0, confirm=True)


@pytest.mark.parametrize("reach", [_merge_command, lambda: gh_run.run(MERGE), _merge_exec],
                         ids=["popen", "gh_run", "merge_exec"])
def test_a_real_merge_is_refused_with_a_clear_message(reach):
    with pytest.raises(RuntimeError, match="a test reached a real merge"):
        reach()
    assert len(merge_guard.drain()) == 1


@pytest.mark.parametrize("reach", [_merge_command, _merge_exec], ids=["popen", "merge_exec"])
def test_a_refusal_that_a_thread_swallows_is_still_remembered(reach):
    def swallow():
        with contextlib.suppress(Exception):
            reach()

    thread = threading.Thread(target=swallow)
    thread.start()
    thread.join()
    (found,) = merge_guard.drain()  # the autouse fixture fails a test that leaves this
    assert "merge" in found and "invalid/invalid" in found


@pytest.mark.parametrize("argv", [
    ["/usr/bin/gh", "pr", "merge", "1"],
    ["gh", "-R", "o/r", "pr", "merge", "1"],
    "gh pr merge 1 --rebase",
    '"C:\\Program Files\\GitHub CLI\\gh.exe" pr merge 1',
], ids=["full-path", "flag-first", "command-line", "windows"])
def test_the_spellings_of_a_merge_command(argv):
    if isinstance(argv, str) and "gh.exe" in argv and os.name != "nt":
        pytest.skip("a Windows path has no file name here")
    with pytest.raises(RuntimeError, match="a real merge"):
        merge_guard._hook("subprocess.Popen", (None, argv, None, None))
    assert len(merge_guard.drain()) == 1


@pytest.mark.parametrize("argv", [["gh", "pr", "view", "1"], ["git", "merge", "main"], ["echo", "gh", "pr", "merge"]])
def test_other_commands_pass(argv):
    merge_guard._hook("subprocess.Popen", (None, argv, None, None))
    assert merge_guard.drain() == []


def test_a_fake_gh_in_the_temporary_directory_passes(bin_dir):
    fake = bin_dir / ("gh.cmd" if os.name == "nt" else "gh")
    fake.write_text("@exit /b 0\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake.chmod(0o755)
    merge_guard._hook("subprocess.Popen", (None, MERGE, None, None))
    merge_guard._hook("subprocess.Popen", (None, MERGE, None, {"PATH": str(bin_dir)}))
    assert merge_guard.drain() == []


def test_an_injected_runner_passes(monkeypatch):
    calls = []
    monkeypatch.setattr(gh_run, "run", lambda argv, **kw: (
        calls.append(argv), subprocess.CompletedProcess(argv, 1, "", "HTTP 404"))[1])
    out = mergedecide.merge_exec("invalid/invalid", 0, confirm=True)
    assert out["ok"] is False and calls and merge_guard.drain() == []
