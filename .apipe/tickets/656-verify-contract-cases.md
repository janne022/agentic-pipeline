# Ticket 656-verify-contract-cases: Belt verification: run the milestone's contract cases

issue: #656
branch: claude/656-verify-contract-cases

## Goal
Belt verification runs the milestone's own contract cases (#656). Today `resolve_strategy` (src/agentic_pipeline/testing_contracts.py:394-404) returns fixed commands and fixed case ids, whatever the contract says. The controller requires the submitted case ids to cover every milestone case (`_controller_verification.py:494`, `missing_required_cases`), so no real milestone can verify. The first live `apipe run` (#470) found this.

## Requirements
1. The verification plan for a milestone runs the milestone's own `case_ids` and submits exactly those ids. Map each case id to a runnable test: for example `tests.v2.test_x::test_y` becomes the pytest node `tests/v2/test_x.py::test_y`. Check the id formats the contract schema and `tests/v2/fixtures/spec_lint_clean.json` use, and any layer-executor code (Grep `layer_executor`, `case_ids`) before inventing a mapping.
2. A case id that cannot be mapped to an existing test file refuses before running, with a typed reason naming the case. It never yields a plan without that case.
3. A case that maps to no collected test (pytest exit 4 or 5, or a node not found) never counts as passed.
4. Layer handling stays consistent with #646's verify_sequence: one supervised command and #276 isolation unchanged. If cases span layers, keep per-layer grouping so `diagnose` still names the failing layer.

## Acceptance
- [ ] Test: a milestone whose cases live outside `tests/v2` gets a verification command that runs exactly those nodes, and the real controller accepts the submitted case ids (no `missing_required_cases`).
- [ ] Test: a case id with no matching test does not verify as passed.
- [ ] Test: an unmappable case id refuses with a reason naming it.
- [ ] Existing testing_contracts and belt tests pass, or are updated only where they pinned the fixed commands, and the PR says which.

## Files
- src/agentic_pipeline/testing_contracts.py and/or src/agentic_pipeline/belt_claude.py (ClaudeVerifier.plan), plus tests

## Out of scope
#655 (worktree default); the live run itself.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
