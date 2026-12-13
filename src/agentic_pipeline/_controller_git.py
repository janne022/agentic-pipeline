"""One hardened way for the controller's checks to run git (#572).

A check that reads git (is the source current, did a protected test weaken, what did a repair change) must see the
real commits. The caller's environment and the repository can show other content: ``refs/replace`` and grafts
substitute objects, and ``GIT_DIR``, ``GIT_INDEX_FILE``, ``GIT_OBJECT_DIRECTORY`` and the like point git at another
repository, index or object store. So every such call here:

* runs without a shell, on bytes unless ``text`` is asked for;
* passes ``--no-replace-objects`` and turns grafts off (``GIT_GRAFT_FILE`` is the null device);
* gets an environment without any ``GIT_*`` variable except ``GIT_ENV_ALLOWED`` (the configuration variables, so a
  ``safe.directory`` from ``GIT_CONFIG_COUNT``/``GIT_CONFIG_GLOBAL``/``GIT_CONFIG_SYSTEM`` keeps working, and
  ``GIT_TEST_ASSUME_DIFFERENT_OWNER``, which only changes who owns the repository in tests). In particular
  ``GIT_CEILING_DIRECTORIES`` is dropped, so a worktree in a sub-directory of a repository is found as before.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Mapping

GIT_PREFIX = ("--no-replace-objects",)
GIT_ENV_ALLOWED = ("GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM",
                   "GIT_TEST_ASSUME_DIFFERENT_OWNER")  # g0:allow:secrets git variable name, not a credential
_CONFIG_PAIR = re.compile(r"GIT_CONFIG_(KEY|VALUE)_[0-9]+")


def git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """``base`` (default ``os.environ``) without every ``GIT_*`` variable not allowed, and with grafts off."""
    env: dict[str, str] = {}
    for key, value in (os.environ if base is None else base).items():
        upper = key.upper()
        if not upper.startswith("GIT_") or upper in GIT_ENV_ALLOWED or _CONFIG_PAIR.fullmatch(upper):
            env[key] = value
    env["GIT_GRAFT_FILE"] = os.devnull
    return env


def run_git(cwd: str | os.PathLike[str], args: list[str], *, config: tuple[str, ...] = (), check: bool = False,
            timeout: float | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run ``git`` in ``cwd`` as described above. ``config`` is a flat tuple of ``-c``/``key=value`` words.

    ``check=True`` raises ``subprocess.CalledProcessError``; an OSError or timeout propagates, so callers fail closed."""
    return subprocess.run(["git", *GIT_PREFIX, *config, *args], cwd=Path(cwd), capture_output=True, check=check,
                          timeout=timeout, env=git_env())


def git_text(cwd: str | os.PathLike[str], args: list[str]) -> str:
    """Stdout of a successful git call decoded as UTF-8 (strict); a failing call raises ``CalledProcessError``."""
    return run_git(cwd, args, check=True).stdout.decode("utf-8")
