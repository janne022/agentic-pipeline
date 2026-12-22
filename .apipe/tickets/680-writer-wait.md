# Ticket 680-writer-wait: Process tests: wait generously for what must happen

issue: none
branch: none

## Goal
`test_attributed_zombie_leader_with_live_thread_is_signalled_until_every_thread_is_gone` does not fail on a loaded machine (#680, last comment).

## Requirements
1. Where a test in `tests/test_process_supervisor.py` expects the file to grow, it waits up to 10 s and returns at once when it does.
2. Where a test expects that the file no longer grows, the short window stays.
3. Look for the same pattern (a short fixed window for something that must happen) in the other process and belt tests, and fix clear cases.

## Acceptance
- [ ] The changed files pass 20 times in a row under `-n 16`.
- [ ] A writer thread that never writes still fails the test, shown with a temporary edit.

## Files
- tests only

## Out of scope
- Source changes.

## Decisions
none
