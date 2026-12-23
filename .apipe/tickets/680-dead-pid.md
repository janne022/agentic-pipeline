# Ticket 680-dead-pid: Belt tests: use a process that has really ended

issue: none
branch: none

## Goal
Belt tests do not depend on a fixed process id being unused (#680, the comment about pid 4194000). It failed `unit` on #755 and #772 on 22 December.

## Requirements
1. `tests/test_belt_no_progress.py` gets the id of a process that has really ended: start a short child, wait for it, use its id. If the code under test checks more than the id (for example the start time), record a value that cannot match a new process.
2. The test still proves the same thing: a later run after the limit reset resumes the same feature.
3. Look for the same pattern in other tests (`tests/test_stranded_hold_release.py` uses 999999) and fix those where a real process could change the result.

## Acceptance
- [ ] No test under tests/ depends on a fixed process id being unused, shown by a search in the PR body.
- [ ] The changed test files pass 20 times in a row.
- [ ] `wsl_pytest tests -k "belt or stranded" -m "not slow"` passes.

## Files
- tests only

## Out of scope
- The other flaky test of #680 (the two-milestone test).

## Decisions
none
