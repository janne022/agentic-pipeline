"""Shared fixtures for hermes-pipeline tests."""
import copy
import json
import os
import subprocess
from pathlib import Path

import pytest

from hermes_pipeline import graph_view as _graph_view

FIXTURES = Path(__file__).parent / "fixtures"


# --- Spec verification (#148) -------------------------------------------------
#
# Dispatch (acquire_lease) of a schema_version 2 contract needs an ACCEPTED
# spec-verification verdict for the current contract hash. Most controller tests
# exercise what happens AFTER dispatch, so by default every successful
# ``Controller.approve_contract`` here is followed by an independent ACCEPTED
# verdict (verifier "auto-spec-verifier", planner "auto-planner"). Tests that
# exercise the gate itself opt out with ``@pytest.mark.real_spec_verification``
# (tests/v2/test_spec_verification.py does so for the whole module). New tests
# that dispatch contracts need nothing: the default applies. Code that builds a
# Controller outside pytest-collected tests must call
# ``record_spec_verification`` itself (see native_adapter._record_sim_spec_verdict).


def pytest_configure(config):
    config.addinivalue_line("markers", "real_spec_verification: do not auto-record a spec-verification verdict")


@pytest.fixture(autouse=True)
def _auto_spec_verdict(request, monkeypatch):
    if request.node.get_closest_marker("real_spec_verification"):
        return
    from hermes_pipeline import controller as _controller

    original = _controller.Controller.approve_contract

    def approve_and_verify(self, feature_id, *, contract, **kwargs):
        state = original(self, feature_id, contract=contract, **kwargs)
        try:
            self.record_spec_verification(
                feature_id, verifier="auto-spec-verifier", planner="auto-planner",
                contract_hash=contract["contract_sha256"], verdict="ACCEPTED", findings=[])
        except _controller.ControllerError:
            pass
        return state

    # Patch the class that defines the method (a mixin since #278), so Controller itself
    # keeps no second definition of approve_contract.
    owner = next(c for c in _controller.Controller.__mro__ if "approve_contract" in vars(c))
    monkeypatch.setattr(owner, "approve_contract", approve_and_verify)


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
        _projections[key] = _cross_worker_projection(key, repo, kwargs)
    return copy.deepcopy(_projections[key])


def _cross_worker_projection(key, repo, kwargs):
    # Serial runs compute in-process. Under xdist each worker has its own
    # ``_projections``, so without this every worker would pay the 80+ s
    # projection for the same key; one computes it under a lock and the rest
    # unpickle it. The key already carries the store's size and mtime.
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        return _uncached_project_graph(repo, **kwargs)
    import fcntl
    import hashlib
    import pickle

    cache_dir = _REAL_REPO / ".hermes" / "graph" / "test-projections"
    cache_dir.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(repr(key).encode()).hexdigest()
    entry = cache_dir / f"{name}.pickle"
    with open(cache_dir / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if entry.is_file():
                try:
                    return pickle.loads(entry.read_bytes())
                except Exception:  # truncated or stale entry: recompute
                    pass
            result = _uncached_project_graph(repo, **kwargs)
            tmp = entry.with_suffix(".tmp")
            tmp.write_bytes(pickle.dumps(result))
            tmp.replace(entry)
            return result
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


_graph_view.project_graph = _shared_project_graph
_GRAPH_VIEW_GLOBALS = dict(vars(_graph_view))


# --- One graph build under pytest-xdist ---------------------------------------
#
# Serially, the first test that needs this repository's graph builds the store
# (about 9 minutes on a fresh checkout) and every later test reads it. Under
# ``-n`` several workers reach that first test together and each one builds into
# the same DuckDB file, so they collide. When running as an xdist worker, build
# the store once up front under an exclusive file lock; the other workers block
# on the lock, then find the store and read it. A serial run is unchanged.

@pytest.fixture(scope="session", autouse=True)
def _graph_store_built_once():
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        yield
        return
    import fcntl

    graph_dir = _REAL_REPO / ".hermes" / "graph"
    graph_dir.mkdir(parents=True, exist_ok=True)
    with open(graph_dir / "build.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if not _graph_view.active_graph_store_path(_REAL_REPO).is_file():
                _graph_view.build_graph(_REAL_REPO)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    yield
