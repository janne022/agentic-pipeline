# Ticket main-belt-summary: Main: restore the layer and ids in the belt stop summary after #678 + #679

issue: none
branch: claude/main-belt-summary

## Goal
Main is green again after #678 and #679 merged one after the other. Each passed alone; together, one test fails, and the cause is fixed in the code if a real run is affected.

## Requirements
1. On main 06e39e3a, `tests/v2/test_belt_classify_outside.py::test_a_milestone_without_case_ids_never_classifies_a_failure_as_outside` fails. The `budget_exhausted` summary is `budget_exhausted after attempt 3 (product)`, without the failing layer and check id that #678 adds. #679 changed `ClaudeVerifier.plan` (it always binds the milestone cases and passes `case_layer_sets`). #678 takes the layer and ids from `plan` and `diagnose` in `belt.py`.
2. Find out why the layer and ids are missing. Either the real path loses them after #679, so a real run's stop message would also lack them, or only the test's monkeypatched `plan` no longer has the shape the code reads. Say which, with evidence.
3. If the real path loses them, fix the code in `belt.py` or `belt_claude.py` so a `budget_exhausted` stop names the layer and the check ids again, and add a test that uses the real bound plan with nothing monkeypatched. If only the test is stale, fix the test without weakening its assertions: it must still assert the layer, the ids and the absence of "not part of".
4. The whole belt and layer test set passes on the result.

## Acceptance
- [ ] The cause is stated in the PR body: real path or test only, with the evidence.
- [ ] `tests/v2/test_belt_classify_outside.py` passes, with every assertion of the failing test kept.
- [ ] A test through the real `ClaudeVerifier.plan` and `diagnose` (no monkeypatched plan) shows that a `budget_exhausted` stop names the layer and the check ids.
- [ ] wsl_pytest passes on the belt, failure, layer, testing_contracts, controller and spec_lint tests, and on the full suite once.

## Out of scope
The flaky two-milestone test (#680); the contract hash (#674); any other behaviour change.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
