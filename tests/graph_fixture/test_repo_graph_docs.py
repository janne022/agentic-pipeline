"""Markdown as a first-class graph citizen: DOCUMENTED_BY / RATIONALE_FOR /
SUPERSEDES edges, and the `documentation` and `decision` query kinds.

The edge derivation is deterministic and declared (card t_52d5b97c D2.1/D2.2):
every edge is read from a committed file, never inferred from code, so all
three carry `resolved: declared` and `confidence: 1.0`.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from agentic_pipeline.repo_graph import build_graph, query_graph

CAVEAT_FIELD = "caveat"

# Every edge a doc-owning markdown file contributes, by type.
DOC_EDGE_TYPES = {"DOCUMENTED_BY", "RATIONALE_FOR", "SUPERSEDES"}


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _record(
    key: str,
    status: str,
    scope: str,
    decision: str,
    *,
    supersedes: str = "none",
) -> str:
    return (
        "---\n"
        f"key: {key}\n"
        f"status: {status}\n"
        "decided_by: \"@planner\"\n"
        "decided_at: 2026-09-20\n"
        f"scope: \"{scope}\"\n"
        f"supersedes: {supersedes}\n"
        "---\n"
        "\n"
        "## Decision\n"
        "\n"
        f"{decision}\n"
        "\n"
        "## Why\n"
        "\n"
        "Because the measured alternative was worse.\n"
    )


def _fixture_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "doc-fixture"
    _write(repo / "README.md", "# doc fixture\n")
    # A doc that heads a subtree; the symbol two directories down reaches it.
    _write(
        repo / "src" / "feature" / "index.md",
        "# feature\n\n## Decision\n\nThe feature stays one module wide.\n",
    )
    _write(
        repo / "src" / "feature" / "deep" / "inner" / "mod.py",
        "def inner() -> int:\n    return 1\n",
    )
    _write(repo / "src" / "feature" / "deep" / "other.py", "VALUE = 2\n")
    _write(repo / "tools" / "helper.py", "def help_me() -> None:\n    pass\n")

    records = repo / "docs" / "decisions"
    _write(
        records / "keep-it-narrow.md",
        _record("keep-it-narrow", "accepted", "src/feature", "Keep the scope one module wide."),
    )
    _write(
        records / "global-guard.md",
        _record("global-guard", "accepted", "*", "Guard every repository at the boundary."),
    )
    _write(
        records / "not-yet.md",
        _record("not-yet", "proposed", "src/feature", "Maybe split the module."),
    )
    _write(
        records / "no-way.md",
        _record("no-way", "rejected", "src/feature", "Splitting the module was rejected."),
    )
    _write(
        records / "old-greeting.md",
        _record("old-greeting", "superseded", "src/feature", "Greet with a fixed prefix."),
    )
    _write(
        records / "new-greeting.md",
        _record(
            "new-greeting",
            "accepted",
            "src/feature",
            "Greet with the caller's own prefix.",
            supersedes="old-greeting",
        ),
    )
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Graph Test",
            "-c",
            "user.email=graph@example.invalid",
            "commit",
            "-q",
            "-m",
            "seed",
        ],
        cwd=repo,
        check=True,
    )
    return repo


def _all_edges(store_path: Path) -> list[dict]:
    """Every edge in the snapshot, read through the public query surface.

    Covers each node the doc pass can hang an edge on: every indexed file plus
    the directory nodes the head docs point at.
    """
    seen: dict[tuple, dict] = {}
    roots = [
        "file:doc-fixture/README.md",
        "file:doc-fixture/docs/decisions/new-greeting.md",
        "file:doc-fixture/docs/decisions/old-greeting.md",
        "markdown:doc-fixture/docs/decisions/new-greeting.md",
        "markdown:doc-fixture/docs/decisions/old-greeting.md",
        "file:doc-fixture/src/feature/index.md",
        "file:doc-fixture/src/feature/deep/inner/mod.py",
        "file:doc-fixture/src/feature/deep/other.py",
        "file:doc-fixture/tools/helper.py",
        "dir:doc-fixture",
        "dir:doc-fixture/src/feature",
        "repo:doc-fixture",
    ]
    for value in roots:
        for edge in query_graph(store_path, "neighbors", value):
            key = (edge["src"], edge["dst"], edge["type"], edge["pass_name"])
            seen[key] = edge
    return list(seen.values())


class TestDocEdges:
    def test_all_three_edge_types_are_declared_with_full_confidence(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        edges = [
            edge
            for edge in _all_edges(report.store_path)
            if edge["type"] in DOC_EDGE_TYPES
        ]
        by_type = {edge["type"] for edge in edges}
        assert by_type == DOC_EDGE_TYPES
        assert all(edge["resolved"] == "declared" for edge in edges)
        assert all(edge["confidence"] == 1.0 for edge in edges)
        assert all(edge["pass_name"] for edge in edges)
        sample = next(edge for edge in edges if edge["type"] == "SUPERSEDES")
        assert sample["src"] == (
            "markdown:doc-fixture/docs/decisions/new-greeting.md"
        )
        assert sample["dst"] == (
            "markdown:doc-fixture/docs/decisions/old-greeting.md"
        )

    def test_symbol_two_directories_down_reaches_the_subdirectory_head_doc(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        result = query_graph(
            report.store_path,
            "documentation",
            "python:doc-fixture/src/feature/deep/inner/mod.py#inner",
        )
        assert [doc["path"] for doc in result["documents"]] == [
            "src/feature/index.md",
            "README.md",
        ]

    def test_a_doc_in_its_own_directory_has_no_self_edge(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        edges = _all_edges(report.store_path)
        self_edges = [
            edge for edge in edges if edge["src"] == edge["dst"]
        ]
        assert self_edges == []
        # The head doc's own file still points at the CONTAINS node that IS
        # its markdown node; what must not exist is a DOCUMENTED_BY edge from
        # the doc to itself.
        head = "markdown:doc-fixture/src/feature/index.md"
        assert [
            edge
            for edge in edges
            if edge["type"] == "DOCUMENTED_BY" and edge["src"] == edge["dst"]
        ] == []
        assert [
            edge
            for edge in edges
            if edge["type"] == "DOCUMENTED_BY"
            and edge["src"] == f"file:doc-fixture/src/feature/index.md"
            and edge["dst"] == head
        ] == []

    def test_a_doc_covers_the_directory_it_heads(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        edges = [
            edge
            for edge in query_graph(
                report.store_path, "neighbors", "dir:doc-fixture/src/feature"
            )
            if edge["type"] == "DOCUMENTED_BY"
        ]
        assert [(edge["src"], edge["dst"]) for edge in edges] == [
            (
                "dir:doc-fixture/src/feature",
                "markdown:doc-fixture/src/feature/index.md",
            )
        ]

    def test_repo_wide_scope_is_one_edge_to_the_repo_root(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        edges = [
            edge
            for edge in _all_edges(report.store_path)
            if edge["type"] == "RATIONALE_FOR"
        ]
        repo_wide = [
            edge
            for edge in edges
            if edge["src"] == "markdown:doc-fixture/docs/decisions/global-guard.md"
        ]
        assert [(edge["dst"], edge["confidence"]) for edge in repo_wide] == [
            ("repo:doc-fixture", 1.0)
        ]
        # The two accepted src/feature records give one edge per file in scope;
        # the repo-wide record must not add a second set on top of that.
        per_file = [
            edge
            for edge in edges
            if edge["dst"].startswith("file:doc-fixture/")
        ]
        assert len(per_file) == 6  # 3 in-scope files x 2 accepted records
        assert len(edges) == len(per_file) + 1

    def test_only_accepted_records_govern(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        records = query_graph(
            report.store_path, "decision", "src/feature/deep/other.py"
        )["records"]
        # The repo-wide record governs every path; the two accepted
        # src/feature records govern this one. proposed/rejected/superseded
        # govern nothing.
        assert [record["key"] for record in records] == [
            "global-guard",
            "keep-it-narrow",
            "new-greeting",
        ]
        keys = {
            edge["src"]
            for edge in _all_edges(report.store_path)
            if edge["type"] == "RATIONALE_FOR"
        }
        assert "markdown:doc-fixture/docs/decisions/not-yet.md" not in keys
        assert "markdown:doc-fixture/docs/decisions/no-way.md" not in keys
        assert "markdown:doc-fixture/docs/decisions/old-greeting.md" not in keys
        # Indexed as nodes even though they govern nothing.
        listed = query_graph(report.store_path, "decision", "")["records"]
        assert {record["key"] for record in listed} >= {
            "not-yet",
            "no-way",
            "old-greeting",
        }

    def test_superseded_record_keeps_its_own_edges(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        edges = [
            edge
            for edge in _all_edges(report.store_path)
            if edge["type"] == "SUPERSEDES"
        ]
        assert [(edge["src"], edge["dst"]) for edge in edges] == [
            (
                "markdown:doc-fixture/docs/decisions/new-greeting.md",
                "markdown:doc-fixture/docs/decisions/old-greeting.md",
            )
        ]
        by_key = {
            record["key"]: record
            for record in query_graph(report.store_path, "decision", "")["records"]
        }
        assert by_key["old-greeting"]["status"] == "superseded"
        assert by_key["new-greeting"]["supersedes"] == "old-greeting"


class TestDocQueries:
    def test_documentation_returns_the_decision_body_text(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        result = query_graph(
            report.store_path, "documentation", "file:doc-fixture/src/feature/deep/other.py"
        )
        decisions = {record["key"]: record for record in result["decisions"]}
        assert decisions["keep-it-narrow"]["decision"] == (
            "Keep the scope one module wide."
        )
        assert decisions["global-guard"]["path"] == "docs/decisions/global-guard.md"
        assert decisions["global-guard"]["status"] == "accepted"
        docs = {doc["path"]: doc for doc in result["documents"]}
        assert docs["src/feature/index.md"]["decision"] == (
            "The feature stays one module wide."
        )

    def test_documentation_accepts_a_bare_repo_relative_path(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        result = query_graph(
            report.store_path, "documentation", "src/feature/deep/inner/mod.py"
        )
        assert result["file"] == "src/feature/deep/inner/mod.py"
        docs = {doc["path"] for doc in result["documents"]}
        assert "src/feature/index.md" in docs

    def test_decision_accepts_a_path_prefix_and_a_bare_key(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        by_prefix = query_graph(report.store_path, "decision", "src/feature")
        assert [record["key"] for record in by_prefix["records"]] == [
            "global-guard",
            "keep-it-narrow",
            "new-greeting",
        ]
        by_key = query_graph(report.store_path, "decision", "not-yet")
        assert [record["key"] for record in by_key["records"]] == ["not-yet"]
        assert by_key["records"][0]["status"] == "proposed"
        repo_wide = query_graph(report.store_path, "decision", "tools/helper.py")
        assert [record["key"] for record in repo_wide["records"]] == ["global-guard"]

    def test_both_kinds_carry_the_caveat(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        for kind, value in (
            ("documentation", "file:doc-fixture/src/feature/deep/other.py"),
            ("decision", "src/feature"),
        ):
            result = query_graph(report.store_path, kind, value)
            caveat = result[CAVEAT_FIELD].lower()
            assert "navigation evidence" in caveat
            assert "not proof" in caveat

    def test_missing_snapshot_reports_the_fact_and_builds_nothing(
        self, tmp_path: Path, capsys
    ) -> None:
        from agentic_pipeline.cli import main

        repo = tmp_path / "no-snapshot"
        repo.mkdir()

        for kind, value in (
            ("documentation", "python:x/src/app.py#app"),
            ("decision", "src"),
        ):
            code = main(["graph", "query", "--repo", str(repo), kind, value])
            assert code == 2
        err = capsys.readouterr().err
        assert err.count("graph error:") == 2
        assert not (repo / ".apipe").exists()

    def test_cli_emits_the_two_kinds_as_json(self, tmp_path: Path, capsys) -> None:
        from agentic_pipeline.cli import main

        repo = _fixture_repo(tmp_path)
        assert main(["graph", "build", "--repo", str(repo), "--full"]) == 0
        capsys.readouterr()

        assert main(
            ["graph", "query", "--repo", str(repo), "decision", "src/feature"]
        ) == 0
        payload = json.loads(capsys.readouterr().out)
        assert [record["key"] for record in payload["records"]] == [
            "global-guard",
            "keep-it-narrow",
            "new-greeting",
        ]
        assert main(
            [
                "graph",
                "query",
                "--repo",
                str(repo),
                "documentation",
                "file:doc-fixture/src/feature/deep/other.py",
            ]
        ) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["node"] == "file:doc-fixture/src/feature/deep/other.py"


class TestDocSnapshotIncrements:
    def test_markdown_ids_are_stable_across_two_full_builds(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        first = build_graph(repo, incremental=False)
        first_docs = query_graph(first.store_path, "decision", "")["records"]
        second = build_graph(repo, incremental=False)
        second_docs = query_graph(second.store_path, "decision", "")["records"]

        assert first_docs == second_docs
        assert {record["node"] for record in first_docs} == {
            f"markdown:doc-fixture/docs/decisions/{name}.md"
            for name in (
                "global-guard",
                "keep-it-narrow",
                "new-greeting",
                "no-way",
                "not-yet",
                "old-greeting",
            )
        }

    def test_a_new_file_under_a_scope_is_governed_by_an_existing_record(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)
        build_graph(repo, incremental=False)

        _write(repo / "src" / "feature" / "deep" / "late.py", "LATE = 3\n")
        report = build_graph(repo)

        assert "src/feature/deep/late.py" in report.files_changed
        records = query_graph(
            report.store_path, "decision", "src/feature/deep/late.py"
        )["records"]
        assert [record["key"] for record in records] == [
            "global-guard",
            "keep-it-narrow",
            "new-greeting",
        ]

    def test_a_new_head_doc_retargets_files_that_did_not_change(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)
        build_graph(repo, incremental=False)

        _write(repo / "src" / "feature" / "deep" / "README.md", "# deep\n")
        report = build_graph(repo)

        result = query_graph(
            report.store_path, "documentation", "file:doc-fixture/src/feature/deep/other.py"
        )
        assert [doc["path"] for doc in result["documents"]] == [
            "src/feature/deep/README.md",
            "src/feature/index.md",
            "README.md",
        ]


class TestDocEdgesDoNotChangeExistingKinds:
    def test_definition_references_imports_neighbors_are_unchanged(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo, incremental=False)

        assert [node["id"] for node in query_graph(report.store_path, "definition", "inner")] == [
            "python:doc-fixture/src/feature/deep/inner/mod.py#inner"
        ]
        assert query_graph(report.store_path, "references", "inner") == []
        assert query_graph(
            report.store_path, "imports", "file:doc-fixture/tools/helper.py"
        ) == []
        neighbors = query_graph(
            report.store_path, "neighbors", "file:doc-fixture/tools/helper.py"
        )
        assert [edge for edge in neighbors if edge["type"] == "DOCUMENTED_BY"] == [
            {
                "src": "file:doc-fixture/tools/helper.py",
                "dst": "markdown:doc-fixture/README.md",
                "type": "DOCUMENTED_BY",
                "resolved": "declared",
                "confidence": 1.0,
                "pass_name": "doc-pointer",
                "span": None,
                "props": {},
            }
        ]
