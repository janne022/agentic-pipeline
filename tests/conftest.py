"""Shared fixtures for agentic-pipeline tests."""
import copy
import dataclasses
import fnmatch
import json
import os
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest

import listen_guard
import merge_guard
import tree_audit
from agentic_pipeline import _controller_core, _controller_release, gh_run, mergeauth
from agentic_pipeline import graph_view as _graph_view

FIXTURES = Path(__file__).parent / "fixtures"

_SLIM_KEYS = ("coverage", "invariants", "coverage_count", "invariants_count")


def same_state(full: dict, receipt: dict) -> bool:
    """Compare get_feature with a receipt/snapshot state (#667).

    get_feature carries the contract's full coverage and invariants lists; receipts and
    journal snapshots carry only their counts. Ignore exactly those four contract keys.
    """
    def strip(s: dict) -> dict:
        return {**s, "contract": {k: v for k, v in s["contract"].items() if k not in _SLIM_KEYS}}
    return strip(full) == strip(receipt)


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
    from agentic_pipeline.testing_contracts import INVARIANT_LAYERS

    for layer in INVARIANT_LAYERS:
        config.addinivalue_line("markers", f"{layer}: invariant-driven test layer '{layer}' (testing_contracts.INVARIANT_LAYERS)")
    config.addinivalue_line("markers", "real_spec_verification: do not auto-record a spec-verification verdict")
    config.addinivalue_line("markers", "real_layer_cases: do not add coverage for the layers a contract demands (#676)")


@pytest.fixture(autouse=True)
def _auto_spec_verdict(request, monkeypatch):
    if request.node.get_closest_marker("real_spec_verification"):
        return
    from agentic_pipeline import controller as _controller

    original = _controller.Controller.approve_contract

    def approve_and_verify(self, feature_id, *, contract, **kwargs):
        state = original(self, feature_id, contract=contract, **kwargs)
        try:
            self.record_spec_verification(
                feature_id, verifier="auto-spec-verifier", planner="auto-planner",
                contract_hash=state["contract_sha256"], verdict="ACCEPTED", findings=[])
        except _controller.ControllerError:
            pass
        return state

    # Patch the class that defines the method (a mixin since #278), so Controller itself
    # keeps no second definition of approve_contract.
    owner = next(c for c in _controller.Controller.__mro__ if "approve_contract" in vars(c))
    monkeypatch.setattr(owner, "approve_contract", approve_and_verify)


def _with_layer_cases(contract):
    """The contract with every layer its milestones demand covered by one of the milestone's own cases (#676).

    Approval refuses a demanded layer with no case. Most controller tests fix a milestone by the
    default risk and surfaces and care about leases, receipts or verdicts, not layers, so by default
    their contract gets the missing coverage rows. A test of the layer rule itself opts out with
    ``@pytest.mark.real_layer_cases``.
    """
    from agentic_pipeline.testing_contracts import layer_gaps

    if not isinstance(contract, dict):
        return contract
    gaps = layer_gaps(contract)
    if not gaps:
        return contract
    out = copy.deepcopy(contract)
    milestones = {m.get("id"): m for m in out["milestones"] if isinstance(m, dict)}
    for mid, layer, _why in gaps:
        m = milestones[mid]
        cases = [c for c in m.get("case_ids") or [] if isinstance(c, str)]
        reqs = m.get("requirements") or []
        if cases and reqs:
            out.setdefault("coverage", []).append({"requirement_id": reqs[0], "case_ids": [cases[0]], "layer": layer})
    return out


@pytest.fixture(autouse=True)
def _auto_layer_cases(request, monkeypatch):
    if request.node.get_closest_marker("real_layer_cases"):
        return
    from agentic_pipeline import controller as _controller

    owner = next(c for c in _controller.Controller.__mro__ if "approve_contract" in vars(c))
    original = owner.approve_contract

    def approve_layered(self, feature_id, *, contract, **kwargs):
        return original(self, feature_id, contract=_with_layer_cases(contract), **kwargs)

    monkeypatch.setattr(owner, "approve_contract", approve_layered)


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


# --- No writes into the real source tree (#680) -------------------------------

_tree_audit = tree_audit.TreeAudit(Path(__file__).resolve().parents[1])
_tree_audit.install()
listen_guard.install()
merge_guard.install()


def _fail_on_tree_writes() -> None:
    written = _tree_audit.drain()
    if written:
        pytest.fail(
            "wrote into the real source tree (other tests read and build it); work on a copy "
            "in tmp_path. This test wrote it, or an earlier test may have, in the teardown of "
            "a module or session fixture:\n" + "\n".join(written),
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _real_tree_untouched():
    yield
    _fail_on_tree_writes()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    result = yield
    # The last test tears down the module and session fixtures after its own check above.
    # A hook here, not pytest_sessionfinish: an xdist worker's exit status is dropped there.
    if nextitem is None:
        _fail_on_tree_writes()
    return result


@pytest.fixture(autouse=True)
def _no_real_listener():
    yield
    if started := listen_guard.drain():
        pytest.fail("started a real gh event listen:\n" + "\n".join(started), pytrace=False)


@pytest.fixture(autouse=True)
def _no_real_merge():
    yield
    if reached := merge_guard.drain():
        pytest.fail("reached a real merge:\n" + "\n".join(reached), pytrace=False)


# --- No test reads a real pull request from the belt (#855) ------------------
#
# ``apipe run`` reads the feature's pull request at QA_APPROVED, and many belt rigs have no fake GitHub. Without one
# the read fails, which the belt answers as it did before; a test that fakes ``gh_run.run`` gets the real read.


@pytest.fixture(scope="session", autouse=True)  # session: module fixtures run the belt too
def _no_real_pr_read():
    real_run, read = gh_run.run, mergeauth.pr_merge_state

    def only_with_a_fake_gh(repo, number):
        if gh_run.run is real_run:
            raise mergeauth.SourceError("no fake GitHub in this test")
        return read(repo, number)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mergeauth, "pr_merge_state", only_with_a_fake_gh)
        yield


# --- No test reads this checkout's release: setting (#829) --------------------
#
# A Controller without ``root`` takes the checkout it is imported from, and this repository has release and
# auto merge on: a test about something else would submit a release. Only the reading of ``release:`` is
# changed, to "off", and only for that root; gates, skills and the harness pin read the checkout as before,
# and a root that a test gives itself is read as written. ``load_validate`` still shows the real values.


@pytest.fixture(autouse=True)
def _checkout_release_off(monkeypatch):
    checkouts = {Path(__file__).resolve().parents[1], Path(_controller_core.__file__).resolve().parents[2]}
    read = _controller_release._release_manifest

    def release_off_here(root):
        manifest = read(root)
        if Path(root).resolve() in checkouts:
            return dataclasses.replace(manifest, release_enabled=False, release_auto_merge=False)
        return manifest

    monkeypatch.setattr(_controller_release, "_release_manifest", release_off_here)


# --- Child pytest runs stay out of the shared temp directory (#859) -----------
#
# pytest without ``--basetemp`` removes old numbered directories under
# ``<temp root>/pytest-of-<user>`` when it exits, which can be whole runs of
# others and can take minutes. A child that inherits this environment takes a
# root inside this session's own temp directory instead.


@pytest.fixture(scope="session", autouse=True)
def _child_pytest_temp_root(tmp_path_factory):
    # ``mktemp`` fixes this session's own base directory first, so it does not move.
    root = tmp_path_factory.mktemp("child-temproot")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PYTEST_DEBUG_TEMPROOT", str(root))
        yield


# --- Guard tests do not read the caller's option variables -------------------
#
# The guard reads its ``_OPTION_VARIABLES`` from its own environment, and the
# fixture above (or the verifier running this suite) sets one of them. A test of
# the guard that wants one sets it itself. Hook child processes copy this
# environment, so they get none either.

_GUARD_TESTS = ("test_guard*.py", "test_pipeline_guard.py", "test_hook_fail_closed.py",
                "test_skill_write_guard.py", "test_command_wrappers.py")


@pytest.fixture(autouse=True)
def _no_option_variables_in_guard_tests(request, monkeypatch):
    if any(fnmatch.fnmatch(request.path.name, pattern) for pattern in _GUARD_TESTS):
        from agentic_pipeline.guard_adapter import _OPTION_VARIABLES

        for name in _OPTION_VARIABLES:
            monkeypatch.delenv(name, raising=False)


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

    cache_dir = _REAL_REPO / ".apipe" / "graph" / "test-projections"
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


# --- One graph refresh per test run -------------------------------------------
#
# Building this repository's graph takes 10-20 minutes from scratch. Only tests
# in the graph test files read it, so a run that collects none of them (the CI
# `unit` job) neither builds nor locks, serially or under xdist.
#
# A run that does collect them refreshes the store once, under an exclusive file
# lock: under ``-n`` every worker reaches the fixture together, the first takes
# the lock and refreshes, and the others block, then see the run's stamp and
# skip. The refresh is ``build_graph``, which is incremental by file digest, so
# it cheaply turns a store restored from a cache (tools/graph_cache.py) or left
# by an older run into a current one, instead of serving it stale. The stamp is
# written only after a successful build, so a failed refresh is retried.

_GRAPH_TEST_GLOBS = ("test_graph_*.py", "test_repo_graph*.py")
_TESTS_DIR = Path(__file__).resolve().parent
_PROCESS_RUN_ID = uuid.uuid4().hex


def _needs_real_graph(paths) -> bool:
    """True if any collected test file is one that reads this repo's graph.

    Only graph test files directly under ``tests/`` do. Those under
    ``tests/graph_fixture/`` run on small synthetic repos and never need the
    real store, so collecting only them builds nothing.
    """
    return any(
        Path(p).resolve().parent == _TESTS_DIR
        and fnmatch.fnmatch(Path(p).name, glob)
        for p in paths
        for glob in _GRAPH_TEST_GLOBS
    )


def _refresh_store_once(stamp: Path, run_id: str, build: Callable[[], object]) -> None:
    """Call ``build`` unless ``stamp`` already records ``run_id``.

    The caller holds the lock. The stamp is written (atomically) only after
    ``build`` returns; if it raises, nothing is written.
    """
    if stamp.is_file() and stamp.read_text(encoding="utf-8") == run_id:
        return
    build()
    tmp = stamp.with_name(stamp.name + ".tmp")
    tmp.write_text(run_id, encoding="utf-8")
    os.replace(tmp, stamp)


@pytest.fixture(scope="session", autouse=True)
def _graph_store_built_once(request):
    if not _needs_real_graph(item.path for item in request.session.items):
        yield
        return
    run_id = os.environ.get("PYTEST_XDIST_TESTRUNUID") or _PROCESS_RUN_ID
    graph_dir = _REAL_REPO / ".apipe" / "graph"
    graph_dir.mkdir(parents=True, exist_ok=True)

    def refresh() -> None:
        _refresh_store_once(
            graph_dir / "built-for-run",
            run_id,
            lambda: _graph_view.build_graph(_REAL_REPO),
        )

    try:
        import fcntl
    except ImportError:  # Windows: no lock available
        refresh()
    else:
        with open(graph_dir / "build.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                refresh()
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    yield
