# Ticket 789-merging-exit: Owner operation to leave MERGING when the merge did not happen

issue: none
branch: none

## Goal
The owner can leave `MERGING` when an unresolved merge did not happen (#789).

## Requirements
1. A new owner operation, for example `apipe controller resolve-unmerged --feature F --expected-revision N --approver NAME --idempotency-key K`, named and shaped like the existing release commands. It works only in `MERGING` with an unresolved request.
2. It reads the PR through the existing timed `gh` path and needs a successful read that shows: open or closed, no `mergedAt`, no merge commit, and the head recorded in the release request. It reads more than once with a pause, because GitHub can lag. Anything else is refused and changes nothing; a merged PR points to `verify_landing`.
3. On success the feature goes back to `QA_APPROVED`, and the proof (what was read, when, by whom) is in the journal. Replay gives the same state. A new merge then needs a new idempotency key and all merge checks again.
4. A merge command that was killed by a signal (negative return code) counts like a timeout: unknown. (`mergedecide.py:647`)
5. An ordinary refusal, where gh ended by itself and its message says that nothing was merged, is reported after at most two reads that show the PR unmerged, not after all ten. An exit 0 still reads all rounds.
6. The `required_action` texts and the README name the new command instead of "no operation".

## Acceptance
- [ ] Tests with the real Controller for each case of 2 and 3, with wrong revision, wrong state, a repeated key and a different approver.
- [ ] Tests for 4 and 5.
- [ ] `wsl_pytest tests -k "release or merge or controller or gh or landing" -m "not slow"` passes.
- [ ] docs/portable-lifecycle-contract.md describes the operation.

## Files
- src/agentic_pipeline/_controller_release.py, mergedecide.py, mergeauth.py, the controller CLI
- tests, docs, README.md

## Out of scope
- belt.py.

## Decisions
Check `decisions_list` for the changed paths.
