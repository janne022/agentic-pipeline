# Ticket 841-verification-timeout: A verification over the time limit stops the run with a typed reason

issue: #841
branch: claude/841-verification-timeout

## Goal
A milestone verification that runs longer than its time limit stops `apipe run` with a typed reason instead of a traceback, and the owner can set the limit (#841).

## Requirements
1. When the verification command exceeds the limit, `subprocess.TimeoutExpired` no longer leaves `run_cli`. The run stops with a typed reason, a `needed:` line and a `resume:` line, like the belt's other stops.
2. No product attempt, repair or CI-fix budget is charged: a timeout says nothing about the code. The next `apipe run` with a high enough limit verifies again and goes on; no worker is started because of the timeout.
3. This holds at every place where the belt runs a verification: the milestone itself, the re-verification of an earlier milestone, and the targeted verification after a repair or CI fix. List them in the commit message.
4. The limit can be set: `apipe run --verification-timeout SECONDS` (a positive whole number with a sensible upper bound; anything else is a usage error). The default stays as it is. The stop names the option, the limit used, and prints a command that can be run as it is, including `--db` when the run used one.
5. What is derived from the limit (reservation lifetime, lease lifetime, supervisor limits) follows the value that was set. A longer verification must not outlive its reservation or lease.
6. After a timeout nothing is left behind that blocks the next run: the process group is ended, and the `verification_runs` row and the reservation are gone.

## Acceptance
- [ ] A test that fails on main first: a real controller, a verification command that outlasts a short limit, through `run_cli`.
- [ ] A test for each place of requirement 3, with the attempt counters unchanged.
- [ ] A test that a second run with a higher limit succeeds and that no additional worker ran.
- [ ] Tests for the option's validation and for the derived lifetimes.
- [ ] README or runbook names the option; `scripts/doc-stale.py docs`: 0 not ok.

## Files
`src/agentic_pipeline/{belt,cli,_controller_verification}.py`, tests under `tests/v2/`, the run's documentation.

## Out of scope
The other belt bugs (#820, #826, #751, #787), automatic merge (#849), verification performance.

## Decisions
`deterministic-ci-waits` and `user-extensions`, both scoped to `src/agentic_pipeline/**`; neither is touched.
