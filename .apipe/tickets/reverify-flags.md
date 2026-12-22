# Ticket reverify-flags: Re-verify: test infrastructure and spec-ambiguity routing for earlier milestones

issue: #699
branch: claude/reverify-flags

## Goal
Cover the review follow-up from PR #700: when re-verifying an earlier milestone (belt `_reverify_earlier`) yields an `infrastructure_error` or `spec_ambiguous` failure, the belt routes it like the same failure of the current milestone and does not consume the current milestone's retry budget as a product attempt.

## Requirements
1. Add tests to tests/v2/test_belt_reverify.py, following the existing oracle test there (wrap `ctrl.run_independent_milestone_verification` so the second verification, M1 re-run on M2's head, returns the flag).
2. infrastructure_error: the attempt is recorded with the infrastructure class and consumes no product budget (assert the attempts list and `consumed_budget`, as the oracle test does).
3. spec_ambiguous: the run stops with the spec-ambiguity decision reason the belt uses for the current milestone (find it in belt.py), naming M1, and consumes no product budget.
4. If a test shows the belt does NOT route one of these correctly, fix `_reverify_earlier` minimally in src/agentic_pipeline/belt.py so it does, and say so in the PR.

## Acceptance
- [ ] Two new tests pass: `wsl_pytest tests/v2/test_belt_reverify.py`.
- [ ] `wsl_pytest tests/v2 -k "belt or controller or milestone"` passes.

## Files
- tests/v2/test_belt_reverify.py
- src/agentic_pipeline/belt.py (only if a test exposes a routing bug)

## Out of scope
Scheduler order (#699 item 2).

## Decisions
- Run the decision-citation gate and cite what it names.
