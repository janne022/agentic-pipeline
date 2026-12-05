---
key: discussion-first-planning
status: accepted
decided_by: janne
decided_at: 2026-10-10
scope:
  - skills/pipeline-intake/**
  - skills/pipeline-worker/**
  - skills/gatekeeper/**
supersedes: none
evidence:
  - "Kanban task t_df93889b records the authorized policy, exceptions, and acceptance criteria."
enforced_by:
  - none:#621
---

# Discussion-first planning and bounded delivery

## Decision

For substantial new design, read the relevant code, discuss the architecture with Janne's architecture/full-stack peer, recommend the smallest viable approach, and ask focused consequential questions in batches. Record scope, decisions, exclusions, risks, and runnable checks with the existing spec mechanism; obtain explicit go-ahead before routing work. Do not impose a fixed interview or ask trivial questions.

Already-agreed plans, authorized remediation, and bounded bug fixes proceed without repeating planning. When consequential ambiguity remains and no user is available, surface it as `needs_input` rather than guessing.

Delivery uses the supported path: Luna implementation, deterministic CI, one independent comprehensive QA, one bounded repair, targeted verification, then planner rebase/merge. Remaining safety, data-loss, or acceptance defects are escalated, never waived to meet a budget. Keep cards concise: branch/head, criteria/evidence, and exclusions; do not repeat the full history. Establish operational baseline once per repository, not for each docs-only change. Do not replace or activate proposed gates/workflows without human approval.

## Rejected because

- Fixed interview scripts and trivial questions add process without resolving consequential choices.
- Repeated broad review and unlimited repair loops duplicate effort and obscure the remaining defect.
- Treating a local candidate or open PR as delivered misstates runtime state.
- Activating proposed workflow gates without approval crosses the operator's decision boundary.

## Known limitations

This policy governs repository-owned instructions only. It does not authorize live profile synchronization, workflow activation, or changes to unrelated runtime configuration.

## Revisit when

Revisit if the supported review lifecycle changes, or if a concrete safety/acceptance failure demonstrates that one comprehensive review and one bounded repair are insufficient.

## Verification

- `uv run --frozen pytest -q tests/skills/test_pipeline_process_skills.py tests/skills/test_skill_sync.py tests/skills/test_sync_skills_ref.py`
- `git diff --check`
