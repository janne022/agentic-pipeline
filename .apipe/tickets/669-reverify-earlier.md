# Ticket 669-reverify-earlier: Belt re-verifies earlier milestones on a new head

issue: #669
branch: claude/669-reverify-earlier

## Goal
A feature whose later milestone adds a commit can reach a merge decision: when the head moves, the belt re-runs independent verification of the already verified milestones on the new head, in dependency order, before verifying the milestone that moved it (#669).

Evidence counts only for the exact head (`_milestone_evidence_current`: `verified_head_sha == head_sha`); that rule stays. Today M2's commit makes M1's evidence stale, verifying M2 is refused with `milestone_dependency_unsatisfied`, and `request_final_qa` refuses too.

## Requirements
1. When a worker's head differs from the head the earlier milestones were verified on, the belt re-runs `run_independent_milestone_verification` for each already verified milestone (dependency order) on the new head before verifying the current milestone. No evidence is carried over without a run.
2. If an earlier milestone now fails, the failure names that milestone, its failing case ids and the new commit, and is recorded as a failed attempt of the milestone being worked on (product class, so the normal retry budget applies).
3. Any controller state transition this needs (e.g. VERIFIED -> needs re-verification on a new head) is explicit and journaled; find what the controller already supports (milestone states, `verified_head_sha`) and add the smallest explicit transition if needed, with its journal event.
4. Single-milestone features behave exactly as today.

## Acceptance
- [ ] End-to-end test with the real Controller and the belt with fakes: M2 depends on M1, both workers commit (different heads), and the feature reaches a merge decision; M1's evidence row for the final head exists.
- [ ] Test: M2's commit breaks M1's case: M2 is not verified, and the recorded failed attempt names M1 and M1's case id.
- [ ] Test: evidence for the old head is never accepted for the new one (request_final_qa refuses until re-verified).
- [ ] Existing belt/controller tests pass in WSL via wsl_pytest (`-k "belt or controller or milestone"`), including tests/v2/test_belt_supervised_run.py.

## Files
- src/agentic_pipeline/belt.py
- controller modules (only the transition, if needed)
- tests

## Out of scope
Usage recording (#670, in parallel: keep belt.py edits in the verification path). Parallel milestones.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
