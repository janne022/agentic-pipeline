"""The classifier is only trustworthy if it holds on a real repository.

A small fixture cannot exercise the false-positive classes that dominate a real
codebase - imported helpers, names bound by an enclosing assignment, and words
that appear only inside comments. These tests run the projection against
``hermes-pipeline`` itself and assert the properties that keep a reader's
attention worth spending.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_pipeline.graph_view import project_graph

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def real() -> dict:
    return project_graph(REPO, build=True)


class TestRealRepositoryActionableFindings:
    def test_the_actionable_set_is_small_enough_to_read(self, real: dict) -> None:
        summary = real["contract_summary"]

        # The first honest run reported 882 unmatched contracts, nearly all of
        # them builtins, attribute calls and pytest test methods. If this number
        # climbs back into the hundreds the view has stopped being usable and
        # the classifier has regressed.
        assert summary["total"] > 500, "the fixture must be a real repository"
        assert summary["actionable"] <= 60, (
            f"{summary['actionable']} actionable rows is no longer a readable "
            "finding set; the classifier is under-filtering"
        )

    def test_an_imported_helper_is_never_actionable(self, real: dict) -> None:
        rows = {r["name"]: r for r in real["contracts"]}

        # All four are imported from the standard library or from dataclasses in
        # this repository, so none of them is a missing definition.
        for name in ("asdict", "dataclass", "field", "Path"):
            row = rows.get(name)
            if row is not None:
                assert row["actionable"] is False, f"{name} is imported, not missing"

    def test_a_name_bound_by_a_local_assignment_is_not_a_missing_definition(
        self, real: dict
    ) -> None:
        rows = {r["name"]: r for r in real["contracts"]}

        # tests/test_repo_graph.py:446 binds real_import = __import__ and then
        # calls it. The extractor records the call text; it cannot see the
        # binding, so this is a resolution limitation, not a missing contract.
        # ``blocked_import`` is deliberately NOT asserted here: it is a real
        # nested definition, and an uncalled local definition is a true finding.
        for name in ("real_import",):
            row = rows.get(name)
            if row is not None:
                assert row["actionable"] is False

    def test_the_implicit_classmethod_receiver_is_not_a_missing_definition(
        self, real: dict
    ) -> None:
        rows = {r["name"]: r for r in real["contracts"]}

        # store.py calls cls(...) from classmethods; the interpreter supplies
        # that first argument, so it is not an undefined symbol.
        row = rows.get("cls")
        if row is not None:
            assert row["actionable"] is False

    def test_a_callback_parameter_is_not_a_missing_definition(
        self, real: dict
    ) -> None:
        rows = {r["name"]: r for r in real["contracts"]}

        # g0.py:164 declares `emit` as a parameter of _maybe_allow and invokes it
        # at line 179. The caller's argument supplies it, so the name is bound
        # even though no definition node exists for it.
        row = rows.get("emit")
        if row is not None:
            assert row["actionable"] is False

    def test_no_builtin_classification_is_ever_actionable(self, real: dict) -> None:
        for row in real["contracts"]:
            if row["classification"] in {"stdlib-or-builtin", "external", "attribute-call"}:
                assert row["actionable"] is False

    def test_every_actionable_row_says_which_side_is_missing(self, real: dict) -> None:
        from hermes_pipeline.graph_view import (
            UNMATCHED_CONSUMED,
            UNMATCHED_PUBLISHED,
        )

        for row in real["contracts"]:
            if row["actionable"]:
                assert row["unmatched_reason"] in {
                    UNMATCHED_PUBLISHED,
                    UNMATCHED_CONSUMED,
                }
                assert row["classification_reading"]  # g0:allow:secrets t_7a617981 — a field name


class TestRealRepositoryCoverage:
    def test_degraded_files_are_surfaced_with_a_reason(self, real: dict) -> None:
        # Two __init__.py files carry no definitions; they are reported rather
        # than presented as files with no symbols by choice.
        assert real["coverage"]["degraded"] >= 1
        for entry in real["degraded"]:
            assert entry["reason"]
            assert entry["mode"] in {"tier-a", "stdlib"}

    def test_the_tree_covers_the_repository_modules(self, real: dict) -> None:
        modules = {c["name"] for c in real["system_tree"]["children"]}

        assert "src/hermes_pipeline" in modules
        assert "tests" in modules

    def test_every_file_node_carries_a_doc_pointer_when_one_exists(
        self, real: dict
    ) -> None:
        rooted = [
            n
            for n in real["nodes"]
            if n["type"] == "file" and n.get("file", "").count("/") >= 1
        ]
        assert rooted
        for node in rooted:
            if node["file"].endswith(".py"):
                assert node["doc"], f"{node['file']} should point at a doc"
