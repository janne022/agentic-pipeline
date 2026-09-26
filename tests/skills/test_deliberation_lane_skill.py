"""Contract tests for the deliberation-lane convention in the intake skill (t_975a6d4b).

The card's behaviour half: the deliberation lane that ran for real on board card
t_9e2c26d0 (comments 326-327) is now a documented convention in the intake skill.
These tests pin the load-bearing parts mechanically; prose quality is reviewed by
humans, offsets and tokens are pinned here. Markers are matched against a
whitespace-normalized rendition of the body/section, so prose line-wrapping
cannot silence a pin.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INTAKE = ROOT / "skills" / "pipeline-intake" / "SKILL.md"

WORKED_EXAMPLE_CARD = "t_9e2c26d0"
WORKED_EXAMPLE_THREAD = "comment thread 326" + "\u2013" + "327"
OWNER_SKILL = "deliberative-recommendation"  # g0:allow:secrets t_975a6d4b
SECTION_HEADING = "### 1c. Pend a DECISION card to the deliberation lane"

# t_975a6d4b intake refusals, phrased as what must be readable in the skill text:
REFUSAL_MARKERS = {
    "consult-agreement": "Refuse a consult asking \"do you agree?\"",
    "adversarial-waiver": "not waivable by the seed",
    "settled-evidence": "already settled by executed evidence",
    "accepted-mark": "marks anything `accepted`",
}
MEASURED_MARKERS = {
    "delegate": "`delegate_task` children",
    "fallback": "`hermes -p <profile> -z",
    "no-board-slots": "ZERO board slots",
    "cap-not-raised": "must NOT be raised",
}
VANTAGE_MARKERS = {
    "backend": "backend: what breaks",
    "researcher": "researcher: outside evidence",
    "qa": "qa: what would pass",
    "frontend": "frontend: the user path",
}


def _body(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(r"\n---\n", text[4:])
    assert match, f"missing frontmatter delimiter in {path}"
    return text[4 + match.end():]


def _flat(text: str) -> str:
    """Collapse every whitespace run (line wraps included) to a single space."""
    return re.sub(r"\s+", " ", text)


def _section(body: str, heading: str) -> str:
    """The text of one `###` section, up to the next `###`/`##` heading."""
    start = body.index(heading)
    rest = body[start + len(heading):]
    end = re.search(r"\n###? ", rest)
    return rest[: end.start()] if end else rest


@pytest.fixture(scope="module")
def intake_body() -> str:
    return _body(INTAKE)


@pytest.fixture(scope="module")
def lane_section() -> str:
    return _section(_body(INTAKE), SECTION_HEADING)


def test_lane_is_a_section_inside_intake_procedure_before_decomposition(
    intake_body: str,
) -> None:
    """The convention lives as a step of the routing order, not a sidebar.

    A planner reading the intake steps top-to-bottom must hit the lane before
    decomposition, or decision cards can be decomposed before they are refused.
    """
    heading = intake_body.index(SECTION_HEADING)
    procedure = intake_body.index("## Intake Procedure")
    decompose = intake_body.index("### 2. Decompose by independently shippable behavior")
    assert procedure < heading < decompose, (
        "the deliberation-lane section must sit inside '## Intake Procedure', "
        "after step 1b and before step 2 (Decompose)"
    )


def test_lane_names_the_sequence_the_card_ran(lane_section: str) -> None:
    """Point 1: seed spike -> consults -> adversarial pass -> synthesis."""
    flat = _flat(lane_section)
    for token in ("seed spike", "vantage-point consults", "adversarial pass", "synthesis"):
        assert token in flat, f"missing sequence token: {token}"


def test_lane_names_the_owner_skill_without_copying_its_content(
    lane_section: str, intake_body: str
) -> None:
    """The planner profile's skill owns the room's procedure; this skill points at it.

    Pinned in two directions: the section must name the skill and say WHY it is
    not copied here, and the body must not carry any of its distinctive content.
    """
    assert OWNER_SKILL in lane_section
    assert "planner profile" in _flat(lane_section)
    assert "software-development skills" in _flat(lane_section)
    assert "do not move or copy it here" in _flat(lane_section)
    # No borrowing of its distinctive framing or filters (the vantage-point
    # table is named as the owner skill's possession; that is attribution,
    # not a copy — the next test pins it):
    for borrowed in (
        "meeting not vote", "team meeting", "the loudest participant",
        "echo chamber",
    ):
        assert _flat(borrowed) not in _flat(intake_body), (
            f"deliberative-recommendation content leaked: {borrowed}"
        )


def test_lane_points_at_the_worked_example_thread(lane_section: str) -> None:
    """The demonstration run is named by card and by comment thread."""
    flat = _flat(lane_section)
    assert f"`{WORKED_EXAMPLE_CARD}`" in lane_section
    assert WORKED_EXAMPLE_THREAD in flat
    assert "the demonstration run this section formalizes" in flat


def test_lane_mechanism_is_the_measured_one(intake_body: str) -> None:
    """Points 2/3: the measured mechanism with its costs, not a mechanism sketch.

    New delegates or a new timer invalidate the numbers and must update this
    skill - the pins are on the numbers of record, not on stylistic wording.
    """
    flat = _flat(intake_body)
    for marker in MEASURED_MARKERS.values():
        assert _flat(marker) in flat, f"missing measured-marker: {marker}"
    assert "33s and 111s" in flat, "consult timings are part of the measured record"
    assert "2 children per one-shot run" in flat, "delegate budget as measured"
    assert "config.yaml" in flat, "the cap is a configuration fact, named"
    assert _flat("board cards with real `parents` fan-in") in flat, (
        "the degraded mode is consults as board cards"
    )


def test_lane_consults_assigned_by_vantage_point(intake_body: str) -> None:
    """Point 4: each vantage is named with the question its tooling answers."""
    flat = _flat(intake_body)
    for profile, question in VANTAGE_MARKERS.items():
        assert _flat(question) in flat, f"missing vantage marker for {profile}"


def test_lane_states_the_adversarial_and_split_rules(intake_body: str) -> None:
    """Points 5+6: adversarial mandatory + carried verbatim; a split stays a split."""
    section = _flat(_section(intake_body, SECTION_HEADING))
    assert _flat("OPPOSITE case at full strength") in section
    assert "carried" in section and "verbatim" in section
    assert _flat(
        "a split is reported as a split, naming the claim that would resolve it"
    ) in section


def test_lane_marks_nothing_accepted(intake_body: str) -> None:
    """Point 8: the synthesis is advice; janne chooses."""
    flat = _flat(intake_body)
    assert "marks anything `accepted`" in flat
    assert "`status: proposed`" in flat
    assert "until janne chooses" in flat


def test_lane_negatively_requires_no_new_card_kind(intake_body: str) -> None:
    """Point 9: the convention is the mechanism; no card kind is added."""
    flat = _flat(intake_body)
    assert "no `deliberation` kind exists and none is added anywhere" in flat
    assert "no card kind is added" in flat
    # The shape of the prohibition a future PR would 'helpfully' soften:
    assert "_deliberation_" not in intake_body
    assert '"deliberation"' not in intake_body and "`deliberation` kind" in flat


def test_lane_refusals_are_collected_in_one_labelled_rule_list(lane_section: str) -> None:
    """Points 4/5/7 refuse BEFORE consults go out, and the refusal has a mechanic.

    An intake refusal means: send no consult, re-route nothing — post the ruling
    on the card and the card stays with the planner. That consequence closes the
    section, so nothing downstream reads the refusal as optional.
    """
    flat = _flat(lane_section)
    assert _flat("Intake refusals (mechanical, before any consult goes out):") in flat
    for marker in REFUSAL_MARKERS.values():
        assert _flat(marker) in flat, f"missing refusal marker: {marker}"
    assert flat.rstrip().endswith(
        "the ruling is posted on the card, and the card stays with the planner."
    ), "the consequence of refusing at intake must close the section"


def test_lane_bounded_cost_refuses_the_room_as_theatre(lane_section: str) -> None:
    """Point 7 bounds the burn: a settled question gets no panel."""
    flat = _flat(lane_section)
    assert _flat("the room is refused as theatre") in flat
    assert "already settled by executed evidence" in flat
    assert "an executed command's exit code" in flat, (
        "the refusal must name what counts as executed evidence, not just say 'settled'"
    )
    assert _flat("a record file the room would only restate") in flat
