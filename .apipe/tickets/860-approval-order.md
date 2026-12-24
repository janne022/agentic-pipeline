# Ticket 860-approval-order: A test correction clears only failures recorded before it

issue: none
branch: none

## Goal
An approved test correction clears only failures that were recorded before it, whatever the clock of the machine did.

## Requirements
Part of #860 (fourth and fifth item). `failure_policy.covered_by_correction` compares `approved_at` with `created_at`. When the clock moves back after an approval, a LATER oracle failure of the same cases gets an earlier stamp and the old correction clears it. Two events in one stamp tick are taken as covered too.

1. `failure_attempts` gets a column `journal_seq`: the highest `journal_events.seq` of the database at the time the attempt is recorded, read in the same transaction (`BEGIN IMMEDIATE`, so nothing is journaled in between). 0 when the journal is empty.
2. A correction covers a failure only if its `TEST_CORRECTION_APPROVED` journal event (matched by feature and `correction_id`, not by text search) has a higher `seq` than the failure's `journal_seq`. The case-id rule and the other conditions of `_valid_corrections` stay as they are.
3. Fail closed: a failure with a `journal_seq` and a correction without such an event (approved before #366) is not covered. The refusal stays `failure_decision_open`, with an action that works: request and approve a new correction.
4. A row from before this change has `journal_seq` NULL and keeps the comparison by stamps, so a running feature does not change its state by the upgrade. Say so in the code and in the PR.
5. Migration in the style of `_migrate_product_direction_feature` (`_controller_core.py`): additive, once, in its own transaction, safe when two processes open the database at once. Readers that open the database read-only (run trace, board, analytics, MCP) work on a database with and without the column.
6. `tests/v2/test_verification_reservation.py::test_stale_reservation_recovered_on_claim` no longer depends on the machine's clock: a jump of plus or minus one hour between the insert and the claim does not change its result, and it still tests a reservation without a boot deadline.

## Acceptance
- [ ] Approval, clock back one hour, new oracle failure of the same cases: not cleared. Clock forward one hour between failure and approval, and back one hour between them: cleared. Same stamp for both: decided by the journal. The first and the last test fail on the old code.
- [ ] A database made by the old schema, with an open failure and an approved correction, gives the same answers after the migration as before; a second open changes nothing; two processes that open it at once both succeed.
- [ ] A correction without a journal event does not cover a new failure, and the named action leads on.
- [ ] The reservation test passes with a clock that jumps by plus and by minus one hour.

## Files
`src/agentic_pipeline/failure_policy.py`, `_controller_core.py`, `_controller_features.py` (`_uncleared_failure`, `record_failed_attempt`), `test_correction.py` if needed; `tests/v2/test_failure_policy.py`, `tests/v2/test_test_correction.py`, `tests/v2/test_verification_reservation.py`, `tests/fixtures/controller_sqlite_master.json` (regenerate it the way its test says). `tests/wall_jump.py` (from #857) may help. Two tests insert into `failure_attempts` by hand: `tests/test_release_boundary.py`, `tests/v2/test_run_trace.py`.

## Out of scope
The order of the timeline in `run_trace.py`, `mergeprovenance.py`, analytics and the board: the rest of #860. Any other change of what a correction covers.

## Decisions
`deterministic-ci-waits`, `user-extensions`: neither changes; check with `decisions_list`.
