# Ticket 860-timeline-order: A report keeps the order in which things happened when the clock jumps

issue: none
branch: none

## Goal
A report shows a run in the order in which things happened, also when the machine's clock jumped. Second half of #860; the first half (#863) gave `failure_attempts` a `journal_seq`.

## Requirements
1. `run_trace.feature_trace` never puts journal events in another order than their `seq`. Today `entries.sort(key=lambda e: (e["at"], e["_o"]))` follows the wall clock.
2. Rows of the other tables (`spec_verifications`, `failure_attempts`, `refusals`) keep the order of their own table and are merged into the journal's order:
   - a `failure_attempts` row with a `journal_seq` comes after that journal event and before the next one;
   - every other row is placed by its stamp, compared with a stamp that never goes back: for each source the running maximum of its stamps in that source's own order. The result is the same for every call.
3. An entry whose own stamp is earlier than that of the entry before it from the same source says so: a field in `--json` (`clock_back: true`) and a short mark in the text. `at` itself is never changed. Without a jump the output is byte for byte what it is today, except where two sources share a stamp and requirement 2 decides.
4. `Controller.escalate` (`_controller_dispatch.py`, `ORDER BY created_at DESC LIMIT 1` on `model_selections`) takes the selection recorded last, not the one with the newest stamp.
5. `apipe analytics`: the `followed-by` link from a failure to what came next (`analytics/readers.py`, the sorted leases) follows the journal's order where both sides have a position, else the stamps as today. A database without the column `journal_seq` is still read.
6. No schema change, no change of what is stored.

## Acceptance
- [ ] A test with a clock that goes back one hour between two journal events, and one that goes forward, fails on the old code and passes now: order, `clock_back`, text output.
- [ ] A failure attempt, a refusal and a spec verification recorded around a jump each land at a stated place; two calls give the same report.
- [ ] Without a jump the report of an existing fixture is unchanged.
- [ ] After a jump back `escalate` starts from the selection recorded last.
- [ ] Analytics: the link after a jump, and a database without `journal_seq`.
- [ ] `docs/failure-handoff.md` says that running controller processes must be restarted after the upgrade of #863, because an old one records no position (F1 of its review), and a test fails when the approval lookup stops matching the correction id (F2: one correction approved before the failure that covers its cases, another approved after it that does not).
- [ ] The document that describes the run trace says how entries are ordered and what the mark means.

## Files
`src/agentic_pipeline/run_trace.py`, `src/agentic_pipeline/_controller_dispatch.py` (one query), `src/agentic_pipeline/analytics/readers.py`, `tests/v2/test_run_trace.py`, `tests/v2/test_failure_policy.py`, the analytics tests, `docs/run-trace.md`, `docs/failure-handoff.md`.

## Out of scope
`mergeprovenance.py` and `cievidence.py`: they compare stamps of GitHub or of another program, and refuse in doubt. Which product-direction approver is shown. The board's page (it is replaced by the desktop app); if it uses the order of `feature_trace` it gets the fix for free. #849 is open and changes `_controller_release.py`, `belt.py` and `local_board.py`: do not touch those.

## Decisions
Check `decisions_list` for the touched paths; `user-extensions` and `deterministic-ci-waits` are the likely ones.
