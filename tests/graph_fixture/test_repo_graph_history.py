"""Co-change history and the orphan adjudication queue.

Co-change is measured, not judged: two files are coupled because commits
touched them together, and an isolated file is one nothing points at and
nothing changes with — evidence for a human to adjudicate, never a verdict.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from agentic_pipeline.repo_graph import build_graph, query_graph
from agentic_pipeline.repo_graph.service import GraphError


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _commit(repo: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c", "user.name=Graph Test",
            "-c", "user.email=graph@example.invalid",
            "commit", "-q", "-m", message,
        ],
        cwd=repo,
        check=True,
    )


def _history_repo(tmp_path: Path) -> Path:
    """Three commits: two coupled files, one README, one isolated doc."""
    repo = tmp_path / "history-repo"
    _write(
        repo / "src" / "app.py",
        "from .service import make_greeting\n\n"
        "def greet(name: str) -> str:\n"
        "    return make_greeting(name)\n",
    )
    _write(
        repo / "src" / "service.py",
        "def make_greeting(name: str) -> str:\n"
        "    return f'Hello {name}'\n",
    )
    _write(repo / "README.md", "History fixture.\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    _commit(repo, "add the greeting path")

    _write(
        repo / "src" / "app.py",
        "from .service import make_greeting\n\n"
        "def greet(name: str) -> str:\n"
        "    return make_greeting(name).strip()\n",
    )
    _write(
        repo / "src" / "service.py",
        "def make_greeting(name: str) -> str:\n"
        "    return f'Hello {name}!'\n",
    )
    _commit(repo, "change greeting and its helper together")

    _write(repo / "docs" / "notes.md", "Isolated notes nobody links or edits.\n")
    _commit(repo, "add notes")
    # Present in the tree, in no commit: unmeasured, so not adjudicated.
    _write(repo / "scratch.py", "def scratch():\n    return 1\n")
    return repo


class TestCoChangeEdges:
    def test_weight_is_the_number_of_commits_that_touched_both_files(
        self, tmp_path: Path
    ) -> None:
        repo = _history_repo(tmp_path)
        report = build_graph(repo, incremental=False)

        assert report.history_commits == 3
        assert report.cochange_pairs == 3
        assert query_graph(report.store_path, "cochange", "src/app.py") == [
            {"src": "src/app.py", "dst": "src/service.py", "count": 2},
            {"src": "README.md", "dst": "src/app.py", "count": 1},
        ]

    def test_a_file_committed_alone_has_no_co_change_partner(self, tmp_path: Path) -> None:
        repo = _history_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        assert query_graph(report.store_path, "cochange", "docs/notes.md") == []
        assert query_graph(report.store_path, "cochange", "")[0] == {
            "src": "src/app.py",
            "dst": "src/service.py",
            "count": 2,
        }

    def test_history_is_not_stored_per_snapshot(self, tmp_path: Path) -> None:
        """No snapshot bloat: a second build does not accumulate rows."""
        repo = _history_repo(tmp_path)

        report = build_graph(repo, incremental=False)
        first = query_graph(report.store_path, "cochange", "")
        build_graph(repo, incremental=False)

        assert query_graph(report.store_path, "cochange", "") == first


class TestOrphanQueue:
    def test_isolated_file_is_listed_with_age_and_evidence(self, tmp_path: Path) -> None:
        repo = _history_repo(tmp_path)
        report = build_graph(repo, incremental=False)

        queue = query_graph(report.store_path, "orphans", "")

        # scratch.py is in the tree but in no commit: no age to report.
        assert [row["path"] for row in queue] == ["docs/notes.md"]
        row = queue[0]
        assert row["node"] == "markdown:history-repo/docs/notes.md"
        assert row["lang"] == "markdown"
        assert len(row["last_commit"]) == 40
        assert 0 <= row["age_days"] <= 1
        assert row["inbound_references"] == 0
        assert row["cochange_partners"] == 0

    def test_referenced_files_and_co_change_partners_are_not_orphans(
        self, tmp_path: Path
    ) -> None:
        repo = _history_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        paths = {row["path"] for row in query_graph(report.store_path, "orphans", "")}
        assert "src/service.py" not in paths  # imported by app.py, coupled to it
        assert "src/app.py" not in paths  # coupled to service.py
        assert "README.md" not in paths  # coupled to both in the first commit

    def test_queue_fails_closed_when_the_store_holds_no_history(self, tmp_path: Path) -> None:
        repo = tmp_path / "no-git"
        _write(repo / "src" / "solo.py", "def solo():\n    return 1\n")
        report = build_graph(repo, incremental=False)

        with pytest.raises(GraphError, match="no git history"):
            query_graph(report.store_path, "orphans", "")


class TestHistoryCli:
    def test_build_reports_history_and_cli_serves_the_queue(
        self, tmp_path: Path, capsys
    ) -> None:
        from agentic_pipeline.cli import main

        repo = _history_repo(tmp_path)
        assert main(["graph", "build", "--repo", str(repo), "--full"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["history_commits"] == 3
        assert payload["cochange_pairs"] == 3

        assert main(["graph", "query", "--repo", str(repo), "orphans", ""]) == 0
        assert [row["path"] for row in json.loads(capsys.readouterr().out)] == [
            "docs/notes.md"
        ]

    def test_orphan_queue_survives_the_sqlite_fallback(self, tmp_path: Path) -> None:
        repo = _history_repo(tmp_path)
        store_module = sys.modules["agentic_pipeline.repo_graph.store"]
        with patch.object(store_module, "duckdb_available", return_value=False):
            report = build_graph(repo, incremental=False)

        assert report.backend == "sqlite"
        assert [row["path"] for row in query_graph(report.store_path, "orphans", "")] == [
            "docs/notes.md"
        ]
        assert query_graph(report.store_path, "cochange", "src/service.py") == [
            {"src": "src/app.py", "dst": "src/service.py", "count": 2},
            {"src": "README.md", "dst": "src/service.py", "count": 1},
        ]


def test_non_utf8_paths_stay_distinct_and_storable(tmp_path):
    """#619: names differing only in non-UTF-8 bytes must not collapse."""
    from agentic_pipeline.repo_graph.cochange import read_history, storable_path
    from agentic_pipeline.repo_graph.store import GraphStore

    repo = tmp_path / "bytes-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    root = str(repo).encode()
    try:
        for name in (b"a\xe9.txt", b"a\xe8.txt"):
            with open(root + b"/" + name, "wb") as handle:
                handle.write(b"x")
    except (OSError, UnicodeError):
        pytest.skip("filesystem refuses non-UTF-8 file names")
    _commit(repo, "two odd names")

    history = read_history(repo)
    assert len(history.last_changed) == 2
    assert len(history.pairs) == 1
    stored = sorted(storable_path(p) for p in history.last_changed)
    assert stored == ["a\\udce8.txt", "a\\udce9.txt"]

    store = GraphStore.open(tmp_path / "graph.sqlite", mode="stdlib")
    store.record_history(history)
    changes, pairs = store._history_rows()
    assert sorted(row[0] for row in changes) == stored
    assert len(pairs) == 1
