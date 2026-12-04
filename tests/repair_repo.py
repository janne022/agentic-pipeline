"""Real commits for the tests of ``record_repair`` (#384).

``record_repair`` reads the change between two commits of the feature's worktree, so a test
that records a repair needs a repository with real commits. Use ``init_repo`` for the old head
and ``commit_change`` for the new one; do not invent SHAs.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

_IDENT = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *_IDENT, *args], cwd=repo, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


def init_repo(repo: Path, files: dict[str, bytes | str] | None = None) -> str:
    """Create ``repo`` with one commit holding ``files`` (default: ``file``); return its SHA."""
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q")
    for name, content in (files or {"file": "one\n"}).items():
        _write(repo, name, content)
    git(repo, "add", "-A", "--", ".")
    git(repo, "commit", "-q", "-m", "base")
    return head(repo)


def _write(repo: Path, name: str, content: bytes | str) -> None:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        target.write_text(content, encoding="utf-8", newline="\n")
    else:
        target.write_bytes(content)


def commit_change(repo: Path, changes: dict[str, bytes | str | None]) -> str:
    """Write (or, for ``None``, delete) the files, commit them and return the new SHA."""
    for name, content in changes.items():
        if content is None:
            (repo / name).unlink()
        else:
            _write(repo, name, content)
    git(repo, "add", "-A", "--", ".")
    git(repo, "commit", "-q", "--allow-empty", "-m", "change")
    return head(repo)
