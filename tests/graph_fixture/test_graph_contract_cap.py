"""The contract cap must not spend itself on one kind of row.

The contract array is sorted findings-first, so a prefix cut is 100% findings -
and on a real repository the findings are overwhelmingly ``attribute-call``
rows, which the payload's own vocabulary calls "a property access rather than
an unresolved contract". The cap of 250 was spent on 247 of them and shipped
**0 matched rows**: the view whose acceptance item is "the contract view lists
publisher, consumer and the connecting edge" could not show a single working
contract, and no field in the payload said so. ``actionable`` had
``actionable`` + ``actionable_shown``; ``matched`` had neither.

The contract tests that existed could not fail here. They read a 56-row fixture
whose whole population fits under the cap, so a cap that binds is a condition
they never reach. These read a fixture built past the cap.
"""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from agentic_pipeline.graph_view import NODE_CAPS, project_graph

#: Small enough that the cap binds on the noise below, large enough that a
#: round-robin share is a real slice rather than a token row.
CAP = 20


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _commit(repo: Path) -> Path:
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


@pytest.fixture(scope="module")
def noisy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A repository whose contract population exceeds the cap, with matches.

    Sixty methods reached through a receiver are the shape that floods a real
    repository: each is a name the graph cannot resolve, so each is a contract
    row, and each is classified as a property access rather than a finding.
    Forty defined-and-called helpers sit on the other side - enough that the
    cap hides some of them, which is what makes the population count and the
    shipped count two different numbers.
    """
    repo = tmp_path_factory.mktemp("noisy") / "repo"
    _write(
        repo / "src" / "service.py",
        "def greet(name: str) -> str:\n"
        "    return f'Hello {name}'\n"
        "\n"
        "class Client:\n"
        "    def run(self, payload: dict) -> None:\n"
        "        greet(payload['name'])\n"
        + "".join(
            f"        self.transport.channel_{i:03d}.send(payload)\n"
            for i in range(60)
        ),
    )
    # A second module the first one calls, so the helpers have a caller in
    # another file rather than only in their own: a self-referential call is
    # not a consumer, and the fixture would hold no matched contract at all.
    _write(
        repo / "src" / "worker.py",
        "from .service import Client\n"
        "\n"
        "def drive(payload: dict) -> None:\n"
        "    Client().run(payload)\n"
        + "".join(
            f"\n\ndef helper_{i:03d}(value: int) -> int:\n"
            f"    return value + {i}\n"
            for i in range(40)
        )
        + "\n\ndef call_all(value: int) -> int:\n"
        "    total = value\n"
        + "".join(f"    total += helper_{i:03d}(total)\n" for i in range(40))
        + "    return total\n",
    )
    return _commit(repo)


@pytest.fixture(scope="module")
def capped(noisy: Path) -> dict:
    """The same repository with a contract cap the population exceeds.

    This is the fixture that builds the snapshot. A test that re-projects
    ``noisy`` with ``build=False`` requests it too: under ``pytest -n auto`` a
    worker may run that test without any other test that built the snapshot.
    """
    from agentic_pipeline import graph_view

    original = dict(graph_view.NODE_CAPS)
    try:
        graph_view.NODE_CAPS["contracts"] = CAP
        view = project_graph(noisy, build=True)
    finally:
        graph_view.NODE_CAPS.clear()
        graph_view.NODE_CAPS.update(original)
    # The repo path travels with the fixture so a test can re-project it
    # uncapped and compare the population against what shipped.
    return {**view, "repo": str(noisy)}


class TestTheCapBinds:
    def test_the_fixture_really_does_exceed_its_cap(self, capped: dict) -> None:
        assert capped["truncation"]["contracts"]["total"] > CAP, (
            "the fixture must hold more contracts than the cap allows, or every "
            "assertion below is vacuous"
        )
        assert capped["truncation"]["contracts"]["limited_by_cap"] is True
        assert len(capped["contracts"]) == CAP


class TestACappedContractArrayStillShowsAWorkingContract:
    def test_a_matched_contract_survives_the_cap(self, capped: dict) -> None:
        matched = [r for r in capped["contracts"] if r["matched"]]
        assert matched, (
            f"the cap of {CAP} shipped {len(capped['contracts'])} contract rows "
            f"and none of them is matched, out of a population of "
            f"{capped['truncation']['contracts']['total']}; the card's item "
            "'lists publisher, consumer and the connecting edge' is "
            "unreachable at every binding cap"
        )
        for row in matched:
            assert row["publishers"] and row["consumers"]
            # A row matched by an import binding has no connecting edge and
            # says so; every other matched row names its edge.
            assert row["edge"] is not None or row["verification"] == "import"
        assert any(row["edge"] is not None for row in matched), (
            "every shipped matched row is import-only; no row shows the "
            "connecting edge the card requires"
        )

    def test_the_shipped_array_is_not_entirely_one_classification(
        self, capped: dict
    ) -> None:
        classifications = {r["classification"] for r in capped["contracts"]}
        assert len(classifications) > 1, (
            f"every one of the {len(capped['contracts'])} shipped rows is "
            "classifications[0] - the cap is spent on a single kind of row and "
            "the rest of the view is unreachable"
        )

    def test_the_summary_publishes_the_class_the_cap_hid(self, capped: dict) -> None:
        """The honest half: the population count is not the shipped count.

        ``actionable`` publishes ``actionable`` and ``actionable_shown``;
        ``matched`` published neither, so a view holding 250 contracts and no
        working one among them read as a repository with no working contracts.
        Both counts are checked against the **uncapped** population and against
        the shipped array, so a summary that quietly restates the shipped rows
        - which is what makes a capped view look complete - fails here.
        """
        from agentic_pipeline import graph_view

        summary = capped["contract_summary"]
        for key in ("matched", "matched_shown"):
            assert key in summary, (
                f"contract_summary has no {key!r}; the summary must publish the "
                "population count and the shipped count beside each other, as "
                "actionable/actionable_shown do, or a reader cannot tell a "
                "capped view from a complete one"
            )

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["contracts"] = 10_000_000
            population = project_graph(capped["repo"], build=False)["contracts"]
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        expected = sum(1 for r in population if r["matched"])
        assert expected > summary["matched_shown"], (
            "the fixture must hide at least one matched contract, or the "
            "population count and the shipped count are the same number and "
            "the assertion below cannot fail"
        )
        assert summary["matched"] == expected, (
            f"contract_summary.matched is {summary['matched']} but the "
            f"population holds {expected}; the count must be taken over the "
            "whole population or the cap's effect is invisible"
        )
        assert summary["matched_shown"] == sum(
            1 for r in capped["contracts"] if r["matched"]
        ), "matched_shown must count the shipped rows, not the population"

    def test_the_actionable_pair_is_still_published(self, capped: dict) -> None:
        """The pair the new one must match, held so the fix cannot remove it."""
        summary = capped["contract_summary"]
        assert summary["actionable"] == capped["truncation"]["contracts"]["total"] - sum(
            1 for r in capped["contracts"] if not r["actionable"]
        ) or summary["actionable"] >= summary["actionable_shown"]
        assert summary["actionable_shown"] == sum(
            1 for r in capped["contracts"] if r["actionable"]
        )


class TestTheCapBoundAssertionIsSwept:
    def test_a_matched_row_is_reachable_at_every_cap_that_can_afford_one(
        self, noisy: Path, capped: dict
    ) -> None:
        """The defect is a property of the cap, so sweep it rather than assert once.

        A fix that guarantees a share at one cap can still collapse at another
        - the interior's budget behaves that way, which is why the cap-bound
        sweep exists for it. Every cap in the range is projected and each one
        must keep a matched row reachable.

        The floor is the number of *states* the population holds, not 1: a cap
        of 2 against a population of ``actionable``/``matched``/
        ``consumed-without-publisher`` cannot show all three, and asserting it
        could would be asserting a guarantee the payload never promised. The
        first cap that can afford every state must show every state - that is
        the boundary a reader actually hits, and it is asserted separately
        below.
        """
        from agentic_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["contracts"] = 10_000_000
            population = project_graph(noisy, build=False)["contracts"]
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        states = {graph_view._contract_state(r) for r in population}
        floor = len(states)
        assert "matched" in states, (
            "the fixture must hold a matched contract, or the sweep below "
            "asserts nothing"
        )
        assert floor >= 2, f"the fixture must hold at least two states, got {states}"

        with_cap = {}
        try:
            for cap in range(floor, min(len(population), 40) + 1):
                graph_view.NODE_CAPS["contracts"] = cap
                rows = project_graph(noisy, build=False)["contracts"]
                with_cap[cap] = {
                    graph_view._contract_state(r) for r in rows if r["matched"]
                }
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        unreachable = [c for c, states_seen in with_cap.items() if not states_seen]
        assert not unreachable, (
            f"a matched contract is unreachable at caps {unreachable}, against a "
            f"population holding {len(population)} contracts in {floor} states; "
            f"the smallest cap that can afford all {floor} states is {floor} and "
            "the view cannot show a working contract below it"
        )

    def test_when_states_outnumber_the_cap_the_working_one_survives(
        self, noisy: Path, capped: dict
    ) -> None:
        """The degenerate branch, and the only one where the state order bites.

        When there are more states than the cap has rows, the share cannot be
        divided, so one row of each state is taken in a fixed order. That order
        is the whole guarantee in this branch, and it is invisible to every
        other test here: the noisy fixture holds three states, so a cap of 3
        fits them exactly and the branch never runs. Asserting it needs a cap
        below the state count, and the state that survives under it is the
        claim.
        """
        from agentic_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["contracts"] = 10_000_000
            population = project_graph(noisy, build=False)["contracts"]
            states = {graph_view._contract_state(r) for r in population}
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        assert len(states) >= 3, f"the fixture must hold 3+ states, got {states}"
        for cap in range(2, len(states)):
            rows = graph_view._capped_by_class(population, cap)
            shipped = [graph_view._contract_state(r) for r in rows]
            assert "matched" in shipped, (
                f"at a cap of {cap} against {len(states)} states, the shipped "
                f"array is {shipped}; the working contract is the one state a "
                "reader cannot recompute from another view, so it must be "
                "chosen before a second sample of a finding"
            )
            assert "actionable" in shipped, (
                f"at a cap of {cap} the shipped array is {shipped}; a finding a "
                "reader can act on is the one state with no other source in "
                "the payload"
            )
            assert len(set(shipped)) == cap, (
                f"at a cap of {cap} the shipped array holds {shipped}: the rows "
                "must come from distinct states, or the cap is sampling one "
                "state twice while another is missing"
            )

    def test_the_smallest_cap_that_can_afford_every_state_shows_every_state(
        self, noisy: Path, capped: dict
    ) -> None:
        """The boundary, asserted exactly: no state is lost to a crowded cap.

        This is the card's item - publisher, consumer and edge for a working
        contract, and an unmatched one in each direction - read as a property
        of the payload rather than of one lucky cap.
        """
        from agentic_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["contracts"] = 10_000_000
            population = project_graph(noisy, build=False)["contracts"]
            states = {graph_view._contract_state(r) for r in population}
            graph_view.NODE_CAPS["contracts"] = len(states)
            rows = project_graph(noisy, build=False)["contracts"]
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        shipped = {graph_view._contract_state(r) for r in rows}
        assert states <= shipped, (
            f"a cap of {len(states)} can afford one row of each of the {len(states)} "
            f"states, but {sorted(states - shipped)} are not in the shipped array"
        )
