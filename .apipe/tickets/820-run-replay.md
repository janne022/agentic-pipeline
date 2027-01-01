# Ticket 820-run-replay: A second or restarted run does not crash or cost an attempt

issue: #820
branch: claude/820-run-replay

## Goal
A second or restarted `apipe run` no longer crashes on a repeated routing key, and a leftover or active verification reservation costs no repair attempt (#820).

## Requirements
1. `resolve_milestone_routing` and `record_dispatch_routing` called again with the same idempotency key and the same content return the recorded decision, as the other journaled controller calls do. With the same key and other content they refuse with a code. No `sqlite3.IntegrityError` leaves the controller, also when two processes call at the same time.
2. When `apipe run` dies between the journal entry and saving its own state, the next run goes on with the recorded decision, without a second selection. This holds at every call site: milestone work, repair, CI fix.
3. Two `apipe run` for one feature at the same time: exactly one works; the other stops with a typed message that another run is active and what to do. Neither ends in a traceback, and no worker starts twice.
4. A verification refused because of another one's reservation is not a product failure and uses no attempt of any budget. If the other verification is still running, the run waits or ends saying so; if it has provably ended, the run recovers through the controller's existing path and verifies.
5. If writing the verifier's identity fails after it was started and the child is known to be dead, its `verification_runs` row is removed, so the worktree does not refuse writers until a reboot. If the child cannot be proven dead, the row stays.

## Acceptance
- [ ] Tests that fail on main first, through the real `Controller`, for each of 1 to 5.
- [ ] Requirement 2: the run is stopped between the two writes at each call site, started again, and the journal shows one selection.
- [ ] Requirement 3: two real processes on one database.
- [ ] Refusals with other content under the same key are tested for both calls.
- [ ] `scripts/doc-stale.py docs`: 0 not ok.

## Files
`src/agentic_pipeline/{belt,_controller_dispatch,_controller_verification}.py`, tests under `tests/v2/`.

## Out of scope
A new verification started beside an orphaned verifier of a killed run, and restarts after a killed worker (both #826); the verification time limit (#841); automatic merge (#849).

## Decisions
`deterministic-ci-waits` and `user-extensions`, both scoped to `src/agentic_pipeline/**`; neither is touched.
