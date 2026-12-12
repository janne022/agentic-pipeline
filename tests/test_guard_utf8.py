"""The guard decodes git output as UTF-8 on every system (#613).

Threat model: the guard is a security boundary. Locale decoding (cp1252 on Windows)
of a non-ASCII ref or path could garble or raise; the guard now decides on the same
bytes everywhere, and a name that cannot be handled never turns into an allow.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import guard_adapter as ga

I_ACUTE = chr(0xCD)  # Í = C3 8D in UTF-8; 0x8D is undefined in cp1252
BAD_BYTE = chr(0xDCFF)  # a lone surrogate: what an invalid UTF-8 byte becomes


class _Stop(Exception):
    pass


def _git(cwd: Path, *args: str) -> None:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


def _repo(base: Path) -> Path:
    repo = base / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "f").write_text("x", encoding="utf-8")
    _git(repo, "add", "f")
    _git(repo, "commit", "-q", "-m", "c")
    _git(repo, "branch", I_ACUTE)
    return repo


def _with_runner(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = repo / ga.RUN_GATE
    runner.parent.mkdir(parents=True, exist_ok=True)
    runner.write_text("", encoding="utf-8")

    def stop(cwd: str) -> str:
        raise _Stop

    monkeypatch.setattr(ga, "_push_base", stop)


def test_resolver_sees_a_ref_with_non_ascii_name(tmp_path: Path) -> None:
    resolves = ga._local_resolver(str(_repo(tmp_path)))
    assert resolves(I_ACUTE) is True
    assert resolves(I_ACUTE + "-missing") is False


def test_resolver_does_not_crash_on_an_unencodable_name(tmp_path: Path) -> None:
    """A name with an invalid byte never raises into the caller; it answers a bool
    (an unencodable name counts as 'cannot tell': kept as a ref, as for OSError)."""
    resolves = ga._local_resolver(str(_repo(tmp_path)))
    assert isinstance(resolves(BAD_BYTE), bool)


def test_push_gate_refuses_a_ref_with_an_invalid_byte(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pushed ref cannot be resolved: the push is refused, not allowed."""
    repo = _repo(tmp_path)
    _with_runner(repo, monkeypatch)
    failures = ga._push_gate_failures(str(repo), BAD_BYTE, [])
    assert failures and "does not exist" in failures[0]


def test_push_gate_resolves_a_non_ascii_ref_like_on_linux(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``Í`` resolves, so the check proceeds past the ref lookup (to _push_base)."""
    repo = _repo(tmp_path)
    _with_runner(repo, monkeypatch)
    with pytest.raises(_Stop):
        ga._push_gate_failures(str(repo), I_ACUTE, [])


def test_git_toplevel_with_non_ascii_path(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = tmp_path / (I_ACUTE + " dir")
    base.mkdir()
    repo = _repo(base)
    _with_runner(repo, monkeypatch)
    with pytest.raises(_Stop):
        ga._push_gate_failures(str(repo), "HEAD", [])
