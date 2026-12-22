# Ticket 699-earlier-oracle: Belt: an earlier milestone's oracle failure stops with oracle_correction

issue: #699
branch: claude/699-earlier-oracle

## Goal
Issue #699 items 1 and 3: when an earlier milestone fails re-verification on a later milestone's head for a reason no worker can fix (invalid oracle, or an empty/outside layer), the belt stops with `oracle_correction` instead of charging a product failure to the current milestone.

## Requirements
1. Read first in src/agentic_pipeline/belt.py: the earlier-milestone re-verification path and `_stale_earlier` (line numbers in the issue are old; grep), and how the current milestone's own failures route `oracle_invalid` / `outside` to `oracle_correction` (#677, #667).
2. Pass the real `oracle_invalid` / `outside` classification of the earlier milestone's failure through the same routing. The stop names the earlier milestone and the failing check. No retry budget of the current milestone is consumed and no worker is started.
3. A genuine product failure of the earlier milestone behaves exactly as today.
4. Add a test for the dependency-cycle fallback in `_stale_earlier`. If the fallback turns out to be wrong, report it; do not redesign it.
5. Tests first, through the real belt and controller path the existing re-verify tests use. Confirm the new tests for requirement 2 fail on the unchanged code.

## Acceptance
- [ ] Test: an earlier milestone's empty-layer failure on the new head stops with `oracle_correction`, consumes no budget and starts no worker.
- [ ] Test: the same for an invalid oracle.
- [ ] Test: an earlier milestone's product failure still takes today's path.
- [ ] Test: the cycle fallback of `_stale_earlier`.
- [ ] `wsl_pytest tests -k "belt or failure_policy" -m "not slow"` passes (state counts).

## Files
- src/agentic_pipeline/belt.py
- tests

## Out of scope
Item 2 of #699 (rework order and which budget is charged): owner decision, do not change it.

## Decisions
- Run the decision-citation gate and cite what it names.
