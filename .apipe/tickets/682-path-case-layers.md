# Ticket 682-path-case-layers: Node cases run in every declared layer

issue: #682
branch: claude/682-path-case-layers

## Goal
Approval and verification agree on which layer a `dotted.module::test` case runs in, so a contract that passes approval never stops at verification with `layer_without_cases` (#682).

`layer_gaps` (`src/agentic_pipeline/testing_contracts.py`, the `have = {...}` line) counts a `::` case in unit and in every layer its coverage rows name. `bind_milestone_cases` puts a `::` case only in the unit check (`indexes = [unit]`).

## Requirements
1. Make `bind_milestone_cases` run a `::` case in the check of each layer its coverage rows name (from the `layers` argument, as for slugs), and in the unit check when no coverage row names a layer for it. A `::` case whose declared layers have no check refuses with `UNMAPPABLE_CASE`, as a slug does. Keep the per-check single pytest run: node ids go to pytest as nodes (`case_pytest_node`), slugs via `--case`; a check that gets both gets both in one argv.
2. `layer_gaps` and `bind_milestone_cases` must agree: extract the "which layers does this case run in" rule into one helper used by both, so they cannot drift again.
3. Keep `UNMAPPABLE_CASE` for an unmappable node (case_pytest_node) unchanged.
4. Update the `bind_milestone_cases` docstring and the testing-contract docs that describe where a node case runs.

## Acceptance
- [ ] Test through the real functions: the #651 shape (risk-high milestone, `tests.test_belt_claude::test_x` declared in a `security` coverage row and in `unit`) — `layer_gaps` returns no gap and `bind_milestone_cases` binds the node into both the unit and the security check (no refusal).
- [ ] Test: a `::` case with no coverage row runs in unit only; a risk-high milestone whose only cases are such nodes gets a `layer_gaps` finding for `security` and `bind_milestone_cases` refuses `layer_without_cases` for it (both agree).
- [ ] Test: a check that receives a node and a slug runs one pytest argv containing the node and `--case <slug>`.
- [ ] tests/v2/test_layer_cases.py and the other testing_contracts/belt test files pass in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/testing_contracts.py
- tests/v2/test_layer_cases.py (or a new test file)
- docs that describe case layers

## Out of scope
The contract hash (#674, in parallel: only touch `testing_contracts.py` functions `layer_gaps`, `bind_milestone_cases`, `case_layer_sets` and a new helper; do not touch `HASH` or add hash helpers). The belt.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
