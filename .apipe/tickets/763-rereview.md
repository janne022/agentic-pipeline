# Ticket 763-rereview: An approved feature with a new commit can be reviewed again

issue: none
branch: none

## Goal
An approved feature whose head changes can be reviewed again, and a plain lease cannot strand a feature with recorded defects (controller part of #763).

## Requirements
1. After an approval (comprehensive or targeted), a new head can reach `mergeable` again: every milestone is verified on it, CI passes on it, and it gets a new full review through `record_review_verdict`. Nothing of the old approval counts for the new head.
2. This is bounded: at most two such new reviews per feature and contract (one named constant). After that `qa_budget_exhausted` stays, and its message says what the owner can do.
3. Only an approval that a new head has replaced opens a new review. A review that found defects, a failed targeted verification, an inconclusive review, or the same head does not. The repair budget is not reset: a feature that used its one repair round does not get another one through a new head. State in the contract document what happens when the new review finds defects.
4. The decision is derived from the journal (which head and contract were approved), not from a value of the caller.
5. A plain `acquire_lease` and `schedule_next` are refused while a feature is QA_DEFECTS with recorded defects that `record_repair` still has to answer; the refusal names the repair lease. A flow that legitimately takes a plain lease in QA_DEFECTS today keeps working: list every such caller first, and stop and report if the two cannot be told apart.
6. Existing databases work without a manual step.

## Acceptance
- [ ] First a test with the real `Controller` that shows today's dead end: approved, new commit, verified, CI green, `record_review_verdict` refused with `qa_budget_exhausted`. If the feature is stuck at another point already, say where and fix that one.
- [ ] Real `Controller` tests: a new head after an approval reaches `mergeable` through the real merge decision; the old approval alone does not; the bound; the same head; defects in the new review; a feature that used its repair round; a contract change; a replayed idempotency key; signed mode.
- [ ] A plain lease after a repair run without a commit is refused, and `record_repair` still works afterwards.
- [ ] `wsl_pytest tests -k "controller or lifecycle or review or lease or mergedecide or merge_receipt or belt" -m "not slow"` passes; tests/test_architecture.py, tests/test_lint.py, tests/test_types.py pass.
- [ ] docs/portable-lifecycle-contract.md (line 597 and the state table) and docs/authority-inventory.md are true; `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/_controller_release.py, _controller_dispatch.py, _controller_base.py if needed, tests, the two documents

## Out of scope
- belt.py and belt_claude.py (open PR #812): what `apipe run` does with a new head after an approval is a follow-up; say in the PR what it does today.
- The other items of #763.

## Decisions
Check `decisions_list` for the changed paths.
