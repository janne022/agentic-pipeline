"""Behavior tests for the lightweight repository graph."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from agentic_pipeline.repo_graph import build_graph, query_graph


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
        assert report.store_path == repo / ".apipe" / "graph" / "repo.duckdb"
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
        # The structural edges of a file node are all produced by the structure
        # pass. Other passes may hang edges off it (card t_52d5b97c adds
        # DOCUMENTED_BY), so this asserts about the structure subset rather
        # than about the whole neighbourhood.
        structural = [edge for edge in edges if edge["type"] == "CONTAINS"]
        assert structural
        assert {edge["pass_name"] for edge in structural} == {"structure"}

    def test_parser_edges_record_their_pass_and_confidence(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        report = build_graph(repo)

        edges = query_graph(
            report.store_path,
            "neighbors",
            "python:fixture-repo/src/app.py",
        )
        call_edges = [edge for edge in edges if edge["type"] == "CALLS"]
        import_edges = [edge for edge in edges if edge["type"] == "DEPENDS_ON"]

        assert call_edges
        assert import_edges
        assert all(edge["pass_name"] == "parser-call" for edge in call_edges)
        assert all(0.5 < edge["confidence"] <= 1.0 for edge in call_edges)
        assert all(edge["pass_name"] == "parser-import" for edge in import_edges)
        assert all(0.5 < edge["confidence"] <= 1.0 for edge in import_edges)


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

    def test_changed_file_replacement_removes_old_nodes_and_edges(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        first = build_graph(repo, incremental=False)
        (repo / "src" / "app.py").write_text(
            "def replacement(name: str) -> str:\n    return name\n",
            encoding="utf-8",
        )

        second = build_graph(repo)

        assert second.files_changed == ("src/app.py",)
        assert query_graph(second.store_path, "definition", "greet") == []
        assert [node["id"] for node in query_graph(
            second.store_path, "definition", "replacement"
        )] == ["python:fixture-repo/src/app.py#replacement"]
        neighbors = query_graph(second.store_path, "neighbors", "file:fixture-repo/src/app.py")
        edge_keys = [
            (edge["src"], edge["dst"], edge["type"], edge["pass_name"], tuple(edge["span"] or ()))
            for edge in neighbors
        ]
        assert len(edge_keys) == len(set(edge_keys))

    def test_changed_file_append_replaces_its_partition_without_duplicates(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        build_graph(repo, incremental=False)
        (repo / "src" / "app.py").write_text(
            (repo / "src" / "app.py").read_text(encoding="utf-8")
            + "\ndef appended() -> None:\n    pass\n",
            encoding="utf-8",
        )

        second = build_graph(repo)

        assert second.files_changed == ("src/app.py",)
        assert query_graph(second.store_path, "definition", "greet")
        assert [node["id"] for node in query_graph(
            second.store_path, "definition", "appended"
        )] == ["python:fixture-repo/src/app.py#appended"]
        neighbors = query_graph(second.store_path, "neighbors", "file:fixture-repo/src/app.py")
        assert len(neighbors) == len({(edge["src"], edge["dst"], edge["type"], edge["pass_name"]) for edge in neighbors})

    def test_empty_changed_file_removes_old_symbols_but_keeps_file(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        build_graph(repo, incremental=False)
        (repo / "src" / "app.py").write_text("", encoding="utf-8")

        second = build_graph(repo)

        assert second.files_changed == ("src/app.py",)
        assert query_graph(second.store_path, "definition", "greet") == []
        assert query_graph(second.store_path, "definition", "added") == []
        assert query_graph(second.store_path, "neighbors", "file:fixture-repo/src/app.py")

    def test_deleted_file_is_reported_and_removed_from_snapshot(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        build_graph(repo, incremental=False)
        (repo / "src" / "service.py").unlink()

        second = build_graph(repo)

        assert second.files_removed == ("src/service.py",)
        assert query_graph(second.store_path, "definition", "make_greeting") == []
        assert query_graph(second.store_path, "neighbors", "python:fixture-repo/src/service.py") == []
        assert query_graph(second.store_path, "definition", "greet")

    def test_typescript_overload_signatures_have_distinct_stable_ids(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        _write(
            repo / "web" / "overload.ts",
            "export class Over {\n"
            "  pick(value: string): string;\n"
            "  pick(value: number): number;\n"
            "  pick(value: unknown): unknown { return value; }\n"
            "}\n",
        )

        first = build_graph(repo, incremental=False)
        first_ids = [node["id"] for node in query_graph(first.store_path, "definition", "pick")]
        second = build_graph(repo, incremental=False)
        second_ids = [node["id"] for node in query_graph(second.store_path, "definition", "pick")]

        assert len(first_ids) == 3
        assert len(set(first_ids)) == 3
        assert first_ids == second_ids

    def test_references_resolve_bare_names_and_stable_definition_ids(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        report = build_graph(repo)
        definition = query_graph(report.store_path, "definition", "greet")[0]
        bare = query_graph(report.store_path, "references", "greet")
        stable = query_graph(report.store_path, "references", definition["id"])

        assert bare
        assert [(edge["src"], edge["dst"], edge["type"]) for edge in stable] == [
            (edge["src"], edge["dst"], edge["type"]) for edge in bare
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
        from agentic_pipeline.cli import main

        repo = _fixture_repo(tmp_path)
        code = main(["graph", "build", "--repo", str(repo)])
        assert code == 0
        build_payload = json.loads(capsys.readouterr().out)
        assert build_payload["backend"] == "duckdb"
        assert build_payload["store"] == str(repo / ".apipe" / "graph" / "repo.duckdb")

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

        code = main(
            [
                "graph",
                "query",
                "--repo",
                str(repo),
                "references",
                "python:fixture-repo/src/app.py#greet",
            ]
        )
        assert code == 0
        assert json.loads(capsys.readouterr().out)

    def test_file_map_fallback_keeps_sqlite_queryable_after_optional_parser_loss(
        self, tmp_path: Path, capsys
    ) -> None:
        from agentic_pipeline.cli import main

        repo = _fixture_repo(tmp_path)
        service_module = sys.modules["agentic_pipeline.repo_graph.service"]
        extract_module = sys.modules["agentic_pipeline.repo_graph.extract"]
        store_module = sys.modules["agentic_pipeline.repo_graph.store"]
        with patch.object(service_module.extraction, "tier_a_available", return_value=False), patch.object(
            store_module, "duckdb_available", return_value=False
        ):
            assert main(["graph", "build", "--repo", str(repo)]) == 0
        build_payload = json.loads(capsys.readouterr().out)
        assert build_payload["backend"] == "sqlite"
        assert build_payload["mode"] == "stdlib"
        assert build_payload["store"].endswith("repo.sqlite3")

        # Query after the patched build as well: the CLI must select the actual
        # backend rather than assuming that an optional dependency returned.
        assert main(["graph", "query", "--repo", str(repo), "imports", "python:fixture-repo/src/app.py"]) == 0
        assert json.loads(capsys.readouterr().out)

    def test_normal_snapshot_then_parser_loss_uses_separate_fallback_snapshot(
        self, tmp_path: Path, capsys
    ) -> None:
        from agentic_pipeline.cli import main

        repo = _fixture_repo(tmp_path)
        normal = build_graph(repo, incremental=False)
        assert normal.backend == "duckdb"
        assert normal.mode == "tier-a"
        graph_dir = repo / ".apipe" / "graph"
        assert (graph_dir / "repo.duckdb.state.json").is_file()

        with patch.object(
            sys.modules["agentic_pipeline.repo_graph.extract"],
            "tier_a_available",
            return_value=False,
        ):
            fallback = build_graph(repo)

        assert fallback.backend == "sqlite"
        assert fallback.mode == "stdlib"
        assert fallback.files_indexed > 0
        assert query_graph(fallback.store_path, "definition", "greet") == []
        imports = query_graph(
            fallback.store_path,
            "imports",
            "python:fixture-repo/src/app.py",
        )
        assert [(edge["dst"], edge["pass_name"]) for edge in imports] == [
            (".service", "stdlib-regex")
        ]

        # A CLI query must follow the active fallback, not the older DuckDB file.
        assert main(
            [
                "graph",
                "query",
                "--repo",
                str(repo),
                "imports",
                "python:fixture-repo/src/app.py",
            ]
        ) == 0
        cli_imports = json.loads(capsys.readouterr().out)
        assert [(edge["dst"], edge["pass_name"]) for edge in cli_imports] == [
            (".service", "stdlib-regex")
        ]
        state_files = list((repo / ".apipe" / "graph").glob("*state*.json"))
        assert len(state_files) >= 2

    def test_all_optional_dependencies_missing_after_snapshot_is_queryable(
        self, tmp_path: Path, capsys
    ) -> None:
        from agentic_pipeline.cli import main

        repo = _fixture_repo(tmp_path)
        normal = build_graph(repo, incremental=False)
        assert normal.backend == "duckdb"
        graph_dir = repo / ".apipe" / "graph"
        assert (graph_dir / "repo.duckdb.state.json").is_file()
        real_import = __import__

        def blocked_import(name, *args, **kwargs):
            if name in {"duckdb", "tree_sitter", "tree_sitter_python", "tree_sitter_typescript"}:
                raise ImportError(f"blocked optional dependency: {name}")
            return real_import(name, *args, **kwargs)

        with patch.object(
            sys.modules["agentic_pipeline.repo_graph.store"],
            "duckdb_available",
            return_value=False,
        ), patch.object(
            sys.modules["agentic_pipeline.repo_graph.extract"],
            "tier_a_available",
            return_value=False,
        ), patch("builtins.__import__", side_effect=blocked_import):
            fallback = build_graph(repo)
            assert fallback.backend == "sqlite"
            assert fallback.store_path.name == "repo.sqlite3"
            assert fallback.mode == "stdlib"
            assert fallback.files_indexed > 0
            assert fallback.store_path.is_file()
            assert main(
                [
                    "graph",
                    "query",
                    "--repo",
                    str(repo),
                    "definition",
                    "greet",
                ]
            ) == 0
            assert json.loads(capsys.readouterr().out) == []
        assert (graph_dir / "repo.duckdb").is_file()
        assert (graph_dir / "repo.sqlite3").is_file()
