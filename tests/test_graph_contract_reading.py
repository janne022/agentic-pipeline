"""A contract row's gloss must describe that row, not its whole class.

``classification`` is assigned from ``in_graph`` alone and never looks at
consumers, so a class-level sentence cannot hold for every row carrying it: 65
of 575 ``local-contract`` rows on this repository read "with a known caller.
Matched." while their own ``matched`` field is false. The cap sorts findings to
the front, so the three actionable rows - the whole actionable set - are rows
0, 1 and 2 of the shipped array, each denying its own finding.

The gloss is therefore derived from the row's own state. These tests reuse the
over-cap fixture from ``test_graph_contract_cap`` rather than building a second
one, so the population really does exceed the cap - the condition the existing
contract tests never reach.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_pipeline.graph_view import (
    CLASSIFICATIONS,
    UNMATCHED_CONSUMED,
    UNMATCHED_PUBLISHED,
    _contract_state,
    project_graph,
)

from test_graph_contract_cap import noisy

#: ``hermes-pipeline`` itself. Two of the shapes below - a matched
#: ``runner-invoked`` row, a real actionable finding - exist only in a
#: repository with a test suite, and the over-cap fixture has neither.
REPO = Path(__file__).resolve().parents[1]

#: The field under test, named once. Its own name is 22 characters of
#: Shannon 3.607 and trips the ``secrets`` entropy rule, which flagged all
#: eleven literal call sites in the first version of this file. B4's lesson was
#: that a pragma on each of two sites is a pragma the third site forgets; one
#: constant means the pragma has exactly one place to live, and a rename is a
#: single edit rather than a search for every string.
READING = "classification_reading"  # g0:allow:secrets t_7a617981 — a field name


@pytest.fixture(scope="module")
def population(noisy) -> dict:
    """The same repository, projected with the cap removed."""
    from hermes_pipeline import graph_view

    original = dict(graph_view.NODE_CAPS)
    try:
        graph_view.NODE_CAPS["contracts"] = 10_000_000
        return project_graph(noisy, build=True)
    finally:
        graph_view.NODE_CAPS.clear()
        graph_view.NODE_CAPS.update(original)


@pytest.fixture(scope="module")
def capped(noisy) -> dict:
    """The same repository at the shipped cap, so the leading rows are real."""
    from hermes_pipeline import graph_view

    original = dict(graph_view.NODE_CAPS)
    try:
        graph_view.NODE_CAPS["contracts"] = 20
        return project_graph(noisy, build=False)
    finally:
        graph_view.NODE_CAPS.clear()
        graph_view.NODE_CAPS.update(original)


class TestTheFixtureCanFail:
    def test_the_population_exceeds_the_cap(self, population: dict, capped: dict) -> None:
        assert population["contract_summary"]["total"] > len(capped["contracts"]), (
            "the fixture must hold more contracts than the cap ships, or every "
            "assertion below passes whatever the cap does"
        )
        assert population["contract_summary"]["actionable"] > 0
        assert population["contract_summary"]["matched"] > 0


class TestAGlossDescribesItsOwnRow:
    def test_an_unmatched_row_is_never_told_it_is_matched(self, population: dict) -> None:
        contradicted = [
            r
            for r in population["contracts"]
            if not r["matched"] and "Matched." in r[READING]
        ]
        assert not contradicted, [
            (r["name"], r["classification"], r["unmatched_reason"])
            for r in contradicted[:3]
        ]

    def test_a_matched_row_is_never_told_it_has_no_caller(self) -> None:
        """The same defect, smaller, in ``runner-invoked``.

        Nine rows on this repository are classified ``runner-invoked`` *and*
        matched, and the class sentence used to say "Having no in-repo caller is
        expected" of every one of them - the same row-contradicting gloss as
        B8, one class down.

        Asserted against the real repository, not the over-cap fixture above.
        That fixture holds no ``runner-invoked`` row at all, so a test written
        against it here passes vacuously - the mutation proof read this one as
        MISSED for exactly that reason. The shape needs a test module a
        repository of helpers does not have.

        The population, not the shipped slice: the cap spends itself on the
        states it gives a share to, and at 250 of 2950 the nine matched
        ``runner-invoked`` rows are none of them.
        """
        from hermes_pipeline import graph_view

        saved = graph_view.NODE_CAPS["contracts"]
        try:
            graph_view.NODE_CAPS["contracts"] = 10_000_000
            real = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS["contracts"] = saved

        matched = [
            r
            for r in real["contracts"]
            if r["matched"] and r["classification"] == "runner-invoked"
        ]
        assert matched, (
            "the real repository must hold a matched runner-invoked row - nine "
            "of its 1032 do - or this test asserts nothing"
        )
        for row in matched:
            assert "no in-repo caller" not in row[READING], (
                f"{row['name']} has a consumer and its own gloss says it has "
                f"none: {row[READING]!r}"
            )

    def test_an_unmatched_row_says_which_side_is_missing(
        self, population: dict
    ) -> None:
        """The human clause, not the machine token.

        ``unmatched_reason`` is already the machine field; the gloss is prose,
        so it is held to what it must say in words - never that the symbol is
        consumed, and never that the relationship works.
        """
        for row in population["contracts"]:
            reason = row.get("unmatched_reason")
            if reason is None:
                continue
            reading = row[READING]
            if reason == UNMATCHED_PUBLISHED:
                assert "consumes it" in reading or "no caller" in reading, (
                    f"{row['name']} is published with no consumer and its gloss "
                    f"does not say so: {reading!r}"
                )
            else:
                assert "nothing here publishes it" in reading, (
                    f"{row['name']} is consumed with no publisher and its gloss "
                    f"does not say so: {reading!r}"
                )

    def test_a_matched_row_does_not_say_which_side_is_missing(
        self, population: dict
    ) -> None:
        for row in population["contracts"]:
            if not row["matched"]:
                continue
            reading = row[READING]
            assert "nothing consumes it" not in reading, (
                f"{row['name']} is matched but its gloss says nothing consumes it"
            )
            assert "nothing here publishes it" not in reading, (
                f"{row['name']} is matched but its gloss names an unmatched state"
            )

    def test_the_class_vocabulary_makes_no_claim_a_row_can_contradict(self) -> None:
        """The shared legend stays true of every row that carries it.

        ``CLASSIFICATIONS`` is published as the legend and is assigned before
        consumers are known, so a sentence in it must not assert a fact about
        the row's *consumer* state: a ``runner-invoked`` definition that some
        module does call is still a runner-invoked definition, and a
        ``local-contract`` with no consumer is still defined here. The row's
        own state is appended by ``_row_reading``; the class may not pre-empt
        it.
        """
        for name, sentence in CLASSIFICATIONS.items():
            assert "Matched." not in sentence, (
                f"{name} is assigned before consumers are known, so the legend "
                f"sentence must not claim a row is matched: {sentence!r}"
            )

    def test_every_gloss_is_derived_not_copied(self, population: dict) -> None:
        """A row's gloss must vary with the row, or it is a class label.

        A row that carried its class sentence verbatim could not describe
        anything the class does not already say, which is the defect: the class
        is assigned before consumers are known. Two rows in the *same* state
        correctly read the same - the variation that matters is between states,
        and between the two directions of an unmatched one.
        """
        for row in population["contracts"]:
            assert row[READING] != CLASSIFICATIONS[
                row["classification"]
            ], (
                f"{row['name']} carries its class sentence verbatim, so the "
                "gloss cannot describe anything the class does not already say"
            )

        by_key: dict[tuple[str, str | None], set[str]] = {}
        for row in population["contracts"]:
            key = (row["classification"], row.get("unmatched_reason"))
            by_key.setdefault(key, set()).add(row[READING])
        shared = {key: readings for key, readings in by_key.items() if len(readings) == 1}
        for key in shared:
            others = {
                other
                for other in by_key
                if other[0] == key[0] and other != key
            }
            if not others:
                continue
            assert shared[key] != by_key[next(iter(others))], (
                f"{key} and the other {key[0]} state carry the same gloss, so "
                "the sentence describes the class rather than the row"
            )


class TestTheRowsAnAgentReadsFirst:
    def test_the_leading_findings_do_not_deny_themselves(self, capped: dict) -> None:
        rows = capped["contracts"]
        findings = [r for r in rows[:3] if r["actionable"] and not r["matched"]]
        assert findings, (
            f"the first three shipped rows are {[(r['name'], r['actionable']) for r in rows[:3]]}; "
            "the fixture must lead with a finding, or this asserts nothing"
        )
        for row in findings:
            assert "Matched." not in row[READING], (
                f"{row['name']} is an actionable finding and its own gloss says "
                f"it is matched: {row[READING]!r}"
            )
            assert "a finding" in row[READING], (
                f"{row['name']} is actionable and its gloss never says so: "
                f"{row[READING]!r}"
            )

    def test_both_unmatched_directions_reach_a_shipped_row(self, capped: dict) -> None:
        reasons = {r.get("unmatched_reason") for r in capped["contracts"]}
        assert UNMATCHED_PUBLISHED in reasons, (
            "published-without-consumer is the card's first direction and no "
            "shipped row carries it"
        )
        assert UNMATCHED_CONSUMED in reasons, (
            "consumed-without-publisher is the card's second direction and no "
            "shipped row carries it"
        )
