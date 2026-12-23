# Ticket 771-main-red: Call-site inventory knows the Claude version check

issue: none
branch: none

## Goal
`unit` is green on main again. #779 (every gh call site is listed with its timeout) and #785 (the Claude version check in belt.py) each passed alone and fail together (refs #771).

## Requirements
1. `tests/test_gh_timeouts.py::test_every_gh_call_site_has_a_timeout` passes on main. It reports `belt.py (<module>): a gh command is built and no call receives it` and `('belt.py', '<module>'): listed receivers None, found {'run'}`.
2. Find out what the inventory really sees in belt.py. If it is a real gh call, list it with its timed wrapper. If the inventory misreads something, for example a constant or a nested scope, correct the inventory so that it stays as strict for real calls.
3. No source change unless a call really lacks a timeout.

## Acceptance
- [ ] The test passes, and every example of `test_the_inventory_catches_a_call_without_a_timeout` still does.
- [ ] A real gh call at module level without a timeout is still found (a new example).
- [ ] The full suite passes on the branch (`wsl_pytest tests -m "not slow" -n auto`).

## Files
- tests/test_gh_timeouts.py

## Out of scope
- Everything else.

## Decisions
none
