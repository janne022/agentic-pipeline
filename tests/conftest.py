"""Shared fixtures for hermes-pipeline tests."""
import copy
import json
import subprocess
from pathlib import Path

import pytest

from hermes_pipeline import graph_view as _graph_view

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


# --- Shared projection of this repository's own graph ------------------------
#
# About 60 tests project this repository's graph, and one projection costs
# 80+ seconds on a CI runner, which was most of the suite's wall time. The
# projection is a pure function of the stored snapshot, the call's arguments
# and ``NODE_CAPS``, so it is computed once per distinct input and every
# caller gets a deep copy it may mutate.
#
# The cache steps aside whenever its inputs are not the whole story: another
# repository (tests build fixtures in tmp_path), positional extras, or any
# graph_view module global replaced or added since import - which is what
# ``monkeypatch.setattr(graph_view, ...)`` does. The snapshot's size and
# mtime are part of the key, so a rebuilt store is never served stale.

_REAL_REPO = Path(__file__).resolve().parents[1]
_uncached_project_graph = _graph_view.project_graph
_projections: dict[tuple, dict] = {}


def _graph_view_patched() -> bool:
    current = vars(_graph_view)
    if current.keys() != _GRAPH_VIEW_GLOBALS.keys():
        return True
    return any(current[name] is not value for name, value in _GRAPH_VIEW_GLOBALS.items())


def _shared_project_graph(repo, *args, **kwargs):
    try:
        own_repo = Path(repo).resolve() == _REAL_REPO
    except (TypeError, OSError):
        own_repo = False
    if not own_repo or args or _graph_view_patched():
        return _uncached_project_graph(repo, *args, **kwargs)
    store = _graph_view.active_graph_store_path(_REAL_REPO)
    if not store.is_file():
        # Let the real call build (or refuse) exactly as it would uncached.
        return _uncached_project_graph(repo, *args, **kwargs)
    # With a store on disk ``build=True`` reads it as-is, so both spellings
    # are the same projection.
    options = {k: v for k, v in kwargs.items() if k != "build"}
    stat = store.stat()
    key = (
        json.dumps(options, sort_keys=True, default=str),
        str(store), stat.st_size, stat.st_mtime_ns,
        tuple(sorted(_graph_view.NODE_CAPS.items())),
    )
    if key not in _projections:
        _projections[key] = _uncached_project_graph(repo, **kwargs)
    return copy.deepcopy(_projections[key])


_graph_view.project_graph = _shared_project_graph
_GRAPH_VIEW_GLOBALS = dict(vars(_graph_view))
