# Ticket 795-ci-events: apipe run waits for CI through GitHub events, limited by time

issue: none
branch: none

## Goal
`apipe run` waits for CI through GitHub events with a timed read as fallback, and its wait limits are measured in time (#795, #783).

## Requirements
1. Time limits (#783): `--worker-wait-hours` and `--ci-wait-hours` end after that much elapsed time on a monotonic clock, however long each read takes. The clock and the sleep are injected, so tests need no real waiting. The lease margin (`belt.py:496`) follows from the time limit, not from a number of polls.
2. CI wait (#795): the wait wakes on an event of the PR or after a timeout, whichever comes first, and then reads the state through the existing `observe_ci` path. An event is only a wake-up; its content is never parsed for a result, a head or a command.
3. Subscribe first, then read. An event between the read and the next wait is not lost. Events are not replayed, so after a lost connection, a PC sleep or the end of the stream the timeout still leads to a read.
4. The listener is `gh event listen --follow` for the PR (check suite status, PR state, head changed; as in docs of gh 2.105.0 and later). If the subcommand is missing, not enabled for the account, exits early or fails, the belt says so once and polls every `POLL_SECONDS` as today. A listener that ended is not restarted in a tight loop.
5. With a working listener there is at most one read every few minutes without an event (one named constant). A burst of events leads to at most one read per short interval.
6. The listener is a child process of the belt; it ends when the wait ends, also after an exception, a stop or Ctrl-C, on Linux and Windows. It gets no token beyond what `gh` has already, and its output is not written to the log unbounded.
7. The existing outcomes stay: admitted, failed, unreadable three times, still pending, and their texts. `CI_READ_ERROR_LIMIT` counts reads, not events.

## Acceptance
- [ ] Fake listener tests: event, no event, early exit, garbage output, a changed head, a burst of repeated events, a listener that never starts, `gh` without the subcommand.
- [ ] A missed event only delays the result until the timeout.
- [ ] Slow reads (60 s each) end at the time limit; with fast reads and no listener the polling rate is as today.
- [ ] No listener process is left after each way out of the wait (test with a real child process on Linux and Windows).
- [ ] `wsl_pytest tests -k "belt or portable_ci or ci_verdict or gh_timeouts or subprocess" -m "not slow"` passes; tests/test_architecture.py, tests/test_lint.py, tests/test_types.py pass.
- [ ] docs/trial-runbook.md says how the wait works and which `gh` version gives events.

## Files
- src/agentic_pipeline/belt.py, belt_claude.py, one new small module for the listener, tests, docs/trial-runbook.md

## Out of scope
- `apipe ci-wait` and other callers, the reviewer's polling, webhooks, a GitHub App.

## Decisions
`deterministic-ci-waits`; check `decisions_list` for the changed paths.
