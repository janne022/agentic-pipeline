"""Contract tests for the user-request lane (t_72317817).

Two halves:

1. The lane rule in `pipeline-intake`: D-L1 (one question picks the lane),
   D-L2 (the `tenant: janne-decision` queue and its limits), D-L3 (a decision
   is not a wall), and the worked examples in `references/request-lane.md`.
2. D-L5, the soul-line mechanism: every skill shipped in this repo must be
   referenced in at least one profile soul. The live half is env-gated
   (`$HERMES_PROFILE_ROOT`), so CI on a runner with no profiles skips it
   deliberately; a fixture proves the check fails when a reference is missing.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INTAKE = ROOT / "skills" / "pipeline-intake" / "SKILL.md"
REFERENCE = ROOT / "skills" / "pipeline-intake" / "references" / "request-lane.md"

SECTION_HEADING = "### 1d. Route a request to its lane"
DELIBERATION_HEADING = "### 1c. Pend a DECISION card to the deliberation lane"
DECOMPOSE_HEADING = "### 2. Decompose by independently shippable behavior"
PROFILE_ROOT_ENV = "HERMES_PROFILE_ROOT"
SKIP_REASON = (
    f"{PROFILE_ROOT_ENV} is unset or absent, so there are no profile souls to "
    "check references against; set it to the directory that holds the worker "
    "profile directories to enable this check on a host that has them"
)

# The three asks @user made that route to this lane (card t_72317817), pinned by
# a distinctive fragment each so prose rewording cannot quietly drop an example.
WORKED_EXAMPLE_QUOTES = (
    "stuff like deciding packages or when to migrate",
    "messages, websockets",
    "the type of architecture it would want",
)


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
def lane_section() -> str:
    return _flat(_section(_body(INTAKE), SECTION_HEADING))


# --- part 1: the lane rule in the intake skill ------------------------------


def test_lane_sits_between_deliberation_and_decomposition() -> None:
    """The lane is a step of the routing order, not a sidebar."""
    body = _body(INTAKE)
    deliberation = body.index(DELIBERATION_HEADING)
    heading = body.index(SECTION_HEADING)
    decompose = body.index(DECOMPOSE_HEADING)
    assert deliberation < heading < decompose, (
        "the request-lane section must sit after 1c (deliberation) and before "
        "step 2 (Decompose)"
    )


def test_d_l1_is_one_question_and_the_no_invent_rule(lane_section: str) -> None:
    assert (
        "can I write this card's acceptance criteria without asking Janne anything?"
        in lane_section
    )
    assert "Never invent the spec to avoid sitting in a lane" in lane_section
    assert "`triage`" in lane_section
    assert "`block_kind: needs_input`" in lane_section


def test_d_l2_names_the_queue_and_the_no_edit_tenant_limit(lane_section: str) -> None:
    assert "`tenant: janne-decision`" in lane_section
    assert "hermes kanban list --tenant janne-decision" in lane_section
    assert "does not filter on `tenant`" in lane_section, (
        "the rule must say why the label is safe only on a blocked card"
    )
    assert "`hermes kanban edit --tenant`" in lane_section
    assert "`kanban_create(tenant=...)`" in lane_section


def test_d_l3_separates_a_decision_from_a_wall(lane_section: str) -> None:
    assert "tag only `needs_input`" in lane_section
    assert "`capability`" in lane_section
    assert "dependency wait" in lane_section


def test_d_l5_rule_is_named_and_points_at_the_check(lane_section: str) -> None:
    assert "one reference line" in lane_section
    assert "tests/skills/test_soul_references.py" in lane_section


def test_reference_covers_all_three_lanes_and_the_three_worked_examples() -> None:
    flat = _flat(REFERENCE.read_text(encoding="utf-8"))
    for lane in ("triage", "needs_input", "a card with its own contract"):
        assert lane in flat, f"reference does not demonstrate the {lane!r} lane"
    for quote in WORKED_EXAMPLE_QUOTES:
        assert quote in flat, f"reference lost the worked example: {quote!r}"
    assert "hermes kanban list --tenant janne-decision" in flat


def test_reference_marks_the_architecture_default_proposed_not_accepted() -> None:
    """A default the planner invented is the failure this whole lane removes."""
    flat = _flat(REFERENCE.read_text(encoding="utf-8"))
    assert "vertical-slice" in flat
    assert "`status: proposed`" in flat
    assert "`accepted`" in flat
    assert "Ask" in flat, "the rule must be to ask, not to assume a default"


# --- part 2: D-L5, the soul-line mechanism ----------------------------------

SKILLS_DIR = ROOT / "skills"


def repo_skill_names() -> list[str]:
    """Every skill shipped in this repository, by directory name."""
    return sorted(p.parent.name for p in SKILLS_DIR.glob("*/SKILL.md"))


def soul_texts(root: Path) -> list[str]:
    """The SOUL.md of every profile under the profile root, as text."""
    return [
        soul.read_text(encoding="utf-8") for soul in sorted(root.glob("*/SOUL.md"))
    ]


def missing_soul_references(root: Path) -> list[str]:
    """Shipped skills with no reference in ANY profile soul under `root`.

    This is the D-L5 check: a capability whose profile souls never name it is one
    an agent will not know to load. A skill used by a profile it is not installed
    to (e.g. pipeline-intake — installed on workers, loaded by the planner) still
    counts as referenced; the reference that matters is the one an agent reads.
    Returns the offending names so the caller can fail loudly and name them.
    """
    texts = soul_texts(root)
    return [
        skill for skill in repo_skill_names() if not any(skill in text for text in texts)
    ]


def test_soul_check_flags_a_skill_with_no_reference_anywhere(tmp_path: Path) -> None:
    """The fixture: the check must name a skill no soul mentions (red before fix).

    The profile root here is synthetic, so this proves the mechanism without
    depending on the live install.
    """
    root = tmp_path / "profiles"
    for profile in ("backend-worker", "frontend-worker", "qa-judge"):
        (root / profile).mkdir(parents=True)
        (root / profile / "SOUL.md").write_text(f"# {profile}\n", encoding="utf-8")
    (root / "backend-worker" / "SOUL.md").write_text(
        "# Backend\n\nLoad `pipeline-worker`.\n", encoding="utf-8"
    )

    missing = missing_soul_references(root)
    assert "pipeline-worker" not in missing, (
        "a skill named in a soul must not be reported missing"
    )
    assert "gatekeeper" in missing, (
        "the check must name a shipped skill no soul references"
    )


def test_every_shipped_skill_is_referenced_in_a_profile_soul() -> None:
    """The live half: on a host with profiles, every shipped skill has a line."""
    raw = os.environ.get(PROFILE_ROOT_ENV)
    root = Path(raw) if raw else None
    if root is None or not root.is_dir():
        pytest.skip(SKIP_REASON)
    assert root is not None  # narrowed for type checkers; the skip guards it

    missing = missing_soul_references(root)
    assert not missing, (
        f"shipped skills with no reference in any profile soul: {missing}. A "
        "capability ships with a soul line, or the profile that uses it never "
        "learns it exists (D-L5)."
    )
