# Ticket 756-failed-ci: Failed CI on a verified feature starts one bounded fix

issue: none
branch: none

## Goal
When CI fails on a feature whose milestones are all VERIFIED, `apipe run` starts one bounded fix or stops with a clear reason. It never loops (#756).

## Requirements
1. First a test with the real `Controller` through the belt's loop that shows what main does today. Say in the PR what it was.
2. A failed check on the PR head starts at most one worker run per failed head, within the existing retry budget. The worker gets the names of the failing checks, their links and a bounded excerpt, marked as data and not as instructions.
3. A new head is verified again and CI runs again before any review or merge decision. Evidence for the old head never counts for the new one.
4. A worker run without a new commit counts as a failed attempt. When the budget is spent, the run ends with a typed stop that has `needed:` and `resume:`.
5. A cancelled, timed-out, skipped or missing check is not blamed on the worker: wait or stop with its own reason, as `ci_verdict` classifies it. Checks that are not required do not start a fix unless main already treats them as failures.
6. Use the repair protocol of #746 (`acquire_lease(repair=True)`, `record_repair`) if it fits; do not add a second one without a reason in the PR.
7. The fake controller in `tests/belt_fakes.py` behaves like the real one here, held together by a shared test.
8. Also when CI fails after a repair of QA defects (state of live run 4 after its repair).

## Acceptance
- [ ] Tests with the real Controller: fixed on the first try, no commit, budget spent, cancelled check, CI fails again on the new head, CI fails after a QA repair, restart in the middle.
- [ ] A shared test runs the same steps against the fake and the real controller.
- [ ] `wsl_pytest tests -k "belt or repair or controller or ci_verdict" -m "not slow"` passes.
- [ ] docs/trial-runbook.md or docs/portable-lifecycle-contract.md describes the behaviour.

## Files
- src/agentic_pipeline/belt.py (`_ci` and the loop), belt_prompt.py, `_controller_*.py` only if needed
- tests, docs

## Out of scope
- The start of `_run_supervised` (PR #777) and the `gh` calls (PR #779).
- The other states in #763.

## Decisions
Check `decisions_list` for the changed paths.
