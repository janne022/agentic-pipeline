"""Behavior tests for the lightweight repository graph."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from hermes_pipeline.repo_graph import build_graph, query_graph


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _fixture_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "fixture-repo"
    _write(
        repo / "src" / "app.py",
        "from .service import make_greeting\n\n"
        "def greet(name: str) -> str:\n"
        "    return make_greeting(name)\n\n"
        "def render() -> str:\n"
        "    return greet('Ada')\n",
    )
    _write(
        repo / "src" / "service.py",
        "def make_greeting(name: str) -> str:\n"
        "    return f'Hello {name}'\n",
    )
    _write(
        repo / "web" / "seeded.ts",
        "import { makeValue } from './values';\n"
        "export function seeded(): number {\n  return makeValue();\n}\n",
    )
    _write(
        repo / "web" / "values.ts",
        "export function makeValue(): number {\n  return 1;\n}\n",
    )
    _write(
        repo / "src" / "workers.py",
        "class First:\n"
        "    def run(self):\n"
        "        return 1\n\n"
        "class Second:\n"
        "    def run(self):\n"
        "        return 2\n",
    )
    _write(repo / "src" / "README.md", "Service documentation.\n")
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


class TestRepoGraphFixtureQueries:
    def test_fixture_build_finds_seeded_python_definition(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo)

        assert report.backend == "duckdb"
        assert report.store_path == repo / ".hermes" / "graph" / "repo.duckdb"
        assert report.store_path.is_file()
        definitions = query_graph(report.store_path, "definition", "greet")
        assert [node["id"] for node in definitions] == [
            "python:fixture-repo/src/app.py#greet"
        ]
        assert definitions[0]["type"] == "function"
        assert definitions[0]["span"] == [3, 4]
        references = query_graph(report.store_path, "references", "greet")
        assert [edge["src"] for edge in references] == [
            "python:fixture-repo/src/app.py"
        ]
        imports = query_graph(report.store_path, "imports", "python:fixture-repo/src/app.py")
        assert [(edge["dst"], edge["pass_name"]) for edge in imports] == [
            (".service", "parser-import")
        ]
        neighbors = query_graph(
            report.store_path,
            "neighbors",
            "python:fixture-repo/src/app.py#greet",
        )
        assert neighbors
        assert all(edge["confidence"] > 0 for edge in neighbors)
        assert all(edge["resolved"] in {"semantic", "syntactic", "declared"} for edge in neighbors)
        assert definitions[0]["props"]["doc"] == "src/README.md"

    def test_fixture_build_finds_seeded_typescript_definition(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo)

        definitions = query_graph(report.store_path, "definition", "makeValue")
        assert [node["id"] for node in definitions] == [
            "typescript:fixture-repo/web/values.ts#makeValue"
        ]
        assert definitions[0]["lang"] == "typescript"
        assert definitions[0]["span"] == [1, 3]
        imports = query_graph(
            report.store_path,
            "imports",
            "typescript:fixture-repo/web/seeded.ts",
        )
        assert [(edge["dst"], edge["pass_name"]) for edge in imports] == [
            ("'./values'", "parser-import")
        ]


class TestRepoGraphProvenance:
    def test_every_edge_records_resolution_pass_and_confidence(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        report = build_graph(repo)

        edges = query_graph(
            report.store_path,
            "neighbors",
            "file:fixture-repo/src/app.py",
        )
        assert edges
        assert all(edge["pass_name"] for edge in edges)
        assert all(0.0 <= edge["confidence"] <= 1.0 for edge in edges)
        assert all(
            edge["resolved"] in {"semantic", "syntactic", "declared"}
            for edge in edges
        )
        assert {edge["pass_name"] for edge in edges} == {"structure"}


class TestRepoGraphIdStability:
    def test_rebuild_keeps_the_same_path_keyed_ids(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        first = build_graph(repo, incremental=False)
        first_ids = query_graph(first.store_path, "definition", "greet")
        second = build_graph(repo, incremental=False)
        second_ids = query_graph(second.store_path, "definition", "greet")

        assert first_ids == second_ids
        assert first_ids[0]["id"] == "python:fixture-repo/src/app.py#greet"

    def test_changed_file_snapshot_diff_is_scoped_to_that_file(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        first = build_graph(repo, incremental=False)
        before = query_graph(first.store_path, "definition", "greet")
        (repo / "src" / "app.py").write_text(
            "def greet(name: str) -> str:\n    return f'Hi {name}'\n\n"
            "def added() -> None:\n    pass\n",
            encoding="utf-8",
        )
        second = build_graph(repo)
        after = query_graph(second.store_path, "definition", "greet")

        assert second.files_changed == ("src/app.py",)
        assert second.files_indexed == 1
        unchanged = query_graph(second.store_path, "definition", "make_greeting")
        assert [node["id"] for node in unchanged] == [
            "python:fixture-repo/src/service.py#make_greeting"
        ]
        assert before[0]["id"] == after[0]["id"]
        assert after[0]["span"] == [1, 2]
        assert [node["id"] for node in query_graph(second.store_path, "definition", "added")] == [
            "python:fixture-repo/src/app.py#added"
        ]

    def test_same_named_methods_use_distinct_qualified_ids(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        report = build_graph(repo)

        definitions = query_graph(report.store_path, "definition", "run")
        assert [node["id"] for node in definitions] == [
            "python:fixture-repo/src/workers.py#First.run",
            "python:fixture-repo/src/workers.py#Second.run",
        ]


class TestRepoGraphCliAndFallback:
    def test_graph_cli_build_and_query_emit_json(self, tmp_path: Path, capsys) -> None:
        from hermes_pipeline.cli import main

        repo = _fixture_repo(tmp_path)
        code = main(["graph", "build", "--repo", str(repo)])
        assert code == 0
        build_payload = json.loads(capsys.readouterr().out)
        assert build_payload["backend"] == "duckdb"
        assert build_payload["store"] == str(repo / ".hermes" / "graph" / "repo.duckdb")

        code = main(
            [
                "graph",
                "query",
                "--repo",
                str(repo),
                "definition",
                "greet",
            ]
        )
        assert code == 0
        query_payload = json.loads(capsys.readouterr().out)
        assert query_payload == [
            {
                "id": "python:fixture-repo/src/app.py#greet",
                "name": "greet",
                "type": "function",
                "service": "fixture-repo",
                "lang": "python",
                "file": "src/app.py",
                "span": [3, 4],
                "props": {"doc": "src/README.md"},
            }
        ]

    def test_missing_optional_dependencies_degrade_to_file_map(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = _fixture_repo(tmp_path)
        real_import = __import__

        def blocked_import(name, *args, **kwargs):
            if name in {"duckdb", "tree_sitter", "tree_sitter_python", "tree_sitter_typescript"}:
                raise ImportError(f"blocked optional dependency: {name}")
            return real_import(name, *args, **kwargs)

        with patch.object(
            sys.modules["hermes_pipeline.repo_graph.store"],
            "duckdb_available",
            return_value=False,
        ), patch.object(
            sys.modules["hermes_pipeline.repo_graph.extract"],
            "tier_a_available",
            return_value=False,
        ), patch("builtins.__import__", side_effect=blocked_import):
            report = build_graph(repo)
            assert report.backend == "sqlite"
            assert report.store_path.name == "repo.sqlite3"
            assert report.mode == "stdlib"
            assert report.files_indexed > 0
            definitions = query_graph(report.store_path, "definition", "greet")
            assert definitions == []
            imports = query_graph(
                report.store_path,
                "imports",
                "python:fixture-repo/src/app.py",
            )
            assert [(edge["dst"], edge["resolved"], edge["pass_name"]) for edge in imports] == [
                (".service", "syntactic", "stdlib-regex")
            ]
        assert not (repo / ".hermes" / "graph" / "repo.duckdb").exists()
