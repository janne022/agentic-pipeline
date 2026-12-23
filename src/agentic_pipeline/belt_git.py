"""What the belt reads from git for its reviewer (#747), through the controller's hardened ``run_git`` (#572)."""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

from ._controller_git import run_git

REVIEW_DIFF_SECONDS = 120  # all git calls that read the reviewer's diff, together


def git_review_diff(worktree: Path, base: str, head: str) -> list[dict] | None:
    """The reviewer's diff (#747): ``{path, diff, binary}`` per file of ``base...head``; None when it cannot be read
    within ``REVIEW_DIFF_SECONDS``."""
    if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head)):
        return None
    diff = ["diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color", "--no-relative",
            "--ignore-submodules=none", "--submodule=short", "--unified=3", "--src-prefix=a/",  # g0:allow:secrets git flags, not a credential
            "--dst-prefix=b/"]  # g0:allow:secrets git flags, not a credential
    deadline = time.monotonic() + REVIEW_DIFF_SECONDS

    def read(*tail: str) -> bytes:
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired("git diff", REVIEW_DIFF_SECONDS)
        return run_git(worktree, [*diff, *tail, f"{base}...{head}", "--"], check=True, timeout=left,
                       config=("-c", "core.quotePath=false", "-c", "core.commitGraph=false")).stdout

    try:
        names = [raw for raw in read("--name-only", "-z").split(b"\0") if raw]
        # One patch for the whole range, cut at its headers: a path given to git would also match what is under
        # it. A type change is two patches with the same header, and one name.
        patches: list[tuple[bytes, bytes]] = []
        for chunk in filter(None, re.split(rb"(?m)^(?=diff --git )", read("--patch"))):
            header = chunk.split(b"\n", 1)[0]
            if patches and patches[-1][0] == header:
                patches[-1] = (header, patches[-1][1] + chunk)
            else:
                patches.append((header, chunk))
    except (OSError, subprocess.SubprocessError):
        return None
    if len(patches) != len(names):
        return None
    return [{"path": name.decode("utf-8", "backslashreplace"), "diff": patch.decode("utf-8", "replace"),
             "binary": b"\nBinary files " in patch} for name, (_, patch) in zip(names, patches, strict=True)]


def git_review_base(worktree: Path, base: str, merged: str | None, head: str) -> str | None:
    """``merged``, the merge base GitHub reports for ``head``, when it lies between the feature's ``base`` and
    ``head`` and is not ``head`` itself (#747); else None, and the diff is from ``base``."""
    if not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, merged, head)):
        return None
    if merged == head:
        return None
    try:
        for older, newer in ((base, merged), (merged, head)):
            if run_git(worktree, ["merge-base", "--is-ancestor", older, newer], timeout=REVIEW_DIFF_SECONDS,
                       config=("-c", "core.commitGraph=false")).returncode != 0:
                return None
    except (OSError, subprocess.SubprocessError):
        return None
    return merged


def git_untracked(worktree: Path) -> list[str] | None:
    """Files of ``worktree`` that git does not track and no ``.gitignore`` covers; None when they cannot be listed.
    The repository's and the user's own exclude files are not applied: nothing reviews them."""
    try:
        out = run_git(worktree, ["ls-files", "--others", "--exclude-per-directory=.gitignore", "-z"], check=True,
                      timeout=REVIEW_DIFF_SECONDS).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return sorted(raw.decode("utf-8", "backslashreplace") for raw in out.split(b"\0") if raw)
