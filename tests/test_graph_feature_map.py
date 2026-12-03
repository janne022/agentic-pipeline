"""Declared features and the ``feature-map`` query (part of #420).

Small temp repos only, so these run with ``--noconftest``.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from agentic_pipeline.cli import main
from agentic_pipeline.graph_view import project_graph
from agentic_pipeline.impact import impact_closure
from agentic_pipeline.repo_graph import build_graph, query_graph
from agentic_pipeline.repo_graph.store import GraphStore

CART = """\
Feature: Cart

  Scenario: Add an item
    Given a cart
    Then it has 1 item

  Scenario: Remove an item
    Given a cart with 1 item
    Then it is empty
"""

DECISION = """\
---
key: cart-rules
status: accepted
scope: "src/cart"
decided_by: "@planner"
decided_at: 2026-01-01
supersedes: none
---

## Decision

Carts hold at most 50 items.

## Why

Because the measured alternative was worse.
"""


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def _manifest(repo: Path, body: str | None) -> None:
    target = repo / ".apipe" / "pipeline.yaml"
    if body is None:
        target.unlink(missing_ok=True)
    else:
        _write(target, "version: 1\n" + body)


def _repo(tmp_path: Path, manifest: str | None = None) -> Path:
    repo = tmp_path / "shop"
    _write(repo / "features" / "cart.feature", CART)
    _write(repo / "src" / "app.py", "def greet():\n    return 1\n")
    _write(repo / "src" / "cart" / "README.md", "# Cart\n\n## Decision\nKeep it simple.\n")
    _write(repo / "src" / "cart" / "cart.py", "def total():\n    return 0\n")
    _write(repo / "docs" / "decisions" / "cart-rules.md", DECISION)
    if manifest is not None:
        _manifest(repo, manifest)
    return repo


def _snapshot(report) -> dict:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        declared = store.connection.execute(
            "SELECT norm, name, paths_json FROM declared_features ORDER BY norm"
        ).fetchall()
        return {
            "nodes": store.all_nodes(),
            "edges": store.all_edges(),
            "declared": [list(r) for r in declared],
        }
    finally:
        store.close()


def _declared_nodes(report) -> list[dict]:
    return [n for n in _snapshot(report)["nodes"] if n["props"].get("resolved") == "declared"]


def _features(report) -> list[dict]:
    return [n for n in _snapshot(report)["nodes"] if n["type"] == "feature"]


def _fmap(report, value: str) -> dict:
    return query_graph(report.store_path, "feature-map", value)


def _assert_matches_full_rebuild(repo: Path, tmp_path: Path, incremental) -> None:
    """The incremental snapshot equals a full rebuild of a copy of the repo."""
    full_repo = tmp_path / "full" / repo.name
    shutil.copytree(repo, full_repo, ignore=shutil.ignore_patterns("graph"))
    full = build_graph(full_repo, incremental=False)
    a, b = _snapshot(incremental), _snapshot(full)
    assert a["declared"] == b["declared"]
    assert a["nodes"] == b["nodes"]
    assert a["edges"] == b["edges"]


# --------------------------------------------------------------------------
# Declared nodes
# --------------------------------------------------------------------------


class TestDeclaredNodes:
    def test_declared_feature_without_scenarios_is_a_node(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, "features:\n  - Checkout\n")
        report = build_graph(repo, incremental=False)

        (node,) = _declared_nodes(report)
        assert node["name"] == "Checkout"
        assert node["type"] == "feature"
        assert node["props"]["resolved"] == "declared"
        assert node["file"] == ".apipe/pipeline.yaml"
        assert node["span"] is None
        assert _fmap(report, "Checkout")["features"][0]["scenarios"] == []

    def test_declared_feature_matching_a_feature_file_adds_no_second_node(
        self, tmp_path: Path
    ) -> None:
        repo = _repo(tmp_path, "features:\n  - '  CART '\n")
        report = build_graph(repo, incremental=False)

        assert _declared_nodes(report) == []
        assert [n["name"] for n in _features(report)] == ["Cart"]

    def test_matching_declaration_paths_still_count_for_the_query(self, tmp_path: Path) -> None:
        repo = _repo(
            tmp_path, "features:\n  - name: cart\n    paths: [src/cart]\n"
        )
        report = build_graph(repo, incremental=False)

        (entry,) = _fmap(report, "Cart")["features"]
        assert entry["paths"] == ["src/cart"]
        assert [d["key"] for d in entry["decisions"]] == ["cart-rules"]

    @pytest.mark.parametrize(
        "manifest",
        [None, "features: [", "features: not-a-list\n", "gates: 3\nfeatures: [A]\n"],
    )
    def test_invalid_or_missing_manifest_gives_no_nodes_and_no_failure(
        self, tmp_path: Path, manifest: str | None
    ) -> None:
        repo = _repo(tmp_path)
        if manifest is not None:
            _write(repo / ".apipe" / "pipeline.yaml", manifest)
        report = build_graph(repo, incremental=False)

        assert _declared_nodes(report) == []

    def test_no_features_key_changes_nothing(self, tmp_path: Path) -> None:
        plain = build_graph(_repo(tmp_path / "a"), incremental=False)
        with_key = build_graph(_repo(tmp_path / "b", "gates: {}\n"), incremental=False)

        assert _snapshot(plain)["nodes"] == _snapshot(with_key)["nodes"]


# --------------------------------------------------------------------------
# Incremental builds
# --------------------------------------------------------------------------


class TestIncremental:
    def test_adding_renaming_and_removing_entries(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, "gates: {}\n")
        build_graph(repo, incremental=False)

        _manifest(repo, "features:\n  - Checkout\n")
        report = build_graph(repo)
        assert [n["name"] for n in _declared_nodes(report)] == ["Checkout"]
        _assert_matches_full_rebuild(repo, tmp_path / "1", report)

        _manifest(repo, "features:\n  - Payment\n")
        report = build_graph(repo)
        assert [n["name"] for n in _declared_nodes(report)] == ["Payment"]
        _assert_matches_full_rebuild(repo, tmp_path / "2", report)

        _manifest(repo, "features:\n  - name: Payment\n    paths: [src]\n")
        report = build_graph(repo)
        assert _declared_nodes(report)[0]["props"]["paths"] == ["src"]
        _assert_matches_full_rebuild(repo, tmp_path / "3", report)

        _manifest(repo, "gates: {}\n")
        report = build_graph(repo)
        assert _declared_nodes(report) == []
        _assert_matches_full_rebuild(repo, tmp_path / "4", report)

    def test_adding_and_deleting_the_matching_feature_file(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, "features:\n  - Payment\n")
        report = build_graph(repo, incremental=False)
        assert [n["name"] for n in _declared_nodes(report)] == ["Payment"]

        _write(repo / "features" / "pay.feature", "Feature: payment\n\n  Scenario: Pay\n    Given x\n")
        report = build_graph(repo)
        assert _declared_nodes(report) == []
        assert [n["name"] for n in _features(report)] == ["Cart", "payment"]
        _assert_matches_full_rebuild(repo, tmp_path / "1", report)

        (repo / "features" / "pay.feature").unlink()
        report = build_graph(repo)
        assert [n["name"] for n in _declared_nodes(report)] == ["Payment"]
        _assert_matches_full_rebuild(repo, tmp_path / "2", report)

    def test_renaming_the_feature_in_the_file_brings_the_node_back(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, "features:\n  - Cart\n")
        assert _declared_nodes(build_graph(repo, incremental=False)) == []

        _write(repo / "features" / "cart.feature", CART.replace("Feature: Cart", "Feature: Basket"))
        report = build_graph(repo)
        assert [n["name"] for n in _declared_nodes(report)] == ["Cart"]
        _assert_matches_full_rebuild(repo, tmp_path / "1", report)

    def test_an_unrelated_change_leaves_the_nodes(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, "features:\n  - Checkout\n")
        before = _snapshot(build_graph(repo, incremental=False))

        report = build_graph(repo)
        assert report.files_changed == ()
        assert _snapshot(report) == before

        _write(repo / "src" / "app.py", "def greet():\n    return 2\n")
        report = build_graph(repo)
        assert report.files_changed == ("src/app.py",)
        assert _declared_nodes(report) == [
            n for n in before["nodes"] if n["props"].get("resolved") == "declared"
        ]
        _assert_matches_full_rebuild(repo, tmp_path / "1", report)


# --------------------------------------------------------------------------
# Query
# --------------------------------------------------------------------------


class TestFeatureMap:
    def test_scenarios_docs_and_decisions(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, "features:\n  - name: Cart\n    paths: [src/cart]\n")
        report = build_graph(repo, incremental=False)

        result = _fmap(report, "Cart")

        assert result["match"] == "exact"
        (entry,) = result["features"]
        assert entry["feature"]["file"] == "features/cart.feature"
        assert [(s["name"], s["span"]) for s in entry["scenarios"]] == [
            ("Add an item", [3, 5]),
            ("Remove an item", [7, 9]),
        ]
        assert entry["scenarios"][0]["edge"]["pass_name"] == "gherkin"
        assert [d["path"] for d in entry["documents"]] == ["src/cart/README.md"]
        assert entry["documents"][0]["via"] == ["src/cart"]
        (decision,) = entry["decisions"]
        assert decision["key"] == "cart-rules"
        assert decision["path"] == "docs/decisions/cart-rules.md"
        assert decision["via"] == ["src/cart"]
        assert result["code"]["linked"] is False
        assert "#421" in result["code"]["reason"]
        assert result["candidates"] == []
        assert result["omitted"] == {"rows": 0, "bytes": 0}

    def test_the_cli_prints_the_result(self, tmp_path: Path, capsys) -> None:
        repo = _repo(tmp_path, "features:\n  - Cart\n")
        build_graph(repo, incremental=False)

        code = main(["graph", "query", "--repo", str(repo), "feature-map", "Cart"])

        assert code == 0
        printed = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert printed["features"][0]["feature"]["name"] == "Cart"

    def test_a_large_fixture_stays_within_the_bound_and_reports_omissions(
        self, tmp_path: Path
    ) -> None:
        repo = _repo(tmp_path)
        many = "Feature: Big\n" + "".join(
            f"\n  Scenario: Scenario number {i}\n    Given step {i}\n" for i in range(600)
        )
        _write(repo / "features" / "big.feature", many)
        report = build_graph(repo, incremental=False)

        result = _fmap(report, "Big")

        size = len(json.dumps(result, sort_keys=True).encode("utf-8"))
        assert size <= 16 * 1024
        kept = result["features"][0]["scenarios"]
        assert 0 < len(kept) < 600
        assert result["omitted"]["rows"] == 600 - len(kept)
        assert result["omitted"]["by_list"] == {"scenarios": 600 - len(kept)}
        assert result["omitted"]["bytes"] > 0
        # whole rows, in file order
        assert [s["name"] for s in kept] == [f"Scenario number {i}" for i in range(len(kept))]

    def test_no_match_is_an_empty_result(self, tmp_path: Path) -> None:
        report = build_graph(_repo(tmp_path, "features:\n  - Cart\n"), incremental=False)

        result = _fmap(report, "zzzzzz")

        assert result["features"] == []
        assert result["candidates"] == []
        assert result["match"] == "none"
        assert result["code"]["linked"] is False

    def test_an_empty_snapshot_name_is_an_empty_result(self, tmp_path: Path) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        assert _fmap(report, "")["features"] == []


class TestLookup:
    def _report(self, tmp_path: Path):
        repo = _repo(tmp_path, "features:\n  - Checkout\n")
        _write(repo / "features" / "other.feature", "Feature: Shipping options\n\n  Scenario: S\n    Given x\n")
        return build_graph(repo, incremental=False)

    def test_exact_name(self, tmp_path: Path) -> None:
        result = _fmap(self._report(tmp_path), "Shipping options")
        assert (result["match"], len(result["features"])) == ("exact", 1)

    def test_node_id(self, tmp_path: Path) -> None:
        report = self._report(tmp_path)
        node_id = next(n["id"] for n in _features(report) if n["name"] == "Cart")

        result = _fmap(report, node_id)

        assert result["match"] == "exact"
        assert result["features"][0]["feature"]["id"] == node_id

    def test_declared_node_id(self, tmp_path: Path) -> None:
        report = self._report(tmp_path)
        (node,) = _declared_nodes(report)

        assert _fmap(report, node["id"])["features"][0]["feature"]["id"] == node["id"]

    def test_different_case_and_spacing(self, tmp_path: Path) -> None:
        result = _fmap(self._report(tmp_path), "  SHIPPING   Options ")
        assert result["match"] == "normalised"
        assert result["features"][0]["feature"]["name"] == "Shipping options"

    def test_a_typo_gives_candidates_only(self, tmp_path: Path) -> None:
        result = _fmap(self._report(tmp_path), "Shiping optons")

        assert result["features"] == []
        assert result["match"] == "none"
        assert [c["name"] for c in result["candidates"]][0] == "Shipping options"
        assert 0.6 <= result["candidates"][0]["score"] <= 1

    def test_candidates_are_ordered_and_limited(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        for i in range(9):
            _write(repo / "features" / f"f{i}.feature", f"Feature: Order item {i}\n\n  Scenario: s\n    Given x\n")
        report = build_graph(repo, incremental=False)

        first = _fmap(report, "Order itm")["candidates"]

        assert len(first) == 5
        assert first == _fmap(report, "Order itm")["candidates"]
        keys = [(-c["score"], c["name"]) for c in first]
        assert keys == sorted(keys)

    def test_two_files_with_one_name(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path)
        _write(repo / "more" / "cart.feature", "Feature: Cart\n\n  Scenario: Other\n    Given x\n")
        report = build_graph(repo, incremental=False)

        result = _fmap(report, "Cart")

        assert sorted(e["feature"]["file"] for e in result["features"]) == [
            "features/cart.feature", "more/cart.feature",
        ]
        assert sorted(len(e["scenarios"]) for e in result["features"]) == [1, 2]


# --------------------------------------------------------------------------
# Downstream
# --------------------------------------------------------------------------


def _git_commit_all(repo: Path) -> None:
    if not (repo / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "c"],
        cwd=repo, check=True,
    )


class TestDownstreamUnchanged:
    def _pair(self, tmp_path: Path) -> tuple[Path, Path]:
        plain = tmp_path / "plain" / "app"
        declared = tmp_path / "decl" / "app"
        for repo in (plain, declared):
            _write(repo / "src" / "a.py", "from .b import helper\n\ndef run():\n    return helper()\n")
            _write(repo / "src" / "b.py", "def helper():\n    return 1\n")
            _write(repo / "README.md", "Readme.\n")
            _git_commit_all(repo)
            _write(repo / "docs" / "notes.md", "Isolated notes.\n")
            _git_commit_all(repo)
        _manifest(declared, "features:\n  - name: Checkout\n    paths: [src, docs]\n  - Payment\n")
        _git_commit_all(declared)
        return plain, declared

    def test_orphans_impact_and_view_are_unchanged(self, tmp_path: Path) -> None:
        plain, declared = self._pair(tmp_path)
        rp = build_graph(plain, incremental=False)
        rd = build_graph(declared, incremental=False)
        assert len(_declared_nodes(rd)) == 2

        orphans = lambda r: [row["path"] for row in query_graph(r.store_path, "orphans", "")]  # noqa: E731
        before = orphans(rp)
        assert before
        # The manifest itself is a new tracked file; only code paths are compared.
        assert [p for p in orphans(rd) if not p.startswith(".apipe/")] == before
        assert impact_closure(declared, ["src/b.py"]) == impact_closure(plain, ["src/b.py"])

        symbols = lambda v: sorted(n["id"] for n in v["nodes"] if n.get("kind") == "symbol")  # noqa: E731
        assert symbols(project_graph(declared)) == symbols(project_graph(plain))
