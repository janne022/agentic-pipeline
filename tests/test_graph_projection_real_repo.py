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

from hermes_pipeline import graph_view
from hermes_pipeline.graph_view import NODE_CAPS, project_graph

REPO = Path(__file__).resolve().parents[1]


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
        # ``blocked_import`` is not asserted here either, but it *is* cleared:
        # the nested helper is handed to ``patch(...)`` as a ``side_effect``, so
        # it is held as a value. That is the ``value-reference`` class below.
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


class TestRealRepositoryFalsePositiveRate:
    """The actionable set is only worth reading if most of it is real.

    A threshold with no measurement behind it is decoration, so the ground
    truth is a table of rows a reader checked against the source. The first
    honest run scored 4 of 44 actionable rows false (9%): two pytest fixtures
    consumed as test parameters, a class reached only as
    ``storage.GraphStore.open(...)``, and a public helper imported by a test.
    Consumer evidence now covers parameter binding, qualified references,
    property reads, imports and names held as values, so the measured rate has
    to stay under the ceiling below.

    The class that mattered most on this repository was the last one. A nested
    helper handed to ``monkeypatch.setattr(...)`` or ``patch(side_effect=...)``,
    a test double passed as ``_transport=transport``, a class given to a
    server constructor: none of them is called from the repository and none of
    them is a parameter, so 21 of the 33 actionable rows were false. Nothing
    was suppressed by name - each is now cleared by the value-reference class
    and says so.

    Two rows the card named did not survive checking and are deliberately *not*
    cleared here. ``Snapshot.counts`` and ``G0Result.lines`` are read by nothing
    in this repository - ``grep`` finds no ``.counts`` and no ``.lines`` outside
    the definitions - so they are genuine dead code. The first version of this
    pass cleared them anyway, by counting the *receiver* of any qualified call,
    which made ``lines.append(x)`` on a local list look like a use of
    ``G0Result.lines``. A bare name is now matched only inside the scope that
    can bind it: a member is reached by name in its own class body, and a local
    in another function of the same file is a different binding.

    A rate over false *positives* cannot see a false *negative*, so the guards
    are pinned by their own tests rather than by this number: a same-named
    member of an unrelated type must not clear a property, an import must not
    clear a same-named definition in another module, and a bare name outside
    the definition's own scope must not clear a member. Each was a live defect
    in this card's own fix, caught in review, and each is measured against the
    card's defect class rather than against its rate.
    """

    #: False findings measured on this repository, each with the evidence class
    #: that now clears it. Re-measured, not asserted: a mutation that reverts
    #: the consumer pass makes this test fail rather than quietly pass.
    KNOWN_FALSE_POSITIVES: dict[str, str] = {
        # A pytest fixture consumed as a parameter by the tests that take it.
        "seeded": "parameter-binding",
        "real": "parameter-binding",
        # storage.GraphStore.open(...) in service.py and graph_view.py.
        "GraphStore": "call-edge",
        # tests/test_graph_projection.py imports it to query the store.
        "find_node": "import",
        # A nested helper passed to monkeypatch.setattr(..., explode).
        "explode": "value-reference",
        # threading.Thread(target=worker, ...) in plugins/jev-decide.
        "worker": "value-reference",
        # patch("builtins.__import__", side_effect=blocked_import) in a test.
        "blocked_import": "value-reference",
    }

    #: Names the card listed that source reading shows are genuinely dead.
    #: Pinning them keeps a future pass from "fixing" a real finding.
    KNOWN_TRUE_POSITIVES: tuple[str, ...] = ("as_query_dict", "counts", "lines")

    #: Ceiling on the false-positive rate of the actionable set, as
    #: ``false actionables / actionables``. The value is a decision; this test
    #: is the measurement it rests on, so the ceiling has to be *below* the
    #: pre-fix rate or it cannot tell the fixed view from the broken one.
    #:
    #: Measured: 0 false in 12 actionables today; with the value-reference class
    #: removed, 33 actionables of which 21 are false by source reading (every
    #: one a name held as a value) and 3 are the 3 in this table; 3 in 44
    #: (6.8%) with the whole source-evidence pass disabled; 4 in 44 (9%) in the
    #: first hand-checked run. The ceiling is set at 5% for that reason, not at
    #: the 20% the card suggested: at 20% a completely reverted view still
    #: passes, which is exactly what a reviewer's mutation demonstrated. At 5%
    #: the gate fails on any reverted view, and at 12 actionables it tolerates
    #: no false positive at all, because 1/12 is above the ceiling. That is what
    #: a rate does, and it is the right direction: a tighter view does not earn
    #: a looser gate.
    CEILING = 0.05

    def _false_rate(self, real: dict) -> tuple[float, list[str]]:
        """The measured false-positive rate of the actionable set, and the names."""
        actionable = [r for r in real["contracts"] if r["actionable"]]
        false = sorted(
            {r["name"] for r in actionable if r["name"] in self.KNOWN_FALSE_POSITIVES}
        )
        return (len(false) / len(actionable) if actionable else 0.0), false

    def test_the_rate_test_itself_can_fail(self, real: dict) -> None:
        # A rate assertion that cannot fail is decoration. Both checks here are
        # about the measurement rather than the code under test. First, that a
        # known false positive reintroduced into the actionable set moves the
        # rate - otherwise the ceiling cannot see a regression. Second, and
        # this is the one that bites: that the *committed* CEILING rejects that
        # polluted population. Asserting against a temporary ceiling would
        # only prove that zero is above zero, which is true of any threshold
        # ever written.
        #
        # The fixture is a real projection, so the reintroduced rows are added
        # to a copy: the point is the arithmetic over a population containing
        # false positives, not a second extraction.
        base, _ = self._false_rate(real)
        reintroduced = {
            **real,
            "contracts": list(real["contracts"])
            + [
                {"name": name, "actionable": True}
                for name in self.KNOWN_FALSE_POSITIVES
            ],
        }
        polluted, names = self._false_rate(reintroduced)
        assert names == sorted(self.KNOWN_FALSE_POSITIVES)
        assert polluted > base, (
            "reintroducing a known false positive did not raise the measured "
            "rate, so the ceiling cannot detect a regression"
        )
        with pytest.raises(AssertionError, match="exceeds"):
            self._assert_within_ceiling(polluted, names)

    def _assert_within_ceiling(self, rate: float, false: list[str]) -> None:
        assert rate <= self.CEILING, (
            f"{len(false)} actionable rows are known false ({false}): rate "
            f"{rate:.0%} exceeds the {self.CEILING:.0%} ceiling. The view is "
            "reporting a claim the source does not support."
        )

    def test_the_actionable_set_is_at_most_one_twentieth_false(
        self, real: dict
    ) -> None:
        rate, false = self._false_rate(real)
        self._assert_within_ceiling(rate, false)

    @pytest.mark.parametrize("name", sorted(KNOWN_FALSE_POSITIVES))
    def test_each_known_false_positive_is_cleared_with_named_evidence(
        self, real: dict, name: str
    ) -> None:
        row = _rows(real)[name]

        assert row["actionable"] is False, (
            f"{name} is consumed by the repository and is reported as a dead "
            "symbol"
        )
        assert row["verification"] == self.KNOWN_FALSE_POSITIVES[name], (
            f"{name} is cleared but reports the wrong evidence class: "
            f"{row['verification']!r}"
        )
        # The row is not merely silenced: it points at the consumer that cleared it.
        assert row["consumers"], f"{name} has no consumer to point at"

    @pytest.mark.parametrize("name", KNOWN_TRUE_POSITIVES)
    def test_a_genuinely_dead_symbol_is_still_actionable(self, real: dict, name: str) -> None:
        rows = [r for r in real["contracts"] if r["name"] == name]

        assert rows, f"{name} must remain in the view"
        for row in rows:
            assert row["actionable"] is True, (
                f"{name} has no consumer anywhere in this repository; the "
                "consumer pass silenced a true positive to improve a rate"
            )
            assert row["verification"] == "no-consumer-found", (
                "an actionable row must name the basis on which nothing was found"
            )

    def test_every_actionable_row_states_the_basis_of_its_verdict(self, real: dict) -> None:
        from hermes_pipeline.graph_view import VERIFICATION

        known = set(VERIFICATION.values())
        for row in real["contracts"]:
            if row["actionable"]:
                assert row["verification"] in known

    def test_a_local_list_does_not_count_as_a_consumer_of_a_definition(
        self, real: dict
    ) -> None:
        # G0Result.lines is a method; citemplate.py and diffsource.py both call
        # ``lines.append(...)`` on a local list. Counting the receiver of that
        # call cleared the method, which is the false positive the shadow check
        # exists to stop.
        assert _rows(real)["lines"]["actionable"] is True
        assert not _rows(real)["lines"]["consumers"]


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
