"""The classifier is only trustworthy if it holds on a real repository.

A small fixture cannot exercise the false-positive classes that dominate a real
codebase - imported helpers, names bound by an enclosing assignment, and words
that appear only inside comments. These tests run the projection against
``hermes-pipeline`` itself and assert the properties that keep a reader's
attention worth spending: the corpus the card measured at ``70198f7`` is
re-measured row by row, and the false-positive rate is measured over the
population the consumer-evidence pass judges rather than over its own output.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_pipeline import graph_view
from hermes_pipeline.graph_view import NODE_CAPS, VERIFICATION, project_graph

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


class TestTheMeasuredCorpus:
    """The card's corpus, re-measured row by row on this tree.

    The corpus was taken at ``70198f7`` and the fix landed after it, so this is
    the regression that says the fix still holds where it was demonstrated: a
    row consumed by something other than a call is cleared and names the
    evidence that cleared it, and a row nothing in the repository names stays a
    finding. Both halves matter - silencing a true positive to improve a rate is
    the same defect from the other side.
    """

    @staticmethod
    def _rows_named(view: dict, name: str) -> list[dict]:
        rows = [r for r in view["contracts"] if r["name"] == name]
        assert rows, (
            f"{name} is not in the view at all, so the corpus is not being "
            "measured"
        )
        return rows

    @pytest.mark.parametrize(
        "name",
        sorted(n for n, evidence in CORPUS.items() if evidence != VERIFICATION["none"]),
    )
    def test_a_consumed_row_is_cleared_with_the_evidence_that_consumes_it(
        self, real: dict, name: str
    ) -> None:
        for row in self._rows_named(real, name):
            assert row["actionable"] is False, (
                f"{name} is consumed by this repository and is served as an "
                f"unconsumed symbol ({row['verification']!r})"
            )
            assert row["verification"] == CORPUS[name], (
                f"{name} is cleared, but reports {row['verification']!r} rather "
                f"than the evidence that consumes it ({CORPUS[name]!r})"
            )
            # Not merely silenced: the row points at the consumer that cleared it.
            assert row["consumers"], f"{name} has no consumer to point at"

    @pytest.mark.parametrize(
        "name",
        sorted(n for n, evidence in CORPUS.items() if evidence == VERIFICATION["none"]),
    )
    def test_a_dead_row_stays_actionable(self, real: dict, name: str) -> None:
        for row in self._rows_named(real, name):
            assert row["actionable"] is True, (
                f"{name} is named by nothing in this repository and was "
                "silenced: a true positive is not a number to improve"
            )
            assert row["verification"] == VERIFICATION["none"]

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

    def test_the_hook_rule_did_not_clear_the_actionable_set(self, real: dict) -> None:
        # Silencing a true positive to improve a rate is the same defect from
        # the other side, so a genuinely dead method stays a finding. The
        # source-evidence dead rows are asserted elsewhere; this pins that the
        # actionable set is still non-empty and still names its basis.
        actionables = [r for r in real["contracts"] if r["actionable"]]

        assert actionables, "the hook rule cleared every finding in the view"
        for row in actionables:
            assert row["verification"] != VERIFICATION["runner"]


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

    A rate over the wrong population is decoration too. The denominator here is
    the *pre-suppression candidate set*: every row the consumer-evidence pass
    had a chance to judge, re-measured by projecting the repository again with
    the pass neutered. The actionable set the pass leaves behind is the wrong
    denominator in one direction only - it shrinks as the filter gets more
    aggressive, down to the 0/0 of a view that reports nothing, which is a
    perfect score for a view that has stopped working. Over the candidate set
    the denominator is the population, so reporting less cannot buy a better
    rate, and ``_assert_none_served`` rejects the empty population outright.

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

    #: Ceiling on the false-positive rate, as ``known false positives served /
    #: candidates judged``. The value is a decision; this test is the
    #: measurement it rests on, so the ceiling has to be *below* the pre-fix
    #: rate or it cannot tell the fixed view from the broken one.
    #:
    #: Measured on this repository: 0 of 49 pre-suppression candidates are
    #: served as actionable today; with the source-evidence pass neutered the
    #: same 49 candidates include the 8 known-false rows in this table (16%).
    #: The ceiling is set at 5% for that reason, not at the 20% the card
    #: suggested: at 20% a completely reverted view still passes, which is
    #: exactly what a reviewer's mutation demonstrated. At 5% the gate fails on
    #: any reverted view. A tighter view does not earn a looser gate.
    CEILING = 0.05

    def _without_consumer_evidence(self, monkeypatch: pytest.MonkeyPatch) -> dict:
        """The same projection with the source-evidence pass neutered.

        The actionable rows remain the rate denominator; unresolved-ambiguity
        rows are also checked as potential evidence candidates separately. The snapshot
        is reused (``build=False``), so this is a second classification of the
        same store rather than a second extraction, and the cap is lifted for
        the same reason as in the ``real`` fixture.
        """
        original_cap = NODE_CAPS["contracts"]
        NODE_CAPS["contracts"] = 100_000
        monkeypatch.setattr(graph_view, "_source_evidence", lambda repo, nodes: {})
        try:
            return graph_view.project_graph(REPO, build=False)
        finally:
            NODE_CAPS["contracts"] = original_cap

    @staticmethod
    def _candidates(view: dict) -> list[dict]:
        return [r for r in view["contracts"] if r["actionable"]]

    @staticmethod
    def _potential_candidates(view: dict) -> list[dict]:
        return [r for r in view["contracts"] if r["actionable"] or (
            r.get("ambiguous_call_count") and r["classification"] == "local-contract"
            and not r["matched"] and not r["consumers"]
        )]

    def test_ambiguity_cannot_remove_a_row_from_the_measured_population(self) -> None:
        row = {"actionable": False, "ambiguous_call_count": 1,
               "classification": "local-contract", "matched": False, "consumers": []}
        assert self._potential_candidates({"contracts": [row]}) == [row]
        assert self._candidates({"contracts": [row]}) == []

    def _measure(
        self, served: dict, candidates: list[dict]
    ) -> tuple[int, list[dict], float]:
        """``(candidates judged, known false positives served, rate)``.

        The denominator is the candidate set, not the actionable output: a rate
        over the output can only shrink as the view reports less, so the
        emptiest view would score best. The numerator is what is still *wrong*
        among the served rows - a known false positive the pass did not clear -
        so dropping findings cannot improve it.
        """
        false = [
            row
            for row in served["contracts"]
            if row["actionable"] and row["name"] in self.KNOWN_FALSE_POSITIVES
        ]
        count = len(candidates)
        return (
            count,
            sorted(false, key=lambda r: (r["name"], r.get("file") or "")),
            (len(false) / count if count else 0.0),
        )

    def _assert_none_served(self, count: int, false: list[dict], rate: float) -> None:
        assert count > 0, (
            "the candidate set is empty, so the rate is 0/0 and a view that "
            "reports nothing would pass any ceiling: dropping findings is not "
            "a fix"
        )
        assert not false, (
            f"{len(false)} of {count} candidates judged are known false "
            f"positives and are served as actionable "
            f"({[r['name'] for r in false]}): rate {rate:.1%} against a "
            f"{self.CEILING:.0%} ceiling"
        )
        assert rate <= self.CEILING, (
            f"the rate over the candidate set is {rate:.1%}, above the "
            f"{self.CEILING:.0%} ceiling"
        )

    def test_no_known_false_positive_is_served(
        self, real: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        candidates = self._candidates(self._without_consumer_evidence(monkeypatch))
        count, false, rate = self._measure(real, candidates)

        self._assert_none_served(count, false, rate)

    def test_the_denominator_is_the_candidate_set_not_the_served_output(
        self, real: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        candidates = self._candidates(self._without_consumer_evidence(monkeypatch))
        count, _, _ = self._measure(real, candidates)
        served = sum(1 for r in real["contracts"] if r["actionable"])

        assert count > served, (
            f"{count} candidates but only {served} rows served: the rate is "
            "being taken over the output, which shrinks with the filter"
        )

    def test_the_gate_bites_when_the_evidence_pass_is_removed(
        self, real: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Measured against a view with the pass removed rather than asserted
        # about one: the known false positives have to reappear as actionable,
        # or this gate cannot tell the fix from its absence.
        bare = self._without_consumer_evidence(monkeypatch)
        count, false, rate = self._measure(bare, self._candidates(bare))

        assert false, "the known false positives are not candidates of the pass"
        assert rate > self.CEILING, "the ceiling cannot see the reverted view"
        with pytest.raises(AssertionError, match="known false positives"):
            self._assert_none_served(count, false, rate)

    def test_a_view_that_drops_every_finding_cannot_pass(self) -> None:
        # 0 candidates of 0 is a perfect rate for a view that reports nothing.
        with pytest.raises(AssertionError, match="0/0"):
            self._assert_none_served(0, [], 0.0)

    def test_the_candidate_set_holds_the_rows_the_pass_has_to_judge(
        self, real: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        candidates = {
            r["name"]
            for r in self._potential_candidates(self._without_consumer_evidence(monkeypatch))
        }
        # A row the call-edge pass already clears is not this pass's candidate;
        # every other corpus row has to be one, or the measurement is over a
        # population that excludes the rows it is about.
        expected = {
            name
            for name, evidence in CORPUS.items()
            if evidence != VERIFICATION["call_edge"]
        }

        assert expected <= candidates, (
            "rows the source-evidence pass has to judge are missing from its "
            f"candidate set: {sorted(expected - candidates)}"
        )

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
