"""Shared fixtures for hermes-pipeline tests."""
import subprocess
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def make_git_repo(tmp_path):
    """Create a small git repo with a remote and one commit; return its path."""

    def _make(remote_url="https://github.com/acme/widgets.git", branch="main"):
        repo = tmp_path / "repo"
        repo.mkdir()
        run = lambda *args: subprocess.run(
            args, cwd=repo, check=True, capture_output=True, text=True
        )
        run("git", "init", "-b", branch)
        run("git", "config", "user.name", "test")
        run("git", "config", "user.email", "test@example.com")
        run("git", "remote", "add", "origin", remote_url)
        run("git", "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/heads/{branch}")
        (repo / "README.md").write_text("# test repo\n")
        run("git", "add", "-A")
        run("git", "commit", "-m", "init")
        return repo

    return _make
