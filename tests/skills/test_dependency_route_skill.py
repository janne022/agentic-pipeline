"""Contract tests for the dependency-route gate in the pipeline skills (t_be0c5375).

The card's behaviour half: "research → validate → ask Janne → wait" must be a
mandatory step in the planner's and workers' skill contracts, for backend AND
frontend, with a written record of the answer. These tests pin the load-bearing
parts mechanically; prose quality is reviewed by humans, offsets and tokens are
pinned here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INTAKE = ROOT / "skills" / "pipeline-intake" / "SKILL.md"
WORKER = ROOT / "skills" / "pipeline-worker" / "SKILL.md"

POPULARITY_STATES = ("popular", "below-threshold", "unverified")
ROUTE_VALUES = ("package", "self_implemented")


def _body(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(r"\n---\n", text[4:])
    assert match, f"missing frontmatter delimiter in {path}"
    return text[4 + match.end():]


def _section(body: str, heading: str) -> str:
    """The text of one `###` section, up to the next `###`/`##` heading."""
    start = body.index(heading)
    rest = body[start + len(heading):]
    end = re.search(r"\n###? ", rest)
    return rest[: end.start()] if end else rest


def test_intake_has_dependency_route_step_before_decomposition() -> None:
    """The only mechanical part of 'ask before we begin': locate the headings."""
    body = _body(INTAKE)
    dep = re.search(r"^### 1b\. Settle the dependency route", body, re.MULTILINE)
    decompose = re.search(r"^### 2\. Decompose by independently shippable behavior", body, re.MULTILINE)
    assert dep, "intake skill lost the 'Step 1b — settle the dependency route' section"
    assert decompose, "intake skill lost the decomposition section"
    assert dep.start() < decompose.start(), (
        "the dependency-route step must appear BEFORE the decomposition step"
    )


@pytest.mark.parametrize(
    ("path", "label"),
    [(INTAKE, "pipeline-intake"), (WORKER, "pipeline-worker")],
)
def test_both_skills_name_all_three_popularity_states_and_both_routes(
    path: Path, label: str
) -> None:
    body = _body(path)
    for state in POPULARITY_STATES:
        assert f"`{state}`" in body, f"{label}: missing popularity state {state}"
    for route in ROUTE_VALUES:
        assert f"`{route}`" in body, f"{label}: missing route value {route}"


@pytest.mark.parametrize(
    ("path", "label"),
    [(INTAKE, "pipeline-intake"), (WORKER, "pipeline-worker")],
)
def test_step_names_npm_in_the_same_breath_as_python(path: Path, label: str) -> None:
    """D-S6: frontend is explicitly in scope — pypi and npm together, or neither."""
    body = _body(path)
    if path is INTAKE:
        section = _section(body, "### 1b. Settle the dependency route")
    else:
        section = _section(body, "### 1. Branch per task; PR is the only delivery path")
    assert "npm" in section and "pypi" in section.lower() or (
        "npm" in section and "pyproject.toml" in section
    ), f"{label}: the dependency step must name the Python and npm sides together"


@pytest.mark.parametrize(
    ("path", "label"),
    [(INTAKE, "pipeline-intake"), (WORKER, "pipeline-worker")],
)
def test_no_skill_hardcodes_toolchain_defaults_as_prose(
    path: Path, label: str
) -> None:
    """D-S7 drift guard: defaults live in the manifest `conventions:` block.

    A later PR will otherwise 'helpfully' re-inline 'always use pnpm/uv/aspire'
    into these skills, and the two skills will drift. The skills must POINT at
    the manifest; they must not prescribe the defaults as prose.
    """
    body = _body(path)
    assert "conventions:" in body, f"{label}: must reference the manifest conventions block"
    # The manifest (currently absent — the block ships with t_ef540eb0) is the
    # single source of truth; the skill states the honest fallback, it does not
    # inline the defaults:
    for default in ("always use pnpm", "always use uv", "always use aspire"):
        assert default not in body, f"{label}: hardcoded toolchain default prose: {default}"


@pytest.mark.parametrize(
    ("path", "label"),
    [(INTAKE, "pipeline-intake"), (WORKER, "pipeline-worker")],
)
def test_step_states_the_record_file_and_the_card_body_rule(
    path: Path, label: str
) -> None:
    body = _body(path)
    assert ".hermes/deps/" in body, f"{label}: must name the record file location"
    assert "card body" in body, f"{label}: the answer must be written into the card body"


def test_intake_states_one_question_per_feature() -> None:
    body = _body(INTAKE)
    section = _section(body, "### 1b. Settle the dependency route")
    assert "once per feature" in section, "D-S4: one question per feature, not per package"


def test_worker_preflight_states_the_no_reask_rule() -> None:
    body = _body(WORKER)
    section = _section(body, "### 1. Branch per task; PR is the only delivery path")
    assert "before the first code commit" in section
    assert "does not re-ask" in section, (
        "a card with a settled route must NOT re-ask on retry (reclaim-safety cuts both ways)"
    )


def test_intake_names_the_popularity_evidence_sources() -> None:
    body = _body(INTAKE)
    section = _section(body, "### 1b. Settle the dependency route")
    assert "api.npmjs.org" in section, "D-S6: name the npm popularity evidence source"
    assert "popularity.state" in section
    assert "thresholds are configured policy" in section, (
        "D-S3: wherever a count appears, the skill must say the threshold is policy"
    )


def test_intake_falsification_record_reader_contract() -> None:
    """A reader following the step must be able to recognise an incomplete card.

    The falsification record in the PR body quotes the paragraph that makes a
    proposal without a record recognisably incomplete; this test pins that the
    paragraph exists in the skill itself and is stronger than the word 'complete'.
    """
    body = _body(INTAKE)
    section = _section(body, "### 1b. Settle the dependency route")
    assert ".hermes/deps/" in section and "popularity.state" in section
    assert "is incomplete" in section
    # The incompleteness must be tied to the record, not merely asserted:
    assert "without a record whose `popularity.state`" in section


def test_word_budgets_and_no_host_paths() -> None:
    for path in (INTAKE, WORKER):
        body = _body(path)
        assert len(body.split()) <= 2_500, path.name
        assert "/home/" not in body
