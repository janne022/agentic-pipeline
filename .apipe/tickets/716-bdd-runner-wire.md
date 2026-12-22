# Ticket 716-bdd-runner-wire: BDD: controller passes the manifest runner; close the layer_without_cases gap

issue: #716
branch: claude/716-bdd-runner-wire

## Goal
Close #716: the controller passes the target manifest's BDD runner into the strategy, and a runner-built `bdd-acceptance` check with no cases is refused with `layer_without_cases`; document the `feature_modified` rule from #715.

## Requirements
1. In `src/agentic_pipeline/_controller_dispatch.py` (the `resolve_strategy` call), read `conventions.bdd_runner` from the target repo's manifest the same way the controller reads other manifest settings (find the existing manifest loader used by the controller; do not invent a new parser). Pass it as `bdd_runner`. An absent or unreadable manifest keeps today's behaviour (no runner).
2. In `src/agentic_pipeline/testing_contracts.py`, the `layer_without_cases` check (around the comparison `check.get('command_argv') == default_layer_argv(layer)`) must treat a check whose argv is any runner argv (`BDD_RUNNER_ARGV` values) the same as the default argv for that layer, so a case-less runner check is refused.
3. Document `feature_modified` (any edit to an existing `.feature` file in a belt worktree is refused as `protected_set_weakened` until a test correction is approved; new `.feature` files are allowed) where the protected set / test corrections are documented in docs/. Do not add a whitespace exemption.
4. Tests first: case-less runner bdd check refused with `layer_without_cases`; a fixture repo whose manifest declares `bdd_runner: pytest-bdd` (or cucumber-js) gets that argv on its bdd-acceptance check through the controller path; no manifest runner gives today's argv.

## Acceptance
- [ ] A case-less runner bdd-acceptance check is refused with `layer_without_cases` (test).
- [ ] The controller passes the manifest runner, end to end on a fixture (test).
- [ ] The `feature_modified` behaviour is documented.
- [ ] `wsl_pytest tests/v2 -k "testing_contracts or bdd or controller or dispatch"` passes (state counts).

## Files
- src/agentic_pipeline/_controller_dispatch.py
- src/agentic_pipeline/testing_contracts.py
- docs/ (protected set / corrections doc)
- tests/v2/

## Out of scope
Role text; default-on BDD policy.

## Decisions
- Run the decision-citation gate and cite what it names.
