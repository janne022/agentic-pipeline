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
        assert result["code"]["linked"] is True
        assert result["code"]["step_definitions"] == 0
        assert "no step definition" in result["code"]["note"]
        assert "static trace" in result["code"]["caveat"]
        assert entry["code"] == []
        assert all(s["step_definitions"] == s["unmatched"] == [] for s in entry["scenarios"])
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
        assert result["code"]["linked"] is True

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
# The byte bound holds for the whole result
# --------------------------------------------------------------------------

BOUND = 16 * 1024


def _cli(repo: Path, capsys, value: str) -> tuple[dict, int]:
    """The result as the CLI prints it, and the size of that output in bytes."""
    capsys.readouterr()
    code = main(["graph", "query", "--repo", str(repo), "feature-map", value])
    out = capsys.readouterr().out.strip()
    assert code == 0
    return json.loads(out.splitlines()[-1]), len(out.splitlines()[-1].encode("utf-8"))


def _feature_file(name: str, scenarios: int = 1, scenario_name: str = "S") -> str:
    body = "".join(
        f"\n  Scenario: {scenario_name}{i}\n    Given x\n" for i in range(scenarios)
    )
    return f"Feature: {name}\n{body}"


class TestWholeResultBound:
    def test_many_long_paths_are_returned_once_and_cut(self, tmp_path: Path, capsys) -> None:
        paths = [f"src/{'p' * 190}{i:03d}" for i in range(300)]
        manifest = "features:\n  - name: Big\n    paths:\n" + "".join(
            f"      - {p}\n" for p in paths
        )
        repo = _repo(tmp_path, manifest)
        build_graph(repo, incremental=False)

        result, size = _cli(repo, capsys, "Big")

        assert size <= BOUND
        (entry,) = result["features"]
        assert "paths" not in entry["feature"]["props"]
        assert 0 < len(entry["paths"]) < 300
        assert entry["paths"] == paths[: len(entry["paths"])]
        assert result["omitted"]["by_list"]["paths"] == 300 - len(entry["paths"])
        assert result["omitted"]["rows"] >= 300 - len(entry["paths"])

    def test_a_small_result_keeps_paths_once(self, tmp_path: Path, capsys) -> None:
        repo = _repo(tmp_path, "features:\n  - name: Pay\n    paths: [src/cart]\n")
        build_graph(repo, incremental=False)

        result, _ = _cli(repo, capsys, "Pay")

        (entry,) = result["features"]
        assert entry["paths"] == ["src/cart"]
        assert "paths" not in entry["feature"]["props"]
        assert result["omitted"] == {"rows": 0, "bytes": 0}

    @pytest.mark.parametrize("name", ["n" * 60_000, "å" * 20_000, "\U0001f600" * 5_000])
    def test_a_long_unmatched_name_argument(self, tmp_path: Path, capsys, name: str) -> None:
        repo = _repo(tmp_path, "features:\n  - Cart\n")
        build_graph(repo, incremental=False)

        result, size = _cli(repo, capsys, name)

        assert size <= BOUND
        assert result["features"] == []
        assert result["query"] != name
        assert "shortened" in result["query"]
        assert result["omitted"]["strings_shortened"] >= 1
        assert result["omitted"]["bytes"] > 0

    def test_a_long_name_argument_that_matches_a_long_feature(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = _repo(tmp_path)
        name = "å" * 20_000
        _write(repo / "features" / "long.feature", _feature_file(name, 3))
        build_graph(repo, incremental=False)

        result, size = _cli(repo, capsys, name)

        assert size <= BOUND
        # the id would have to be shortened to fit, so the row is left out
        assert result["features"] == []
        assert result["omitted"]["rows"] >= 1

    def test_long_names_in_feature_files(self, tmp_path: Path, capsys) -> None:
        repo = _repo(tmp_path)
        _write(
            repo / "features" / "long.feature",
            _feature_file("Long", 4, scenario_name="w" * 30_000),
        )
        _write(repo / "features" / "ok.feature", _feature_file("Long", 2))
        build_graph(repo, incremental=False)

        result, size = _cli(repo, capsys, "Long")

        assert size <= BOUND
        files = {e["feature"]["file"]: e for e in result["features"]}
        # scenarios with an over-long id are left out and counted, never cut
        assert [s["name"] for s in files["features/ok.feature"]["scenarios"]] == ["S0", "S1"]
        assert files["features/long.feature"]["scenarios"] == []
        assert result["omitted"]["by_list"]["scenarios"] == 4
        for entry in result["features"]:
            for s in entry["scenarios"]:
                assert len(s["id"]) < 1000

    def test_a_long_feature_name_is_left_out_not_cut(self, tmp_path: Path, capsys) -> None:
        repo = _repo(tmp_path)
        _write(repo / "features" / "long.feature", _feature_file("L" * 30_000, 1))
        build_graph(repo, incremental=False)

        result, size = _cli(repo, capsys, "L" * 30_000)

        assert size <= BOUND
        assert result["features"] == []
        assert result["omitted"]["rows"] >= 1

    def test_many_files_sharing_one_name(self, tmp_path: Path, capsys) -> None:
        repo = _repo(tmp_path)
        for i in range(120):
            _write(
                repo / "features" / f"dir{i}" / f"{'f' * 60}{i}.feature",
                _feature_file("Shared", 5, scenario_name="a scenario with some words "),
            )
        build_graph(repo, incremental=False)

        result, size = _cli(repo, capsys, "Shared")

        assert size <= BOUND
        assert 0 < len(result["features"]) < 120
        assert result["omitted"]["rows"] > 0
        assert result["omitted"]["by_list"]["features"] == 120 - len(result["features"])

    def test_one_oversize_decision_does_not_hide_the_smaller_ones(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = _repo(tmp_path, "features:\n  - name: Cart\n    paths: [src/cart]\n")
        big = DECISION.replace("cart-rules", "big-rule").replace(
            "Carts hold at most 50 items.", "Words. " * 5000
        )
        _write(repo / "docs" / "decisions" / "a-big-rule.md", big)
        build_graph(repo, incremental=False)

        result, size = _cli(repo, capsys, "Cart")

        assert size <= BOUND
        (entry,) = result["features"]
        assert [d["key"] for d in entry["decisions"]] == ["cart-rules"]
        assert result["omitted"]["by_list"] == {"decisions": 1}

    def test_a_declared_name_of_120kb_does_not_fail_the_build(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, f"features:\n  - {'x' * 120_000}\n  - Fine\n")

        report = build_graph(repo, incremental=False)

        # the manifest is invalid, so it gives no declared nodes
        assert _declared_nodes(report) == []

    def test_a_declared_path_of_120kb_does_not_fail_the_build(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, f"features:\n  - name: Fine\n    paths: ['{'y' * 120_000}']\n")

        report = build_graph(repo, incremental=False)

        assert [n["name"] for n in _declared_nodes(report)] == ["Fine"]
        result = _fmap(report, "Fine")
        assert len(json.dumps(result, sort_keys=True).encode("utf-8")) <= BOUND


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


# --------------------------------------------------------------------------
# Values that must not fail a build or a query (#420 review)
# --------------------------------------------------------------------------


class TestHostileValues:
    @pytest.mark.parametrize("name", ["\ud800b", "\ud83d\ude00"])
    def test_a_surrogate_in_the_declared_set_never_fails_the_build(
        self, tmp_path: Path, name: str, caplog
    ) -> None:
        # Not reachable through the validator any more; the store must hold anyway.
        from agentic_pipeline.repo_graph import extract as extract_mod

        repo = _repo(tmp_path, "features:\n  - Checkout\n")
        build_graph(repo, incremental=False)
        real = extract_mod._declared_pass

        def bad(*args, **kwargs):
            declared, nodes = real(*args, **kwargs)
            node = nodes[0]
            return (
                ((name.casefold(), name, ()),),
                (type(node)(
                    f"manifest:x#{name}", name, node.type, node.service, node.lang,
                    node.file, None, None, node.props,
                ),),
            )

        extract_mod._declared_pass = bad
        try:
            _write(repo / "src" / "new.py", "def n():\n    return 1\n")
            report = build_graph(repo)
        finally:
            extract_mod._declared_pass = real

        snap = _snapshot(report)
        assert snap["declared"] == []
        assert not [n for n in snap["nodes"] if n["props"].get("resolved") == "declared"]
        assert any(n["file"] == "src/new.py" for n in snap["nodes"])  # the rest is stored
        again = build_graph(repo)  # the next build derives them again
        assert [n["name"] for n in _declared_nodes(again)] == ["Checkout"]

    @pytest.mark.parametrize("body", [
        'features: ["@uD800b"]\n',
        'features: ["@uD83D@uDE00"]\n',
        'features: [{name: Ok, paths: ["src/@uD800"]}]\n',
    ])
    def test_an_invalid_manifest_value_gives_no_declared_nodes(
        self, tmp_path: Path, body: str
    ) -> None:
        repo = _repo(tmp_path, body.replace("@", chr(92)))
        report = build_graph(repo, incremental=False)
        assert _declared_nodes(report) == []
        assert _features(report)  # the .feature file is still indexed

    @pytest.mark.parametrize("body", [
        'features: ["a@uFFFEb", "c@uFFFFd", "e@u2028f", "g@u0085h"]\n',
        "features: [2024-01-01]\n",
        "features: [true, 1.5, null]\n",
        "features:\n  - &a Alpha\n  - *a\n",
        "features:\n  - name: A\n    name: B\n",
        'features:\n  - name: A\n    paths: ["src/a@0b"]\n',
        "features:\n" + "".join(f"  - F{i}\n" for i in range(3000)),
        'features:\n  - name: A\n    paths: ["' + "a/" * 2500 + 'b"]\n',
    ])
    def test_odd_manifests_build_and_query_to_valid_json(
        self, tmp_path: Path, capsys, body: str
    ) -> None:
        repo = _repo(tmp_path, body.replace("@", chr(92)))
        build_graph(repo, incremental=False)
        _write(repo / "src" / "more.py", "def m():\n    return 2\n")
        build_graph(repo)
        result, _ = _cli(repo, capsys, "Cart")
        assert result["features"]

    @pytest.mark.parametrize("value", ["\ud800", "x\udc80y"])
    def test_a_surrogate_in_the_name_argument_prints_valid_json(
        self, tmp_path: Path, capsys, value: str
    ) -> None:
        repo = _repo(tmp_path, "features:\n  - Cart\n")
        build_graph(repo, incremental=False)
        capsys.readouterr()
        code = main(["graph", "query", "--repo", str(repo), "feature-map", value])
        out = capsys.readouterr().out
        assert code == 0
        out.encode("utf-8")
        shown = json.loads(out)["query"]
        assert shown == value.encode("utf-8", "backslashreplace").decode("utf-8")
        assert chr(92) + "u" in shown

    def test_shortened_strings_count_only_in_rows_that_are_kept(self) -> None:
        from agentic_pipeline.repo_graph.featuremap import bound_result

        def scenario(i: int) -> dict:
            return {"id": f"s{i}", "name": "n" * 2000, "file": "f", "span": [1, 1], "tags": [],
                    "edge": {}}

        entry = {
            "feature": {"id": "f1", "name": "Short", "props": {}},
            "paths": [], "documents": [], "decisions": [],
            "scenarios": [scenario(i) for i in range(40)],
        }
        result = {"query": "q", "match": "exact", "features": [entry], "candidates": [],
                  "code": {}, "caveat": ""}
        out = bound_result(result, 4096)
        kept = out["features"][0]["scenarios"]
        assert 0 < len(kept) < 40
        assert out["omitted"]["by_list"]["scenarios"] == 40 - len(kept)
        assert out["omitted"]["strings_shortened"] == len(kept)


STEPS = (
    "from pytest_bdd import given\n\n\n"
    '@given("another step")\n'
    "def another():\n"
    "    pass\n"
)


@pytest.mark.parametrize("backend", ["duckdb", "sqlite"])
class TestLargeFeature:
    def test_ten_thousand_scenarios_are_cut_and_answered_fast(
        self, tmp_path: Path, backend: str, monkeypatch
    ) -> None:
        import time

        from agentic_pipeline.repo_graph import store as storage

        if backend == "sqlite":
            monkeypatch.setattr(storage, "duckdb_available", lambda: False)
        else:
            pytest.importorskip("duckdb")
        repo = _repo(tmp_path)
        many = "Feature: Huge\n" + "".join(
            f"\n  Scenario: Scenario number {i}\n    Given step {i}\n" for i in range(10_000)
        )
        _write(repo / "features" / "huge.feature", many)
        report = build_graph(repo, incremental=False)

        started = time.perf_counter()
        result = _fmap(report, "Huge")
        elapsed = time.perf_counter() - started

        # the query alone (the build above is not timed)
        assert elapsed < 2, elapsed
        assert len(json.dumps(result, sort_keys=True).encode("utf-8")) <= 16 * 1024
        entry = result["features"][0]
        limits = entry["limits"]
        assert limits["scenarios"] == {"total": 10_000, "loaded": 1000}
        assert "step_results" not in limits  # 1000 scenarios, one unmatched step each
        shown = entry["scenarios"]
        assert 0 < len(shown) <= 1000
        # the first scenarios of the file, whole rows in file order
        assert [s["name"] for s in shown] == [f"Scenario number {i}" for i in range(len(shown))]
        assert result["omitted"]["by_list"]["scenarios"] == 1000 - len(shown)

    def test_a_small_feature_has_no_limits(self, tmp_path: Path, backend: str, monkeypatch) -> None:
        from agentic_pipeline.repo_graph import store as storage

        if backend == "sqlite":
            monkeypatch.setattr(storage, "duckdb_available", lambda: False)
        else:
            pytest.importorskip("duckdb")
        report = build_graph(_repo(tmp_path), incremental=False)
        assert "limits" not in _fmap(report, "Cart")["features"][0]

    def test_step_rows_are_cut_and_the_cut_is_stated(
        self, tmp_path: Path, backend: str, monkeypatch
    ) -> None:
        from agentic_pipeline.repo_graph import store as storage

        if backend == "sqlite":
            monkeypatch.setattr(storage, "duckdb_available", lambda: False)
        else:
            pytest.importorskip("duckdb")
        repo = _repo(tmp_path)
        _write(repo / "tests" / "steps.py", STEPS)
        steps = "".join(f"    Given step {j}\n" for j in range(6))
        many = "Feature: Wide\n" + "".join(
            f"\n  Scenario: Scenario number {i}\n{steps}" for i in range(1200)
        )
        _write(repo / "features" / "wide.feature", many)
        report = build_graph(repo, incremental=False)

        limits = _fmap(report, "Wide")["features"][0]["limits"]

        assert limits["scenarios"] == {"total": 1200, "loaded": 1000}
        assert limits["step_results"] == {"total": 6000, "loaded": 5000}
