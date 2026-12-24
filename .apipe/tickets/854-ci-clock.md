# Ticket 854-ci-clock: A wall-clock jump cannot expire a CI credential

issue: none
branch: none

## Goal
A jump of the wall clock can no longer refuse a valid CI result or end a wait early.

Measured on 24 December: the Windows host was one hour slow, WSL copied its time every 30 s and an NTP service put it right about 0.1 s later. Two CI runs failed with `ci_credential_invalid` (51466205229, 51472553397): the credential, issued and checked in one process, had "expired".

## Requirements
1. `CIAdmissionAuthority` measures the lifetime of its credentials with a clock that no wall-clock change can move and that counts while the machine sleeps (`CLOCK_BOOTTIME`, as `lease_clock.py` does; `time.monotonic` where it is missing). The secret lives in the process, so no expiry outlives it. An injected `clock` still decides alone.
2. The credential stays bound to run, head and expiry; the lifetime stays 900 s; the module text says which clock and why.
3. Look through `src/agentic_pipeline` for other lifetimes, deadlines and waits measured with `time.time()` or `datetime.now` inside one process, and in the tests that failed. Change those where a jump of an hour can refuse, end or strand something; leave time stamps. List each place with the decision in the PR.
4. Nothing is accepted longer than today.

## Acceptance
- [ ] A test moves the wall clock by plus and minus one hour between issue and check: the credential is accepted; a fake boot clock past 900 s: it is refused.
- [ ] The same jump during the CI wait and a worker wait of `apipe run` neither ends nor extends them.
- [ ] The two failed tests pass 20 times while a helper thread of the test moves the clock the program sees.
- [ ] The existing admission tests pass unchanged.

## Files
- `src/agentic_pipeline/ci_admission.py`, `tests/test_ci_admission.py`; others only by requirement 3, but not `belt.py` (say what it needs instead: open branches change it)

## Out of scope
- The clock of the host.

## Decisions
- `deterministic-ci-waits`, `user-extensions`
