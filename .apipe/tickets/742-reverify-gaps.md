# Ticket 742-reverify-gaps: Typed stops for the re-verify gaps (#742)

issue: none
branch: none

## Goal
Issue #742: three gaps in the belt's verification of milestones end in an untyped wait, a wrong charge or a traceback. Close them.

## Requirements
1. Read issue #742 and find the current lines in src/agentic_pipeline/belt.py (`_reverify_earlier`, `_outside_milestone`, `_verify`, the `request_milestone_verification` call) and `oracle_failure_without_cases` in _controller_features.py.
2. An earlier milestone's invalid oracle with no failing case ids stops with `oracle_correction`, names the earlier milestone, uses no retry budget and starts no worker.
3. Item 2 of the issue: show whether the built-in verifier can report failures wholly outside the earlier milestone's cases. If it can, apply the #677 rule there with a test. If it cannot, write the code references in the PR.
4. `stale_or_fenced_lease` from `request_milestone_verification` gives a typed stop with `needed:` and `resume:`, not a traceback. Never treat it as verified and never take a new lease silently.
5. Tests first, through the real belt and controller where the existing re-verify tests do so. Confirm they fail on unchanged code.

## Acceptance
- [ ] Test: requirement 2.
- [ ] Requirement 3 is settled by a test or by code references in the PR body.
- [ ] Test: an expired lease at verification gives a typed stop.
- [ ] `wsl_pytest tests -k "belt or failure_policy" -m "not slow"` passes (state counts), and tests/test_architecture.py passes.

## Files
- src/agentic_pipeline/belt.py
- tests

## Out of scope
- `_ci`, `_run_supervised` (#744) and `_schedule`, `_review`, the QA repair flow (#746): other workers are changing them.
- #699 item 2 (rework order and budget), an owner decision.

## Decisions
- Run the decision-citation gate and cite what it names.
