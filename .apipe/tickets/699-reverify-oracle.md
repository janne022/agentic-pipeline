# Ticket 699-reverify-oracle: Re-verify: earlier-milestone oracle failures stop without burning budget

issue: #699
branch: claude/699-reverify-oracle

## Goal
An earlier milestone's oracle or empty-layer failure found during re-verification (#669/#697) stops the run with `oracle_correction` instead of using up the current milestone's retry budget, and the re-verify cycle fallback is tested (#699 items 1 and 3).

In `belt.py` (re-verify path added by #697, around the code that files an earlier milestone's failure under the current milestone, ~721-735 on that branch) `oracle_invalid` is forced to False, so a failure no worker can fix (oracle / empty invariant layer, flagged by `_execute` with an `outside` reason) counts as a product failure of the current milestone.

## Requirements
1. Pass the earlier milestone's `oracle_invalid` / `outside` / `infrastructure_error` / `spec_ambiguous` flags through when filing its failure under the current milestone, so oracle and empty-layer failures take the existing oracle stop (`oracle_correction`, no budget consumed), naming the earlier milestone, its cases and the head. A genuine product failure of the earlier milestone keeps #697's behaviour.
2. Add a test for the dependency-cycle fallback in `_stale_earlier` (it must terminate and pick one milestone).
3. Do not change the scheduler order (item 2 of #699 is an owner decision).

## Acceptance
- [ ] Test through the real Belt + Controller with fakes (extend tests/v2/test_belt_reverify.py): M2's head makes M1's invariant layer select no test (or M1's verifier reports an oracle failure) -> the run stops with `oracle_correction` naming M1; M2's failure_attempts show no budget consumed.
- [ ] Test: a product failure of M1 on M2's head still files a budget-consuming failed attempt on M2 (unchanged).
- [ ] Test: `_stale_earlier` with a dependency cycle terminates and returns one milestone.
- [ ] `-k "belt or controller or milestone"` passes in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/belt.py
- tests/v2/test_belt_reverify.py

## Out of scope
Scheduler order (owner decision). Usage ceilings (#698).

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
