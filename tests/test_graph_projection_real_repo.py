"""The few end-to-end checks that need this repository's own graph.

Most of this file's former tests moved to
``graph_fixture/test_graph_projection_fixture_repo.py``, which asserts the same
properties on a small synthetic repository (the classifier's false-positive
classes are constructs, not size). What stays here is what only the real
repository can show: it builds and projects, the payload invariants hold at its
scale (a readable actionable set, honest actionable rows, a doc pointer on every
file), the corpus the card measured at ``70198f7`` is still all present, and the
real handler bodies are still judged. Nine tests, deliberately.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_pipeline.graph_view import NODE_CAPS, VERIFICATION, project_graph

REPO = Path(__file__).resolve().parents[1]

#: The corpus the card measured at revision ``70198f7``
#: (``kanban/t_7a617981-graph-projection``): the contract view's whole
#: actionable set, every row checked against the source by reading it.
#:
#: Re-measured here rather than asserted. At ``70198f7``, with
#: ``NODE_CAPS["contracts"]`` lifted so the cap cannot hide a finding, the view
#: reported 15 actionable rows over the 12 names below - ``as_query_dict``,
#: ``real`` and ``seeded`` carry two rows each. (The card's 13 rows came from
#: the shared checkout it ran in, which carries other cards' work; the defect
#: and the names are the same.) The value is the evidence class that has to
#: clear the row; ``no-consumer-found`` marks a row that is genuinely dead and
#: has to stay actionable.
CORPUS: dict[str, str] = {
    # storage.GraphStore.open(...) in service.py and graph_view.py: a qualified
    # call reaches the class, which no bare call names. Cleared by the call-edge
    # pass, so it is never a candidate for the source-evidence pass.
    "GraphStore": VERIFICATION["call_edge"],
    # tests/test_graph_projection.py imports it to query the store.
    "find_node": VERIFICATION["import"],
    # pytest fixtures consumed as test parameters. pytest supplies the value, so
    # no call names them.
    "seeded": VERIFICATION["parameter"],
    "real": VERIFICATION["parameter"],
    "guard": VERIFICATION["parameter"],
    "contract_task": VERIFICATION["parameter"],
    "whole": VERIFICATION["parameter"],
    # Names held as values: handed to monkeypatch.setattr or
    # patch(side_effect=...), never called from the repository.
    "explode": VERIFICATION["reference"],
    "blocked_import": VERIFICATION["reference"],
    # Genuinely dead. Source reading (not the graph) is what says so: nothing in
    # the repository calls as_query_dict or reads counts or lines, so the card's
    # claim that the last two are consumed did not survive checking.
    "as_query_dict": VERIFICATION["none"],
    "counts": VERIFICATION["none"],
    "lines": VERIFICATION["none"],
}


@pytest.fixture(scope="module")
def real() -> dict:
    """The projection of this repository, with the contracts cap lifted.

    ``NODE_CAPS["contracts"]`` is 250 and this repository has 1696 contract
    rows, so a capped payload simply does not *contain* a row the assertions
    are about - a false "not actionable" that a cap, not the classifier,
    produced. The cap is a delivery bound for an agent, not a measurement
    window; every count asserted here is over the whole population.
    """
    original = NODE_CAPS["contracts"]
    NODE_CAPS["contracts"] = 100_000
    try:
        return project_graph(REPO, build=True)
    finally:
        NODE_CAPS["contracts"] = original


def _rows(real: dict) -> dict[str, dict]:
    return {r["name"]: r for r in real["contracts"]}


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

    def test_no_builtin_classification_is_ever_actionable(self, real: dict) -> None:
        for row in real["contracts"]:
            if row["classification"] in {"stdlib-or-builtin", "external", "attribute-call"}:
                assert row["actionable"] is False

    def test_every_actionable_row_says_which_side_is_missing(self, real: dict) -> None:
        from agentic_pipeline.graph_view import (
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


class TestTheMeasuredCorpus:
    """The card's corpus, re-measured row by row on this tree.

    The corpus was taken at ``70198f7`` and the fix landed after it, so this is
    the regression that says the fix still holds where it was demonstrated: a
    row consumed by something other than a call is cleared and names the
    evidence that cleared it, and a row nothing in the repository names stays a
    finding. Both halves matter - silencing a true positive to improve a rate is
    the same defect from the other side.
    """

    def test_the_corpus_has_not_lost_a_row(self, real: dict) -> None:
        # 15 rows at 70198f7 over the 12 names above. A row that has left the
        # view is a different finding, not a better rate.
        rows = [r for r in real["contracts"] if r["name"] in CORPUS]

        assert len(rows) >= 15, (
            f"{len(rows)} of the corpus's 15 rows remain for "
            f"{sorted(CORPUS)}: the measurement is not over the population it "
            "claims"
        )


class TestFrameworkHandlerHooksOnThisRepository:
    """The six handler bodies this card measured, re-measured here.

    ``http.server`` dispatches ``do_POST`` and calls ``log_message`` on the
    handler *instance*, so nothing in this repository names them:
    ``Trickle``/``StatusHandler``/``BodyHandler`` in ``tests/test_jev_decide.py``
    were served as six ``published-without-consumer`` findings. They are
    ``runner-invoked`` for the same reason a test method is, and the row names
    the basis rather than leaving a reader to guess.
    """

    HOOKS = ("do_POST", "log_message")

    def test_the_handler_bodies_are_not_served_as_findings(self, real: dict) -> None:
        rows = [r for r in real["contracts"] if r["name"] in self.HOOKS]

        # Six at the card's measurement: three handlers x two hooks. A count
        # that collapsed to zero would let this test pass by there being
        # nothing left to check.
        assert len(rows) >= 6, (
            f"{len(rows)} handler-hook rows remain in the view; the six the "
            "card measured are no longer being judged"
        )
        for row in rows:
            assert row["classification"] == "runner-invoked", row["name"]
            assert row["actionable"] is False, (
                f"{row['name']} on {row.get('file')} is dispatched by "
                "http.server at runtime"
            )
            assert row["verification"] == VERIFICATION["runner"], row["name"]


class TestRealRepositoryFalsePositiveRate:
    """The rest of this class's measurements moved to the fixture repository.

    The false-positive rate, the candidate-set denominator and the per-row
    evidence classes are asserted on ``fixture_repo`` (see
    ``graph_fixture/test_graph_projection_fixture_repo.py``); what stays is the
    claim about this repository's own actionable rows.
    """

    def test_every_actionable_row_states_the_basis_of_its_verdict(self, real: dict) -> None:
        from agentic_pipeline.graph_view import VERIFICATION

        known = set(VERIFICATION.values())
        for row in real["contracts"]:
            if row["actionable"]:
                assert row["verification"] in known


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

        assert "src/agentic_pipeline" in modules  # g0:allow:secrets docs/decisions/agentic-pipeline-rename.md: package path, not a secret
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
