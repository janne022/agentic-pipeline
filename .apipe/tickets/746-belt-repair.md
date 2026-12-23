# Ticket 746-belt-repair: QA defects start a bounded repair (#746)

issue: none
branch: none

## Goal
Issue #746: when final QA records defects, `apipe run` runs the controller's bounded repair and carries on to a merge decision or a typed stop, instead of looping on empty schedules.

## Requirements
1. Read issue #746, then `record_review_verdict`, `record_repair` and `record_targeted_verification` in src/agentic_pipeline/_controller_release.py, `schedule_next_milestone` and `acquire_lease` in _controller_dispatch.py, and `_step`, `_schedule`, `_work`, `_review` in belt.py. First write a short table in the PR of the controller states and calls from QA_DEFECTS to QA_APPROVED.
2. The belt drives that protocol with the real controller: one repair worker under a normal supervised lease in the feature's worktree, whose prompt contains the recorded defects as quoted data; a pushed new head on the same PR; `record_repair` with exact old and new heads, the real changed paths and the cited defects; re-verification of every milestone; CI on the new head; then a targeted review recorded with `record_targeted_verification`.
3. If the controller cannot lease a worker in QA_DEFECTS, add the smallest controller operation that allows it: journalled, idempotent, revision-checked, allowed only in QA_DEFECTS with recorded defects, and within the repair budget. Do not requeue milestones by direct SQL and do not bypass `record_repair`.
4. These must not weaken: the controller's repair budget (read it, do not raise it; reconcile the belt's `max_qa_rounds` with it), the exact-head and changed-path checks, the original reviewer rule, one writer per worktree, evidence invalidation on a new head, and no merge by the belt.
5. A repair worker that makes no commit is handled like any worker without progress (#684) and never loops.
6. Budget spent, or defects again after the targeted review: typed stop `owner_decision` with the defects, `needed:` and `resume:`.
7. `_schedule`: when the controller schedules nothing and neither the head nor the feature or milestone states changed since the last empty schedule, stop with a typed reason. Do not count the revision, which every call raises.
8. Resume: a feature left in QA_DEFECTS with VERIFIED milestones by the old version (`qa_rounds: 1`, `source_repair_rounds: 1`) must continue with the repair. Check what `source_repair_rounds` = 1 means there and test that exact state.
9. Make `tests/belt_fakes.py` match the real controller here, and add a test that runs both against the same steps so they cannot drift apart again.
10. Tests first. If the protocol cannot be driven without an owner decision, stop and report the exact conflict instead of choosing.

## Acceptance
- [ ] Test, real Controller: defect, one repair worker, re-verification, CI, targeted review, merge decision. The worker's prompt contains the defects.
- [ ] Test, real Controller: the run 4 state resumes and gets there.
- [ ] Test: budget spent gives a typed stop; no further worker starts.
- [ ] Test: a repair worker without a commit gives a typed stop.
- [ ] Test: an empty schedule on an unchanged feature stops after at most two calls.
- [ ] Test: fake and real controller agree on scheduling in QA_DEFECTS.
- [ ] `wsl_pytest tests -k "belt or controller or repair or failure_policy" -m "not slow"` passes (state counts), and tests/test_architecture.py passes.

## Files
- src/agentic_pipeline/belt.py
- src/agentic_pipeline/_controller_dispatch.py
- src/agentic_pipeline/_controller_release.py
- tests/belt_fakes.py
- tests
- docs/trial-runbook.md

## Out of scope
- `_ci` and `_run_supervised` in belt.py (#744, another worker), `_reverify_earlier` and `_verify` (#742, another worker).
- claude_adapter.py and belt_claude.py (#745, another worker).

## Decisions
- `deterministic-ci-waits`
- `user-extensions`
- Run the decision-citation gate and cite anything else it names.
