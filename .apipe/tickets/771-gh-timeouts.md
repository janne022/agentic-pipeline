# Ticket 771-gh-timeouts: Give every gh call of a run a timeout

issue: none
branch: none

## Goal
A `gh` call that hangs cannot hang a run (#771).

## Requirements
1. Every `gh` call that `apipe run` makes, directly or through mergeauth, mergerepo, mergedecide, portable_ci or the CI reader, has a timeout: 60 s by default, in one constant.
2. A timeout while reading counts as a transient error: the belt waits and reads again, and the CI wait limit still ends it.
3. A timeout on a call that changes something on GitHub is not blindly repeated. The state is read again first, and the message says that the result is unknown.
4. The child process and its children are ended after a timeout, on Linux and Windows, and a full output pipe cannot block it.
5. The two leftovers in the comment on #771: `portable_ci.py` passes the repository name to `_classify`, and the "HTTP 503" and "HTTP 504" rows are marked as from memory.

## Acceptance
- [ ] A test lists every `gh` call site under src/ and fails for one without a timeout.
- [ ] Tests with a child process that never ends (a short timeout is injected): the read is transient, and the process is gone afterwards.
- [ ] A test for a mutating call that times out.
- [ ] `wsl_pytest tests -k "mergeauth or mergerepo or mergedecide or portable_ci or ci_verdict or gh or subprocess" -m "not slow"` passes.

## Files
- src/agentic_pipeline/mergeauth.py, mergerepo.py, portable_ci.py and other `gh` callers
- tests

## Out of scope
- belt.py (PR for #776 is open on it), lease expiry.

## Decisions
Check `decisions_list` for the changed paths.
