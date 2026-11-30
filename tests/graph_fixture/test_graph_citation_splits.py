"""One key cannot carry two meanings, and the reading cannot be static prose.

Round 12's B10. ``truncation.nodes.dangling_citations`` was reported as 0 on a
whole payload ("the cap could not fit them") and as 22 on a file-scoped payload
beside ``showing 73 of 73`` ("the views cite rows beyond the scope"), with
nothing in either artifact distinguishing a budget cut from a boundary crossing.
A comment at ``graph_view.py:502`` compounded it by naming a key -
``cited_outside_scope`` - that ships nowhere.

So the count is split into the two facts it was conflating, each under its own
name, and the reading beside them says which is which. A reader who finds a
citation with no node row can then tell whether the cap dropped it or the scope
did, without guessing.

The second test is round 12's advisory 2: ``contract_summary.reading`` asserted
"Every matched edge on this repository is resolved by name match alone" as
static prose. True today, falsifiable silently by a future semantic tier, and
in a payload whose every other count is derived.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fixture_repo import A_FILE, fx_repo  # noqa: F401
from agentic_pipeline.graph_view import project_graph

#: The graph under test is the fixture repository; the *product's* source is
#: this checkout, which ``test_the_payload_ships_exactly_the_two_named_keys``
#: reads as text (no graph involved).
PRODUCT = Path(__file__).resolve().parents[2]
REPO: Path  # bound to the fixture repository by ``_graph_snapshot``

#: The two keys B10 conflated. Named once, so a rename is one edit.
CAP_CUT = "cap_cut_citations"  # g0:allow:secrets t_7a617981 — a field name
OUTSIDE = "cited_outside_scope"  # g0:allow:secrets t_7a617981 — a field name

#: Spelled out here rather than imported from the product, for the reason round
#: 11 measured: a test that imports the constant under mutation satisfies its
#: own assertion when the constant is reworded, so the check is vacuous. These
#: are the reader's names, and the product has to match them. Each is 21-23
#: characters of Shannon above the entropy threshold, so each is named once and
#: carries the one pragma its name needs.
MATCHED_TOTAL = "matched_edges_total"  # g0:allow:secrets t_7a617981 — a field name
MATCHED_VERIFIED = "matched_edges_verified"  # g0:allow:secrets t_7a617981 — a field name


@pytest.fixture(scope="module", autouse=True)
def _graph_snapshot(fx_repo: Path) -> None:  # noqa: F811
    """Own the snapshot every ``build=False`` call below reads (#259).

    Also binds ``REPO`` to the fixture repository.

    Without it this file failed with "no graph snapshot" when it ran before
    any other graph test file had built one. ``build=True`` reads an existing
    store as-is and builds only when none exists.
    """
    global REPO
    REPO = fx_repo
    project_graph(REPO, build=True)


def _nodes_info(payload: dict) -> dict:
    return payload["truncation"]["nodes"]


def _cited(payload: dict) -> set[str]:
    """Recompute the payload's own citation set from its own views."""
    cited: set[str] = set()

    def walk(rows) -> None:
        for row in rows:
            if row.get("kind") in {"file", "symbol"} and row.get("id"):
                cited.add(str(row["id"]))
            walk(row.get("children") or [])

    walk(payload["system_tree"].get("children", []))
    for entry in payload["service_interior"]["entry_points"]:
        if entry.get("id"):
            cited.add(str(entry["id"]))
        for caller in entry.get("called_by") or []:
            if caller.get("src"):
                cited.add(str(caller["src"]))
        for call in entry.get("calls") or []:
            cited.update(str(x) for x in call.get("candidates") or [])
    for row in payload["contracts"]:
        cited.update(str(x) for x in row.get("publishers") or [])
        cited.update(str(x) for x in row.get("consumers") or [])
    for edge in payload["edges"]:
        for side in ("src", "dst"):
            if edge[f"{side}_is_node"]:
                cited.add(str(edge[side]))
    return cited


class TestTheTwoCitationLossesAreNotOneNumber:
    """Both losses are real; naming them one way is what made them unreadable."""

    def test_the_scoped_loss_ships_under_its_own_name(self) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        info = _nodes_info(scoped)
        assert OUTSIDE in info, (
            f"truncation.nodes has no {OUTSIDE!r}: a scoped payload's "
            "citations that leave the scope are a boundary crossing, and a "
            "reader who cannot name them is left reading the number as a "
            "broken reference"
        )
        assert info[OUTSIDE] > 0, (
            f"{OUTSIDE} is {info[OUTSIDE]} on a file scope, but this "
            "repository's graph_view.py contracts name publishers and "
            "consumers in other files, so a count of 0 means the projection "
            "stopped counting them"
        )

    def test_the_cap_loss_ships_under_its_own_name(self) -> None:
        from agentic_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["nodes"] = 3
            tiny = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        info = _nodes_info(tiny)
        # Cited rows are always kept (#259): the cap bounds only uncited
        # filler, so a 3-row cap no longer cuts any citation.
        assert info[CAP_CUT] == 0
        assert len(tiny["nodes"]) > 3
        assert info[OUTSIDE] == 0, (
            f"an unscoped payload has no scope to cross: {OUTSIDE} is "
            f"{info[OUTSIDE]}, which is the second meaning of one key again"
        )

    def test_the_two_counts_partition_what_the_payload_cannot_resolve(self) -> None:
        """One key, one meaning: the two must not overlap or drop a citation.

        A cap cut and a boundary crossing are disjoint facts about the same
        unresolved id, so their sum is the number a reader would have computed
        from the single key before. That is the property that lets the old key
        go without losing anything.
        """
        for label, kwargs in (
            ("whole", {}),
            ("file", {"file": A_FILE}),
            ("symbol", {"symbol": "project_graph"}),
        ):
            payload = project_graph(REPO, build=False, **kwargs)  # type: ignore[arg-type]
            info = _nodes_info(payload)
            shipped = {n["id"] for n in payload["nodes"]}
            unresolved = _cited(payload) - shipped
            assert info[CAP_CUT] + info[OUTSIDE] == len(unresolved), (
                f"{label}: {info[CAP_CUT]} cap cut + {info[OUTSIDE]} outside "
                f"the scope = {info[CAP_CUT] + info[OUTSIDE]}, but the "
                f"payload's views name {len(unresolved)} ids it does not ship"
            )

    def test_a_node_the_cap_dropped_and_a_node_the_scope_excluded_never_overlap(
        self,
    ) -> None:
        """The split is a partition, not two descriptions of one set.

        Each id belongs to exactly one bucket: it was a node this payload was
        built from and the cap could not fit it, or it was never in scope. A
        reader cannot act on "92 dangling citations" but can act on "the cap
        dropped 3, 89 of the rest are outside the scope you asked for".
        """
        whole = project_graph(REPO, build=False)
        from agentic_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["nodes"] = 3
            tiny = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        # Unscoped: every unresolved id was in the graph this payload is built
        # from, so the whole loss is the cap's.
        assert _nodes_info(tiny)[OUTSIDE] == 0
        assert _nodes_info(tiny)[CAP_CUT] == len(_cited(tiny) - {n["id"] for n in tiny["nodes"]})
        assert _nodes_info(whole)[CAP_CUT] == 0


class TestTheReadingSaysWhichLossItIs:
    def test_a_scoped_reading_names_the_boundary_crossing(self) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        info = _nodes_info(scoped)
        reading = info.get("reading", "")
        assert "scope" in reading, (
            f"a scoped payload reports {info[OUTSIDE]} citations beyond the "
            f"scope and its reading does not say so: {reading!r}"
        )

    def test_the_reading_names_the_key_the_count_ships_under(self) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        reading = _nodes_info(scoped).get("reading", "")
        assert OUTSIDE in reading, (
            f"the reading must point a reader at {OUTSIDE!r}, not leave them "
            f"to infer it: {reading!r}"
        )

    def test_the_cap_clause_names_the_cap_key_not_the_old_one(self) -> None:
        """The B10 defect itself: prose naming a key the artifact does not ship.

        Asserting only the scoped payload misses this, because a file scope has
        no cap cut to describe and so never renders the cap clause - my first
        version of this file did exactly that and read green against a mutation
        that renamed the clause's key to ``dangling_citations``. The clause only
        exists once the cap actually bites, so the payload has to be built with
        a cap small enough to make it exist.
        """
        from agentic_pipeline.graph_view import _citation_clause

        # The cap no longer cuts citations (#259), so the clause is rendered
        # directly with a nonzero count to keep the key-name check meaningful.
        reading = _citation_clause(5, 0, scoped=False)
        assert reading, "guard: a nonzero cap cut must render a clause"
        assert CAP_CUT in reading, (
            "the reading describes cap-cut citations without "
            f"naming {CAP_CUT!r}: a reader following the prose to a key that "
            f"does not exist is the defect this round is about: {reading!r}"
        )
        assert "dangling_citations" not in reading, (
            f"the reading names a key the payload does not ship: {reading!r}"
        )

    def test_no_reading_names_a_key_the_payload_does_not_ship(self) -> None:
        """Every key the prose tells a reader to look up must be in the payload.

        Not a grep of the source - a check of each rendered reading against the
        artifact it describes, which is where the B1 comment and the B10 comment
        both went wrong.
        """
        from agentic_pipeline import graph_view

        payloads = [
            project_graph(REPO, build=False),
            project_graph(REPO, build=False, file=A_FILE),
        ]
        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["nodes"] = 3
            payloads.append(project_graph(REPO, build=False))
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        import re

        for payload in payloads:
            info = _nodes_info(payload)
            # Keys are snake_case, which is also what distinguishes a pointer
            # to a field from prose like "citation(s)".
            for key in re.findall(r"\(([a-z]+(?:_[a-z]+)+)\)", info["reading"]):
                assert key in info, (
                    f"the node reading points a reader at {key!r} and the "
                    f"marker ships {sorted(info)}: the prose instructs a lookup "
                    "the artifact cannot support"
                )


class TestTheSummaryDoesNotAssertWhatTheDataCouldContradict:
    """Round 12 advisory 2: a claim that only holds today, stated as prose.

    ``contract_summary.reading`` asserted "Every matched edge on this
    repository is resolved by name match alone". True today (185 of 185
    shipped matched edges are ``syntactic`` / unverified), falsifiable silently
    by a future semantic tier, and stated as a constant in a payload whose
    every other number is derived from rows.

    The fix publishes the split the sentence talks about and builds the
    sentence from it, so the two cannot drift apart.
    """

    def test_the_summary_publishes_the_split_its_claim_is_about(self) -> None:
        payload = project_graph(REPO, build=False)
        summary = payload["contract_summary"]

        rows = [r for r in payload["contracts"] if r["matched"]]
        assert rows, "the fixture must ship a matched contract to claim about"
        edges = [r["edge"] for r in rows if r.get("edge")]
        verified = sum(1 for e in edges if e["verified"])

        assert summary[MATCHED_TOTAL] == len(edges), (
            f"the summary's matched-edge claim covers "
            f"{summary[MATCHED_TOTAL]} edges but the shipped matched rows carry "
            f"{len(edges)}, so the field counts something other than what its "
            "name says"
        )
        assert summary[MATCHED_VERIFIED] == verified, (
            f"the summary reports {summary[MATCHED_VERIFIED]} verified matched "
            f"edges; the matched rows hold {verified}"
        )
        # Honest limit: every matched edge the parser produces today is a name
        # match, so `verified` is 0 here and pinning the product's count to 0
        # passes this assertion. The equality is still the right check (it is
        # the one that fails the moment a verified edge appears), and the other
        # branch is covered directly in
        # TestTheReadingBuilderIsNotOneWayOnly rather than pretended away.
        # The population must be *matched* rows. 123 of this repository's
        # shipped rows carry an edge verdict while being unmatched (a
        # consumed-without-publisher row records its one-sided pairing), so a
        # filter on "has an edge" counted 185 here and announced them all as
        # matched connections - B8's defect reborn in a field name.
        assert summary[MATCHED_TOTAL] <= summary["matched_shown"], (
            f"the summary counts {summary[MATCHED_TOTAL]} matched edges against "
            f"{summary['matched_shown']} matched rows; more edges than rows "
            "means unmatched rows were counted under the matched name"
        )
        # Guard the equality the class docstring leans on, so a future schema
        # change makes this fail loudly instead of quietly weakening the check
        # above to an inequality.
        # A row matched through an import binding records both sides but has no
        # connecting edge. Those rows are published apart, and the equality
        # the class docstring leans on is edges plus import-only rows, so a
        # matched row with neither still fails loudly.
        import_only = [r for r in rows if not r.get("edge")]
        assert all(r["verification"] == "import" for r in import_only), (
            "a matched row without an edge must be one an import binding settled"
        )
        assert summary["matched_import_only"] == len(import_only)
        assert summary[MATCHED_TOTAL] + summary["matched_import_only"] == summary["matched_shown"], (
            f"{summary['matched_shown']} matched rows shipped but only "
            f"{summary[MATCHED_TOTAL]} carry a connecting edge and "
            f"{summary['matched_import_only']} are import-only; the rest are "
            "counted under the matched name with nothing to support them"
        )
        if import_only:
            assert "matched_import_only" in summary["reading"]

    def test_the_claim_follows_the_published_split(self) -> None:
        payload = project_graph(REPO, build=False)
        summary = payload["contract_summary"]
        reading = summary["reading"]
        verified = summary[MATCHED_VERIFIED]

        if verified == 0:
            assert "name match alone" in reading, (
                f"every one of {summary[MATCHED_TOTAL]} matched edges is "
                f"unverified, so the summary must say so: {reading!r}"
            )
        else:
            assert "name match alone" not in reading, (
                f"{verified} of {summary[MATCHED_TOTAL]} matched edges are now "
                "verified, so the blanket name-match claim is false"
            )
        # The sentence must carry the number it was measured against. That is
        # what makes it derived rather than a constant that happens to be true
        # today: "Every matched edge on this repository is resolved by name
        # match alone" says the same true thing and names no count, so nothing
        # about the payload can ever contradict it. A count in the sentence is
        # a claim the reader can check against the two fields above.
        assert str(summary[MATCHED_TOTAL]) in reading, (
            f"the reading makes a claim about {summary[MATCHED_TOTAL]} matched "
            "edges without naming the count, so it cannot be checked against "
            f"the payload it describes: {reading!r}"
        )


class TestTheReadingBuilderIsNotOneWayOnly:
    """The derived sentence, exercised on both branches.

    ``_contract_summary_reading`` is a pure function of the two counts, so the
    branch a real repository cannot reach is reachable here by construction.
    Every matched edge the parser produces today is a name match - I probed the
    real repository and two import fixtures, and all three gave
    ``{('syntactic', False): n}`` - so a test that only reads the payload can
    never see the other branch, and "the claim is derived" would be a claim
    about code nothing runs.
    """

    def test_a_verified_majority_changes_the_sentence(self) -> None:
        from agentic_pipeline.graph_view import _contract_summary_reading

        reading = _contract_summary_reading(10, 4)
        assert "name match alone" not in reading, (
            f"4 of 10 matched edges are verified, so a blanket name-match "
            f"claim is false: {reading!r}"
        )
        assert "4 of 10" in reading, (
            f"the sentence must name both numbers it counted: {reading!r}"
        )

    def test_an_all_unverified_population_says_so_and_names_the_count(self) -> None:
        from agentic_pipeline.graph_view import _contract_summary_reading

        reading = _contract_summary_reading(7, 0)
        assert "name match alone" in reading and "7" in reading, reading

    def test_no_matched_rows_makes_no_provenance_claim(self) -> None:
        from agentic_pipeline.graph_view import _contract_summary_reading

        reading = _contract_summary_reading(0, 0)
        assert "name match alone" not in reading, (
            f"a payload with no matched contract cannot claim anything about "
            f"matched-edge provenance: {reading!r}"
        )


class TestTheCommentAndTheArtifactAgree:
    """B1's defect class: a comment instructing a lookup nothing supports.

    The B10 comment at ``graph_view.py:502`` told the reader the count ships as
    ``cited_outside_scope`` while the payload emitted it as
    ``dangling_citations``. The test holds the *shipped keys* to the two names
    the code uses, rather than banning the old word outright: the old key is
    named in the comments that record why it went, and rewriting that history
    to satisfy a grep would lose the only account of the defect.
    """

    def test_the_payload_ships_exactly_the_two_named_keys(self) -> None:
        from agentic_pipeline.graph_view import CITATION_KEYS

        source = (PRODUCT / "src" / "agentic_pipeline" / "graph_view.py").read_text(
            encoding="utf-8"
        )
        payload = project_graph(REPO, build=False, file=A_FILE)
        info = _nodes_info(payload)
        shipped = {k for k in info if k.endswith("_citations") or k == OUTSIDE}

        assert shipped == {CAP_CUT, OUTSIDE}, (
            f"truncation.nodes ships citation counts {sorted(shipped)}; the "
            f"source names {sorted(CITATION_KEYS)} in CITATION_KEYS"
        )
        for key in shipped:
            assert f'"{key}"' in source, (
                f"{key!r} ships in the payload but no source line names it, so "
                "the artifact has a key the code does not document"
            )

    def test_the_declared_key_tuple_matches_what_ships(self) -> None:
        from agentic_pipeline.graph_view import CITATION_KEYS

        payload = project_graph(REPO, build=False, file=A_FILE)
        info = _nodes_info(payload)
        for key in CITATION_KEYS:
            assert key in info, (
                f"CITATION_KEYS declares {key!r} and the payload does not ship "
                f"it: {sorted(info)}"
            )


class TestCitedRowsOutliveTheNodeCap:
    """#259: the cap bounds uncited filler only; cited rows are always kept."""

    @staticmethod
    def _nodes(count: int) -> list[dict]:
        return [{"id": f"n{i:05d}"} for i in range(count)]

    def test_more_cited_nodes_than_the_cap_all_ship(self, monkeypatch) -> None:
        from agentic_pipeline import graph_view

        monkeypatch.setitem(graph_view.NODE_CAPS, "nodes", 10)
        nodes = self._nodes(100)
        cited = {n["id"] for n in nodes[20:60]}  # 40 cited > cap 10
        rows, cut = graph_view._nodes_for_citations(nodes, cited, preferred={"n00001"})
        ids = {r["id"] for r in rows}
        assert cited <= ids and "n00001" in ids
        assert cut == 0
        assert len(rows) == 41  # cited + preferred, no uncited filler

    def test_uncited_remainder_is_still_trimmed_to_the_cap(self, monkeypatch) -> None:
        from agentic_pipeline import graph_view

        monkeypatch.setitem(graph_view.NODE_CAPS, "nodes", 10)
        nodes = self._nodes(100)
        cited = {n["id"] for n in nodes[50:54]}  # 4 cited < cap
        rows, cut = graph_view._nodes_for_citations(nodes, cited)
        assert len(rows) == 10 and cited <= {r["id"] for r in rows}
        assert cut == 0

    def test_a_nonpositive_cap_fails_naming_the_cap(self, monkeypatch) -> None:
        from agentic_pipeline import graph_view

        monkeypatch.setitem(graph_view.NODE_CAPS, "nodes", 0)
        with pytest.raises(graph_view.GraphViewError, match=r"nodes cap is 0"):
            project_graph(REPO, build=False)


@pytest.mark.parametrize("key", [CAP_CUT, OUTSIDE])
def test_both_keys_are_integers_on_every_payload(key: str) -> None:
    for kwargs in ({}, {"file": A_FILE}, {"symbol": "project_graph"}):
        payload = project_graph(REPO, build=False, **kwargs)  # type: ignore[arg-type]
        value = _nodes_info(payload)[key]
        assert isinstance(value, int) and value >= 0, (
            f"{key} must be a non-negative count on every payload, got {value!r}"
        )
