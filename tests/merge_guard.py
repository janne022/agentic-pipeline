"""No test performs a REAL merge (#829): it would merge a pull request with this machine's token.

Two refusals, both remembered, so that code which swallows the exception (or a thread) still fails the test:

- an audit hook refuses a ``gh ... pr merge`` when the process is created;
- ``merge_exec(confirm=True)`` is refused before its first read when nothing replaces ``gh_run.run`` or
  ``subprocess.Popen``.

A fake ``gh`` passes: one that ``PATH`` (or the command) resolves to inside the temporary directory, and any
command a test redirects before it is started. It sees this process only, and not a merge inside a shell
command line: a test that runs the belt in a child process installs it there (``belt_supervised_driver``).
"""
from __future__ import annotations

import functools
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from agentic_pipeline import mergedecide

seen: list[str] = []

_TEMP = Path(tempfile.gettempdir()).resolve()
_installed = False


def _fake_gh(program: str, path: str | None) -> bool:
    found = shutil.which(program, path=path)
    return found is not None and Path(found).resolve().is_relative_to(_TEMP)


def _refuse(what: str) -> None:
    seen.append(what)
    raise RuntimeError(f"a test reached a real merge: {what}. Give it a fake gh on PATH or replace gh_run.run")


def _hook(event: str, args: tuple) -> None:
    if event != "subprocess.Popen":
        return
    argv, env = args[1], args[3]  # argv: a command line string on Windows, the list elsewhere
    if isinstance(argv, str):
        if "merge" not in argv:
            return
        words = [word.strip('"') for word in shlex.split(argv, posix=False)]
    else:
        words = [os.fsdecode(word) for word in argv]
    if not words or Path(words[0]).name.lower() not in ("gh", "gh.exe", "gh.cmd", "gh.bat"):
        return
    if ("pr", "merge") in zip(words, words[1:], strict=False) and not _fake_gh(words[0], None if env is None else env.get("PATH")):
        _refuse(" ".join(words))


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    sys.addaudithook(_hook)
    real_exec, real_run, real_popen = mergedecide.merge_exec, mergedecide.gh_run.run, subprocess.Popen

    @functools.wraps(real_exec)
    def merge_exec(repo, number, *args, **kwargs):
        if (kwargs.get("confirm") and mergedecide.gh_run.run is real_run and subprocess.Popen is real_popen
                and not _fake_gh("gh", None)):
            _refuse(f"merge_exec({repo!r}, {number}, confirm=True) with no injected runner")
        return real_exec(repo, number, *args, **kwargs)

    mergedecide.merge_exec = merge_exec


def drain() -> list[str]:
    found = list(seen)
    seen.clear()
    return found
