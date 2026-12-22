# Ticket 765-transient-ci-errors: Treat short network errors as transient when reading CI

issue: none
branch: none

## Goal
A short network outage does not stop an unattended run while it waits for CI (#765).

## Requirements
1. Network errors as `gh` and Go's HTTP client print them are classified as transient: unexpected EOF, connection reset or refused, no route to host, network unreachable, TLS handshake timeout, i/o timeout, temporary DNS failure, proxy and gateway errors. Take the texts from Go's and gh's sources or documentation and name the source in the test table.
2. An unknown flag, an authentication or permission error, a missing repository or PR and unreadable output are not transient: three in a row still stop the run (#744).
3. A certificate error is not transient.
4. A transient error that never ends still ends at the CI wait limit, and the final message names the last error.
5. An unreadable CI is never read as passed or failed.

## Acceptance
- [ ] A table test of real error texts for both classes.
- [ ] A belt test: ten transient errors, then green CI, reaches the next step.
- [ ] A belt test: transient errors until the wait limit end with the last error in the message.
- [ ] `wsl_pytest tests -k "ci_verdict or belt_ci or gh_check" -m "not slow"` passes.

## Files
- src/agentic_pipeline/ci_verdict.py
- tests/test_ci_verdict.py, tests/v2/test_belt_ci_reader_error.py
- src/agentic_pipeline/belt.py only if requirement 4 needs it, and then only in `_ci` (PR #755 is open on that file)

## Out of scope
- Lease expiry and other belt waits.

## Decisions
`deterministic-ci-waits`; check `decisions_list` for others.
