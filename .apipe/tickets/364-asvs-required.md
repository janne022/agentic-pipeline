# Ticket 364-asvs-required: Require an ASVS mapping for security contracts and check its evidence

issue: #364
branch: claude/364-asvs-required

## Goal
The `asvs` planning field is optional and only its declarations are checked. A security-relevant contract must carry it, each mapped id must have an acceptance case, and the mapped cases must have passing evidence for the current head before final QA.

## Requirements
1. Security-relevant means: a milestone with surface `auth`, or an invariant whose `verification` is `security` (see `METHOD_LAYERS`). Put this in one helper in `testing_contracts.py`, with a docstring that says surfaces `api`, `db` and `controller` alone do not trigger it. The omitted-surface default (`controller`) must not trigger it.
2. At contract approval, a security-relevant contract without `asvs` is refused with `ASVS_MAPPING_REQUIRED` at `$.asvs`. Contracts approved earlier stay valid: check at approval only, not on load or replay.
3. Every `requirement_ids` and `invariant_ids` entry in `asvs.mappings` must be covered by at least one acceptance case of the contract; otherwise refuse with `ASVS_MAPPING_NO_CASE`, naming the id. First read how the contract ties requirements and invariants to case ids (`coverage`, `case_ids`, invariant cases) and use that, not a new link.
4. At spec verification, `asvs_evidence` also lists the mapped case ids, so the verifier sees them. No evidence can exist yet at that point, so nothing else is checked there; say so in the PR.
5. Final QA is refused with `ASVS_EVIDENCE_MISSING` (category and fields like the neighbouring refusals) while any mapped case lacks valid passing evidence bound to the current head. Find where final QA eligibility checks milestone evidence and reuse its notion of "current"; do not write a second one. If that check already makes an unproven mapped case impossible, add the test that proves it and no dead refusal code; explain this in the PR.
6. New controller refusal codes go into `FROZEN_REFUSAL_CODES` in `tests/test_controller_split_invariants.py`, and into the error documentation if the neighbouring codes are there.
7. Update existing fixtures that use `auth` without a mapping by adding a true mapping; never weaken the rule for them.

## Acceptance
- [ ] Tests: an `auth` contract and one with a `security` invariant are refused without `asvs`; `api`, `db` and default-surface contracts are not; a mapping to an id with no case is refused by name; a mapped case without current-head passing evidence blocks final QA, and evidence for an older head does not count; with evidence final QA proceeds.
- [ ] A contract approved before the rule still loads and replays (test).
- [ ] `pytest tests/v2 tests/test_controller_split_invariants.py tests/test_belt_run.py` passes.

## Files
- src/agentic_pipeline/testing_contracts.py, spec_verification.py, the controller mixin for final QA, tests/v2/test_asvs_mapping.py, docs/pipeline-v2/operator-runbook.md

## Out of scope
New ASVS data; mapping quality; Claude Code mode without the controller.

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
