"""Contract tests for the pipeline intake and worker skills."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
INTAKE = ROOT / "skills" / "pipeline-intake" / "SKILL.md"
WORKER = ROOT / "skills" / "pipeline-worker" / "SKILL.md"
GATEKEEPER = ROOT / "skills" / "gatekeeper" / "SKILL.md"
INSPIRATION = ROOT / "skills" / "frontend-inspiration-sources" / "SKILL.md"

ROUTING_TEMPLATE = """Routing templates (planner copies verbatim; `<...>` substituted per task):

- backend-worker code task: `assignee=\"backend-worker\"`, `skills=[\"pipeline-worker\"]`, `completion_contract=\"<OWNER>/<REPO>\"` (must equal `ci.contract` in the repo's `.apipe/pipeline.yaml`), `parents=[<intake/feature parent>]`, body = numbered acceptance bullets, each independently verifiable.
- frontend-worker: `skills=[\"pipeline-worker\",\"frontend-ux\"]` (frontend-ux extends pipeline-worker, never replaces — binding from t_055d26be).
- qa-judge review task: `skills=[\"gatekeeper\"]`.
- planner task: `skills=[\"pipeline-intake\"]`.
- `repo-graph` is pinned only on graph build/re-index tasks (cap 2 skills per task — each pin eats the worker's context)."""

CANONICAL_DECLARED_CHECKS = (
    "lint",
    "typecheck",
    "unit",
    "build",
    "contract-drift",
    "contract-orphans",
    "e2e",
)


def _parts(path: Path) -> tuple[dict[str, object], str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    match = re.search(r"\n---\n", text[4:])
    assert match, f"missing closing frontmatter delimiter in {path}"
    frontmatter = yaml.safe_load(text[4 : 4 + match.start() + 1])
    body = text[4 + match.end() :]
    assert isinstance(frontmatter, dict)
    assert isinstance(body, str) and body.strip()
    return frontmatter, body


@pytest.mark.parametrize(
    ("path", "name", "description", "trigger"),
    [
        (
            INTAKE,
            "pipeline-intake",
            "Use when turning an issue/request into kanban tasks.",
            "Use when turning an issue/request into kanban tasks",
        ),
        (
            WORKER,
            "pipeline-worker",
            "Use when implementing a kanban task in any repo.",
            "Use when implementing a kanban task in any repo. Branch, TDD, gates, PR, evidence.",
        ),
        (
            INSPIRATION,
            "frontend-inspiration-sources",
            "Use when picking frontend design/UI sources to borrow from.",
            "use when choosing where to look for frontend design direction",
        ),
    ],
)
def test_skill_follows_repository_authoring_conventions(
    path: Path, name: str, description: str, trigger: str
) -> None:
    frontmatter, body = _parts(path)
    assert frontmatter["name"] == name
    assert frontmatter["description"] == description
    assert len(description) <= 60
    assert description.endswith(".")
    assert re.fullmatch(r"0\.1\.\d+", str(frontmatter["version"]))
    assert frontmatter["author"] == "Janne (janne022), Hermes Agent"
    assert frontmatter["license"] == "MIT"
    assert frontmatter["platforms"] == ["linux", "macos", "windows"]
    metadata = frontmatter["metadata"]
    assert metadata["hermes"]["tags"]
    assert trigger in body
    for heading in ("## When to Use", "## Pitfalls", "## Verification"):
        assert heading in body
    assert len(body.split()) <= 2_500
    assert "/home/" not in body


def test_frontmatter_related_skills_resolve_in_repository() -> None:
    # In-repo related skills are required; Hermes-provided workflow skills may be
    # resolved from the host profile rather than this delivery repository.
    for path in (INTAKE, WORKER):
        frontmatter, _ = _parts(path)
        related = frontmatter["metadata"]["hermes"]["related_skills"]
        for skill_name in related:
            if skill_name == "test-driven-development":
                assert skill_name
            else:
                assert (ROOT / "skills" / skill_name / "SKILL.md").is_file()


def test_intake_contains_binding_routing_template_and_decomposition_rules() -> None:
    _, body = _parts(INTAKE)
    assert ROUTING_TEMPLATE in body
    assert ".apipe/pipeline.yaml" in body
    assert "G0-only" in body
    assert "Feature:" in body and "Scenario:" in body and "Given" in body
    assert "## Out of scope" in body
    assert "looks good" in body
    assert "every child body" in body.lower()
    assert "evaporates on reclaim" in body
    assert "cap 2 skills" in body


def test_intake_pins_contract_only_when_acceptance_is_satisfiable() -> None:
    """Contract-pin guidance must carry the two intake-time satisfiability checks.

    The kernel enforces *required* checks (t_7a048f1e), so `OWNER/REPO` alone is
    not the contract: the planner must verify, freshly at intake, that (1) the
    base branch requires at least one check (a ruleset with an empty
    required-checks list enforces nothing) or the all-runs-green fallback policy
    is recorded, and (2) the running install can actually read check evidence —
    probed in the installed gate file, never in a worktree copy.
    """
    _, body = _parts(INTAKE)
    # Anchor: the new guidance sits with the contract paragraph, same place a
    # planner reads when pinning.
    anchor = "For every code card, set `completion_contract`"
    assert anchor in body
    anchor_at = body.index(anchor)
    # g0:allow:secrets t_6f65fabd — `required_status_checks` measures 3.573
    # entropy (22 chars), above the 3.5 gate threshold; it is a GitHub API
    # field name, not a credential value.
    guidance_window = body[anchor_at : anchor_at + 6000]  # g0:allow:secrets t_6f65fabd
    # Decision 1 — evidence rule: the gh probe for required checks.
    assert "gh api repos/OWNER/REPO/rules/branches/<default>" in guidance_window
    assert (  # g0:allow:secrets t_6f65fabd — field name, 3.573 entropy, not a credential
        "required_status_checks"  # g0:allow:secrets t_6f65fabd
        in guidance_window
    )
    # Decision 1 — evidence rule: the install probe for readable evidence.
    assert "grep -c 'actions/runs'" in guidance_window
    assert "kanban_pr_acceptance.py" in guidance_window
    assert "running install" in guidance_window and "worktree" in guidance_window
    # Decision 1 — the fallback policy and the unsatisfiability consequence.
    assert "all-runs-green" in guidance_window
    assert "missing" in guidance_window
    assert "structurally unsatisfiable" in guidance_window
    # Decision 1 — the relabel prohibition, stated as a rule in the same block.
    assert "local-only" in guidance_window
    assert "durable record" in guidance_window
    # Decision 2 — the recorded blocker shapes to re-check each session.
    assert "re-check each session" in guidance_window.lower()
    assert "empty required-checks list" in guidance_window
    assert "running install" in guidance_window


def test_intake_and_delivery_policies_preserve_discussion_and_bounded_merge() -> None:
    _, intake = _parts(INTAKE)
    _, worker = _parts(WORKER)
    assert "substantial new design" in intake.lower()
    assert "architecture/full-stack peer" in intake
    assert "explicit go-ahead" in intake
    assert "already-agreed plans" in intake.lower()
    assert "needs_input" in intake
    assert "one bounded repair" in worker
    assert "targeted verification" in worker
    assert "planner" in worker and "rebase-merge" in worker
    assert "not shipped" in worker
    _, gatekeeper = _parts(GATEKEEPER)
    assert "one comprehensive" in gatekeeper
    assert "without repeating the broad review" in gatekeeper
    assert "Never waive an unresolved safety" in gatekeeper
    assert "do not auto-approve" in gatekeeper
    assert "claim delivery only after verifying the merge" in gatekeeper


def test_intake_requires_a_rendered_surface_differential_for_ui_cards() -> None:
    """A UI card must name a design spec, a harness assertion and its evidence.

    The chashack-bot cards that built the admin UI specified function only
    (ID recycling, 400 on blank labels, dialog focus) and shipped a page with no
    questions on it. Vocabulary in the body is not the check; the harness
    assertion is.
    """
    _, body = _parts(INTAKE)
    for phrase in (
        "rendered-surface differential",
        "harness journey (`*-browser.mjs`, `.apipe/journeys/`) that covers it",
        "its assertion — `assert signup",
        "`incomplete` is unverified",
        "Never waive the design pass in a card",
    ):
        assert phrase in body, phrase
    assert "every scenario is reachable from a testable entry point and names a deterministic result" in " ".join(body.lower().split())
    _, worker_skill = _parts(WORKER)
    normalized_worker = " ".join(worker_skill.split())
    assert "whether added or already present" in normalized_worker
    assert "actually cover the changed behavior and pass" in normalized_worker
    assert "missing or unrun evidence is unfinished" in normalized_worker
    assert "a skipped test is not a passing test" in normalized_worker
    assert "Do not ask the planner to merge silently, use a merge commit, or treat a zero exit from `gh` as proof" in normalized_worker
    # The reviewer is the last line: a green typecheck/unit gate is not UI evidence.
    _, reviewer = _parts(GATEKEEPER)
    assert "a green typecheck/unit gate is not UI evidence" in reviewer
    assert "`axe` `incomplete` is not a pass" in reviewer


def test_accessibility_incomplete_review_is_specific_to_the_rule() -> None:
    _, frontend = _parts(ROOT / "skills" / "frontend-ux" / "SKILL.md")
    text = " ".join(frontend.split())
    assert "review each `incomplete` finding using evidence appropriate to its rule" in text
    assert "measuring contrast for contrast findings" in text
    assert "every `incomplete` node resolved with a measured ratio" not in text


def test_worker_contains_binding_gates_authority_and_completion_contracts() -> None:
    _, body = _parts(WORKER)
    for name in CANONICAL_DECLARED_CHECKS:
        assert f"`{name}`" in body
    for rejected in ("secrets" + "-scan", "db" + "-name-guard", "supply-chain" + "-cooldown"):
        assert rejected not in body
    assert "g0-laziness` -> `secrets` -> `db-guard` -> `pr-checklist` -> `supply-chain` -> `decision-citation` -> `lint` -> `typecheck` -> `unit` -> `build` -> `contract-drift` -> `contract-orphans` -> `e2e`" in body
    assert "`0` pass" in body and "`1` violation" in body and "`2` config error" in body
    assert "`GATE:<rule>:<path>:<line>: <evidence>`" in body
    assert "never completion evidence" in body
    assert "CI is the authority" in body
    assert "test-driven-development" in body
    assert "## Requirements" in body and "## Acceptance" in body
    assert 'reviewer="qa-judge"' in body
    assert "R1" in body and "R2" in body and "R3" in body
    assert "never force-complete" in body.lower() and "never merge red" in body.lower()
    assert "heartbeat" in body and "hour" in body
    assert '{"pr": <n>, "head_sha": <sha>, "contract": "<OWNER>/<REPO>"}' in body
