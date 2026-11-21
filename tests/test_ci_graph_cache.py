"""CI graph-build cost: build only when needed, reuse the store between runs.

Every xdist run used to build this repository's graph (10-20 minutes, one
worker holding ``.hermes/graph/build.lock`` while the rest wait), including
`unit`, which collects no test that reads it. And each CI checkout wipes
``.hermes/graph``, so `unit-graph` rebuilt from scratch every time. Two pieces:

- ``tests/conftest.py`` builds or refreshes the store only when a collected
  test lives in a graph test file, and at most once per test run.
- ``tools/graph_cache.py`` restores the store from a runner-local cache before
  the graph tests and saves it after, keyed by what changes the store's shape
  (the extractor's source and ``uv.lock``). The build itself is incremental by
  file digest, so a restored store is refreshed, never served stale.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

import conftest

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOL = REPO_ROOT / "tools" / "graph_cache.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("graph_cache_tool", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- conftest: which runs need this repository's graph -----------------------

@pytest.mark.parametrize(
    "paths, expected",
    [
        (["tests/test_graph_view.py"], True),
        (["tests/test_repo_graph_build.py"], True),
        (["tests/test_init.py", "tests/v2/test_p3_controller.py"], False),
        ([], False),
        (["tests/test_init.py", "tests/test_graph_contract_cap.py"], True),
        (["tests/test_ci_graph_cache.py"], False),
        (["tests/graph_fixture/test_graph_projection.py"], False),
        (["tests/graph_fixture/test_repo_graph.py"], False),
        (["tests/graph_fixture/test_repo_graph.py", "tests/test_graph_view_scope.py"], True),
    ],
)
def test_needs_real_graph_only_for_graph_test_files(paths, expected):
    assert conftest._needs_real_graph([REPO_ROOT / p for p in paths]) is expected


def test_refresh_runs_once_per_test_run(tmp_path):
    calls = []
    stamp = tmp_path / "refreshed"

    def build():
        calls.append(1)

    conftest._refresh_store_once(stamp, "run-a", build)
    conftest._refresh_store_once(stamp, "run-a", build)
    assert calls == [1], "a second worker of the same run must not rebuild"
    conftest._refresh_store_once(stamp, "run-b", build)
    assert calls == [1, 1], "a new run refreshes a restored or stale store"


def test_failed_refresh_is_retried_by_the_next_caller(tmp_path):
    stamp = tmp_path / "refreshed"

    def broken():
        raise RuntimeError("build failed")

    with pytest.raises(RuntimeError):
        conftest._refresh_store_once(stamp, "run-a", broken)
    calls = []
    conftest._refresh_store_once(stamp, "run-a", lambda: calls.append(1))
    assert calls == [1], "a failed build must not be stamped as done"


# --- tools/graph_cache.py ------------------------------------------------------

def _fake_repo(root: Path) -> Path:
    (root / "src" / "hermes_pipeline" / "repo_graph").mkdir(parents=True)
    (root / "src" / "hermes_pipeline" / "repo_graph" / "extract.py").write_text("v1\n")
    (root / "uv.lock").write_text("lock v1\n")
    return root


def _fake_store(repo: Path, payload: bytes = b"duck") -> Path:
    graph = repo / ".hermes" / "graph"
    (graph / "test-projections").mkdir(parents=True, exist_ok=True)
    (graph / "repo.duckdb").write_bytes(payload)
    (graph / "build.lock").write_text("")
    (graph / "test-projections" / "x.pickle").write_bytes(b"p")
    return graph


def test_cache_key_tracks_extractor_source_and_lockfile(tmp_path):
    tool = _load_tool()
    repo = _fake_repo(tmp_path / "repo")
    first = tool.cache_key(repo)
    assert tool.cache_key(repo) == first
    (repo / "src" / "hermes_pipeline" / "repo_graph" / "extract.py").write_text("v2\n")
    second = tool.cache_key(repo)
    assert second != first
    (repo / "uv.lock").write_text("lock v2\n")
    assert tool.cache_key(repo) not in (first, second)


def test_save_then_restore_round_trips_only_the_store(tmp_path):
    tool = _load_tool()
    repo = _fake_repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    _fake_store(repo, b"built")

    assert tool.save(repo, cache) is True
    saved = cache / tool.cache_key(repo)
    assert (saved / "repo.duckdb").read_bytes() == b"built"
    assert not (saved / "test-projections").exists()
    assert not (saved / "build.lock").exists()

    clean = _fake_repo(tmp_path / "fresh")
    assert tool.restore(clean, cache) is True
    assert (clean / ".hermes" / "graph" / "repo.duckdb").read_bytes() == b"built"


def test_restore_without_a_cache_is_a_no_op(tmp_path):
    tool = _load_tool()
    repo = _fake_repo(tmp_path / "repo")
    assert tool.restore(repo, tmp_path / "missing") is False
    assert not (repo / ".hermes" / "graph" / "repo.duckdb").exists()


def test_restore_ignores_a_cache_for_another_key(tmp_path):
    tool = _load_tool()
    repo = _fake_repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    _fake_store(repo)
    tool.save(repo, cache)
    other = _fake_repo(tmp_path / "other")
    (other / "uv.lock").write_text("different lock\n")
    assert tool.restore(other, cache) is False


def test_save_without_a_store_saves_nothing_and_save_prunes_old_keys(tmp_path):
    tool = _load_tool()
    repo = _fake_repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    assert tool.save(repo, cache) is False
    _fake_store(repo)
    tool.save(repo, cache)
    old = tool.cache_key(repo)
    (repo / "uv.lock").write_text("lock v2\n")
    tool.save(repo, cache)
    assert not (cache / old).exists(), "superseded keys are pruned"
    assert (cache / tool.cache_key(repo) / "repo.duckdb").is_file()


@pytest.mark.parametrize("code", [0, 3])
def test_run_restores_runs_saves_and_keeps_the_exit_code(tmp_path, code):
    repo = _fake_repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    script = (
        "from pathlib import Path; "
        "g = Path('.hermes/graph'); g.mkdir(parents=True, exist_ok=True); "
        "(g / 'repo.duckdb').write_bytes(b'from-run'); "
        f"raise SystemExit({code})"
    )
    proc = subprocess.run(
        [sys.executable, str(TOOL), "run", "--repo", str(repo), "--cache-dir", str(cache),
         "--", sys.executable, "-c", script],
        cwd=repo, capture_output=True, text=True,
    )
    assert proc.returncode == code, proc.stderr
    tool = _load_tool()
    assert (cache / tool.cache_key(repo) / "repo.duckdb").read_bytes() == b"from-run"


def test_restore_retargets_or_drops_the_active_marker(tmp_path):
    import json

    tool = _load_tool()
    repo = _fake_repo(tmp_path / "repo")
    cache = tmp_path / "cache"
    graph = _fake_store(repo)
    (graph / "active.json").write_text(
        json.dumps({"store": "/old/checkout/.hermes/graph/repo.duckdb", "backend": "duckdb"})
    )
    tool.save(repo, cache)

    fresh = _fake_repo(tmp_path / "fresh")
    assert tool.restore(fresh, cache) is True
    marker = json.loads((fresh / ".hermes" / "graph" / "active.json").read_text())
    assert marker["store"] == str(fresh / ".hermes" / "graph" / "repo.duckdb")
    assert marker["backend"] == "duckdb"

    (cache / tool.cache_key(repo) / "active.json").write_text("not json")
    other = _fake_repo(tmp_path / "other")
    assert tool.restore(other, cache) is True
    assert not (other / ".hermes" / "graph" / "active.json").exists()


def test_run_without_a_command_exits_2(tmp_path):
    repo = _fake_repo(tmp_path / "repo")
    proc = subprocess.run(
        [sys.executable, str(TOOL), "run", "--repo", str(repo), "--cache-dir", str(tmp_path / "c"), "--"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 2
