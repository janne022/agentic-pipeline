"""Feature and scenario nodes from ``.feature`` files (part of #420).

Small temp repos only, so these run with ``--noconftest`` (no session graph
build of this repository is needed).
"""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from agentic_pipeline.graph_view import project_graph
from agentic_pipeline.impact import impact_closure
from agentic_pipeline.repo_graph import build_graph, extract, query_graph
from agentic_pipeline.repo_graph.gherkin import (
    GherkinError,
    parse_feature,
    parse_feature_bytes,
)
from agentic_pipeline.repo_graph.store import GraphStore

REPO_ROOT = Path(__file__).resolve().parents[1]

CART = """\
@shop @required
Feature: Cart
  As a shopper
  I want a cart

  Background:
    Given an empty cart

  @fast
  Scenario: Add an item
    When I add "apple"
    Then the cart has 1 item

  Scenario: Remove an item
    Given a cart with "apple"
    When I remove "apple"
    Then the cart is empty
"""

PAY = """\
Feature: Payment

  Scenario: Pay
    Given a cart
    Then I can pay
"""


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def _nodes(report) -> list[dict]:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        return store.all_nodes()
    finally:
        store.close()


def _edges(report) -> list[dict]:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        return store.all_edges()
    finally:
        store.close()


def _feature_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "shop"
    _write(repo / "features" / "cart.feature", CART)
    _write(repo / "features" / "pay.feature", PAY)
    _write(repo / "src" / "app.py", "def greet():\n    return 1\n")
    return repo


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------


class TestParser:
    def test_feature_and_scenarios_with_spans_tags_and_steps(self) -> None:
        feature = parse_feature(CART)

        assert feature.name == "Cart"
        assert feature.tags == ("@shop", "@required")
        assert (feature.start, feature.end) == (2, 17)
        assert [s.name for s in feature.scenarios] == ["Add an item", "Remove an item"]
        add, remove = feature.scenarios
        assert (add.keyword, add.tags, add.start, add.end) == ("Scenario", ("@fast",), 10, 12)
        assert (remove.start, remove.end) == (14, 17)
        assert [(s.keyword, s.text, s.line) for s in add.steps] == [
            ("When", 'I add "apple"', 11),
            ("Then", "the cart has 1 item", 12),
        ]
        assert [s.text for s in feature.background] == ["an empty cart"]

    def test_scenario_keyword_variants(self) -> None:
        text = (
            "Feature: K\n"
            "  Example: one\n    Given x\n"
            "  Scenario Outline: two\n    Given <a>\n"
            "    Examples:\n      | a |\n      | 1 |\n"
            "  Scenario Template: three\n    Given <a>\n"
            "    Scenarios:\n      | a |\n      | 2 |\n"
        )
        feature = parse_feature(text)

        assert [(s.keyword, s.name) for s in feature.scenarios] == [
            ("Example", "one"),
            ("Scenario Outline", "two"),
            ("Scenario Template", "three"),
        ]
        # The outline's Examples table belongs to its span.
        assert (feature.scenarios[1].start, feature.scenarios[1].end) == (4, 8)

    def test_rule_scopes_scenarios_and_is_not_a_scenario(self) -> None:
        text = (
            "Feature: R\n"
            "  Rule: first\n"
            "    Scenario: a\n      Given x\n"
            "  Rule: second\n"
            "    Scenario: b\n      Given y\n"
        )
        feature = parse_feature(text)

        assert [(s.name, s.rule) for s in feature.scenarios] == [("a", "first"), ("b", "second")]
        assert feature.scenarios[0].end == 4

    def test_comments_and_blank_lines_do_not_extend_spans(self) -> None:
        text = (
            "# a comment\n"
            "Feature: C\n"
            "  Scenario: a\n"
            "    Given x\n"
            "    # trailing comment\n"
            "\n"
            "  # between\n"
            "  Scenario: b\n"
            "    Given y\n"
            "\n"
            "# end\n"
        )
        feature = parse_feature(text)

        assert [(s.start, s.end) for s in feature.scenarios] == [(3, 4), (8, 9)]
        assert feature.end == 9

    def test_tags_over_several_lines_attach_to_the_next_element(self) -> None:
        text = (
            "@one\n@two\n"
            "Feature: T\n"
            "  @a @b # not @c\n"
            "  @d\n"
            "  Scenario: s\n    Given x\n"
        )
        feature = parse_feature(text)

        assert feature.tags == ("@one", "@two")
        assert feature.scenarios[0].tags == ("@a", "@b", "@d")
        # Tag lines are not part of the span.
        assert feature.scenarios[0].start == 6

    @pytest.mark.parametrize("fence", ['"""', "```"])
    def test_keywords_inside_doc_strings_are_text(self, fence: str) -> None:
        text = (
            "Feature: D\n"
            "  Scenario: real\n"
            "    Given a file:\n"
            f"      {fence}\n"
            "      Scenario: fake\n"
            "      @tag\n"
            "      Feature: nope\n"
            f"      {fence}\n"
            "    Then done\n"
        )
        feature = parse_feature(text)

        assert [s.name for s in feature.scenarios] == ["real"]
        assert feature.scenarios[0].end == 9
        assert [s.text for s in feature.scenarios[0].steps] == ["a file:", "done"]

    def test_data_tables_are_content_not_steps(self) -> None:
        text = (
            "Feature: Tab\n"
            "  Scenario: t\n"
            "    Given users:\n"
            "      | name | age |\n"
            "      | Ann  | 30  |\n"
        )
        scenario = parse_feature(text).scenarios[0]

        assert (scenario.start, scenario.end) == (2, 5)
        assert len(scenario.steps) == 1

    def test_crlf_and_bom(self) -> None:
        raw = ("﻿" + CART.replace("\n", "\r\n")).encode("utf-8")

        feature = parse_feature_bytes(raw)

        assert feature == parse_feature(CART)

    def test_no_feature_line_is_an_error(self) -> None:
        with pytest.raises(GherkinError, match="no Feature"):
            parse_feature("# just a comment\n\n")

    def test_scenario_before_feature_is_an_error(self) -> None:
        with pytest.raises(GherkinError):
            parse_feature("Scenario: orphan\n  Given x\n")

    def test_not_utf8_is_an_error(self) -> None:
        with pytest.raises(GherkinError, match="UTF-8"):
            parse_feature_bytes(b"Feature: caf\xe9\n")

    def test_other_language_is_an_error(self) -> None:
        with pytest.raises(GherkinError, match="language"):
            parse_feature("# language: sv\nFunktionalitet: x\n")

    def test_english_language_header_is_accepted(self) -> None:
        assert parse_feature("# language: en\nFeature: ok\n").name == "ok"


# --------------------------------------------------------------------------
# Extraction and the store
# --------------------------------------------------------------------------


class TestExtraction:
    def test_two_feature_files_give_two_features_and_their_scenarios(self, tmp_path: Path) -> None:
        repo = _feature_repo(tmp_path)

        report = build_graph(repo, incremental=False)
        nodes = _nodes(report)
        by_type: dict[str, list[dict]] = {}
        for node in nodes:
            by_type.setdefault(node["type"], []).append(node)

        assert sorted(n["name"] for n in by_type["feature"]) == ["Cart", "Payment"]
        scenarios = {n["name"]: n for n in by_type["scenario"]}
        assert sorted(scenarios) == ["Add an item", "Pay", "Remove an item"]
        assert scenarios["Add an item"]["span"] == [10, 12]
        assert scenarios["Remove an item"]["span"] == [14, 17]
        assert scenarios["Pay"]["span"] == [3, 5]
        assert scenarios["Add an item"]["props"]["tags"] == ["@fast"]
        feature = next(n for n in by_type["feature"] if n["name"] == "Cart")
        assert feature["span"] == [2, 17]
        assert feature["id"] == "gherkin:shop/features/cart.feature#Cart"

        contains = {(e["src"], e["dst"]) for e in _edges(report) if e["type"] == "CONTAINS"}
        file_id = "file:shop/features/cart.feature"
        assert (file_id, feature["id"]) in contains
        for name in ("Add an item", "Remove an item"):
            assert (feature["id"], scenarios[name]["id"]) in contains
            # A scenario hangs off its feature only.
            assert (file_id, scenarios[name]["id"]) not in contains
        edge = next(
            e for e in _edges(report)
            if e["dst"] == scenarios["Add an item"]["id"] and e["type"] == "CONTAINS"
        )
        assert (edge["resolved"], edge["confidence"], edge["pass_name"]) == ("declared", 1.0, "gherkin")
        assert edge["span"] == [10, 12]

    def test_ids_are_stable_and_duplicate_names_get_a_counter(self, tmp_path: Path) -> None:
        repo = tmp_path / "dups"
        text = "Feature: F\n  Scenario: same\n    Given a\n  Scenario: same\n    Given b\n"
        _write(repo / "a.feature", text)
        first = {n["id"] for n in _nodes(build_graph(repo, incremental=False)) if n["type"] == "scenario"}
        assert first == {"gherkin:dups/a.feature#F/same", "gherkin:dups/a.feature#F/same@2"}

        # An unrelated scenario at the end renames nothing.
        _write(repo / "a.feature", text + "  Scenario: other\n    Given c\n")
        second = {n["id"] for n in _nodes(build_graph(repo, incremental=False)) if n["type"] == "scenario"}
        assert second == first | {"gherkin:dups/a.feature#F/other"}

    @pytest.mark.parametrize(
        "names",
        [["X", "X", "X@2"], ["X@2", "X", "X"], ["X@2", "X@2", "X@2@2", "X"], ["a/b#c", "a/b#c"]],
    )
    def test_scenario_ids_are_unique_for_any_names(self, tmp_path: Path, names: list[str]) -> None:
        repo = tmp_path / "uniq"
        text = "Feature: F\n" + "".join(f"  Scenario: {n}\n    Given a\n" for n in names)
        _write(repo / "a.feature", text)
        scenarios = [n for n in _nodes(build_graph(repo, incremental=False)) if n["type"] == "scenario"]
        ids = [n["id"] for n in scenarios]
        assert len(ids) == len(names)
        assert len(set(ids)) == len(ids)

    def test_unique_name_keeps_plain_id_and_unrelated_scenario_renames_nothing(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "plain"
        text = "Feature: F\n  Scenario: X\n    Given a\n  Scenario: X\n    Given b\n"
        _write(repo / "a.feature", text)
        first = {n["id"] for n in _nodes(build_graph(repo, incremental=False)) if n["type"] == "scenario"}
        assert "gherkin:plain/a.feature#F/X" in first
        _write(repo / "a.feature", text + "  Scenario: X@2\n    Given c\n")
        second = {n["id"] for n in _nodes(build_graph(repo, incremental=False)) if n["type"] == "scenario"}
        assert first <= second and len(second) == 3

    def test_unclosed_doc_string_is_an_error(self) -> None:
        with pytest.raises(GherkinError, match="doc string"):
            parse_feature('Feature: F\n  Scenario: s\n    Given x\n      """\n      text\n')

    def test_unclosed_doc_string_degrades_the_file(self, tmp_path: Path) -> None:
        repo = tmp_path / "ds"
        _write(repo / "a.feature", 'Feature: F\n  Scenario: s\n    Given x\n      """\n      text\n')
        nodes = _nodes(build_graph(repo, incremental=False))
        file_node = next(n for n in nodes if n["id"] == "file:ds/a.feature")
        assert "doc string" in file_node["props"]["degraded"]
        assert not [n for n in nodes if n["type"] in {"feature", "scenario"}]

    @pytest.mark.parametrize(
        ("content", "reason"),
        [
            (b"# nothing here\n", "Feature"),
            (b"Feature: caf\xe9\n  Scenario: s\n", "UTF-8"),
            (b"# language: fr\nFonctionnalit\xc3\xa9: x\n", "language"),
        ],
    )
    def test_unparseable_feature_is_degraded_not_fatal(
        self, tmp_path: Path, content: bytes, reason: str
    ) -> None:
        repo = tmp_path / "bad"
        (repo / "x").mkdir(parents=True)
        (repo / "x" / "bad.feature").write_bytes(content)
        _write(repo / "x" / "ok.feature", PAY)

        report = build_graph(repo, incremental=False)
        nodes = _nodes(report)

        file_node = next(n for n in nodes if n["id"] == "file:bad/x/bad.feature")
        assert reason in file_node["props"]["degraded"]
        assert not [n for n in nodes if n["file"] == "x/bad.feature" and n["type"] in {"feature", "scenario"}]
        # The healthy file is unaffected.
        assert [n["name"] for n in nodes if n["type"] == "feature"] == ["Payment"]

    def test_fallback_mode_gives_the_same_nodes(self, tmp_path: Path, monkeypatch) -> None:
        repo = _feature_repo(tmp_path)
        with_parser = build_graph(repo, incremental=False)
        expected = sorted(
            (n["id"], n["span"]) for n in _nodes(with_parser) if n["type"] in {"feature", "scenario"}
        )

        monkeypatch.setattr(extract, "tier_a_available", lambda: False)
        fallback = build_graph(repo, incremental=False)

        assert fallback.mode == "stdlib"
        got = sorted(
            (n["id"], n["span"]) for n in _nodes(fallback) if n["type"] in {"feature", "scenario"}
        )
        assert got == expected
        assert len(got) == 5


class TestQueries:
    def test_definition_and_neighbors_find_features_and_scenarios(self, tmp_path: Path) -> None:
        repo = _feature_repo(tmp_path)
        report = build_graph(repo, incremental=False)

        by_name = query_graph(report.store_path, "definition", "Add an item")
        assert [n["type"] for n in by_name] == ["scenario"]
        scenario_id = by_name[0]["id"]
        assert query_graph(report.store_path, "definition", scenario_id)[0]["id"] == scenario_id
        feature = query_graph(report.store_path, "definition", "Cart")[0]
        assert feature["type"] == "feature"
        assert query_graph(report.store_path, "definition", feature["id"])[0]["name"] == "Cart"

        children = {e["dst"] for e in query_graph(report.store_path, "neighbors", feature["id"]) if e["src"] == feature["id"]}
        assert scenario_id in children
        parents = [e["src"] for e in query_graph(report.store_path, "neighbors", scenario_id) if e["dst"] == scenario_id]
        assert parents == [feature["id"]]

    def test_a_symbol_id_is_still_not_a_definition_key(self, tmp_path: Path) -> None:
        repo = _feature_repo(tmp_path)
        report = build_graph(repo, incremental=False)

        assert query_graph(report.store_path, "definition", "python:shop/src/app.py#greet") == []
        assert [n["id"] for n in query_graph(report.store_path, "definition", "greet")] == [
            "python:shop/src/app.py#greet"
        ]


def _git_commit_all(repo: Path) -> None:
    if not (repo / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "c"],
        cwd=repo,
        check=True,
    )


class TestDownstreamUnchanged:
    """Scenarios are not code: orphans, impact and the graph view ignore them."""

    def _pair(self, tmp_path: Path) -> tuple[Path, Path]:
        plain = tmp_path / "plain" / "app"
        with_features = tmp_path / "feat" / "app"
        for repo in (plain, with_features):
            _write(repo / "src" / "a.py", "from .b import helper\n\ndef run():\n    return helper()\n")
            _write(repo / "src" / "b.py", "def helper():\n    return 1\n")
            _write(repo / "README.md", "Readme.\n")
        for repo in (plain, with_features):
            _git_commit_all(repo)
            # Committed alone: no co-change partner, nothing references it.
            _write(repo / "docs" / "notes.md", "Isolated notes.\n")
            _git_commit_all(repo)
        # Feature files, each committed alone, are isolated too; they must not
        # join the queue (they are specs, not dead code).
        _write(with_features / "features" / "cart.feature", CART)
        _git_commit_all(with_features)
        _write(with_features / "features" / "bad.feature", "nothing\n")
        _git_commit_all(with_features)
        return plain, with_features

    def test_orphans_are_unchanged(self, tmp_path: Path) -> None:
        plain, with_features = self._pair(tmp_path)

        def paths(repo: Path) -> list[str]:
            report = build_graph(repo, incremental=False)
            return [row["path"] for row in query_graph(report.store_path, "orphans", "")]

        before = paths(plain)
        assert before  # the queue is not vacuously empty
        assert paths(with_features) == before

    def test_impact_closure_is_unchanged(self, tmp_path: Path) -> None:
        plain, with_features = self._pair(tmp_path)
        build_graph(plain, incremental=False)
        build_graph(with_features, incremental=False)

        expected = impact_closure(plain, ["src/b.py"])
        got = impact_closure(with_features, ["src/b.py"])

        assert got == expected

    def test_graph_view_code_sections_are_unchanged(self, tmp_path: Path) -> None:
        plain, with_features = self._pair(tmp_path)
        build_graph(plain, incremental=False)
        build_graph(with_features, incremental=False)

        before = project_graph(plain)
        after = project_graph(with_features)

        assert after["contracts"] == before["contracts"]
        assert after["degraded"] == before["degraded"]
        symbols = lambda view: sorted(  # noqa: E731
            n["id"] for n in view["nodes"] if n.get("kind") == "symbol"
        )
        assert symbols(after) == symbols(before)


# --------------------------------------------------------------------------
# Incremental builds
# --------------------------------------------------------------------------


class TestIncremental:
    def test_only_the_changed_feature_file_is_reextracted(self, tmp_path: Path) -> None:
        repo = _feature_repo(tmp_path)
        build_graph(repo, incremental=False)

        _write(repo / "features" / "pay.feature", PAY + "\n  Scenario: Refund\n    Given a paid cart\n")
        report = build_graph(repo)

        assert report.files_changed == ("features/pay.feature",)
        names = {n["name"] for n in _nodes(report) if n["type"] == "scenario"}
        assert names == {"Add an item", "Remove an item", "Pay", "Refund"}

    def test_deleting_a_feature_file_leaves_nothing_behind(self, tmp_path: Path) -> None:
        repo = _feature_repo(tmp_path)
        build_graph(repo, incremental=False)

        (repo / "features" / "pay.feature").unlink()
        report = build_graph(repo)

        assert report.files_removed == ("features/pay.feature",)
        nodes = _nodes(report)
        assert not [n for n in nodes if n["file"] == "features/pay.feature"]
        assert [n["name"] for n in nodes if n["type"] == "feature"] == ["Cart"]
        ids = {n["id"] for n in nodes}
        for edge in _edges(report):
            if edge["type"] == "CONTAINS":
                assert "pay.feature" not in edge["src"] + edge["dst"]
        assert all(
            e["src"] in ids and e["dst"] in ids
            for e in _edges(report)
            if e["type"] == "CONTAINS" and "feature" in e["src"]
        )

    def test_stored_facts_from_before_feature_support_are_rebuilt(self, tmp_path: Path) -> None:
        repo = _feature_repo(tmp_path)
        feature = repo / "features" / "pay.feature"
        digest = extract._digest(feature)
        old = extract.FileFacts("text", "text:shop/features/pay.feature", (), (), {}, digest)

        extracted = extract.extract_repository(
            repo, previous_files={"features/pay.feature": old}, previous_git_sha="working-tree"
        )

        assert "features/pay.feature" in extracted.files
        assert extracted.files["features/pay.feature"].lang == "gherkin"

    def test_unchanged_gherkin_facts_are_reused(self, tmp_path: Path) -> None:
        repo = _feature_repo(tmp_path)
        first = extract.extract_repository(repo, incremental=False)

        second = extract.extract_repository(
            repo, previous_files=first.files, previous_git_sha=first.git_sha
        )

        assert second.files == {}


# --------------------------------------------------------------------------
# This repository's own features
# --------------------------------------------------------------------------


class TestRepositoryFeatures:
    def test_pipeline_v2_features_parse_with_stated_counts(self) -> None:
        counts = {}
        for path in sorted((REPO_ROOT / "features" / "pipeline-v2").glob("*.feature")):
            feature = parse_feature_bytes(path.read_bytes())
            counts[path.name] = len(feature.scenarios)

        assert counts == {"delivery.feature": 18, "harness.feature": 1}
