# Ticket 794-mergeable: A Claude run can get the decision mergeable

issue: none
branch: none

## Goal
A controller feature with green CI and an approving final review can get the merge decision `mergeable` (#794).

## Requirements
1. Condition (b) of `mergedecide.decide` is met by the controller's final QA receipt: verdict approved, bound to the exact head, repository and PR, reviewer different from every implementer of the feature, not superseded by a later review, defect, head or contract.
2. The caller names the source (the belt, the release commands); it is never guessed from a missing database or environment variable. Without a valid receipt the condition is unmet. The kanban path (`mergeprovenance.trusted_review`) works as it does today for its callers.
3. A negative review comment that names the head still blocks, whatever the receipt says. Comments that cannot be read block.
4. The evidence text names the source (feature, revision, reviewer, head) and says that GitHub did not authenticate it.
5. Every path that decides for a controller feature uses the same source: `apipe run`, `submit_release` and `merge-exec` as far as they evaluate condition (b), and any `apipe` command that prints the decision. List them in the PR.
6. The receipt is read from the controller database at the time of the decision, not passed along as a value that a caller could make up. A worker cannot create one through a public command; say in the PR what still could (the same OS user can write the database).
7. A run that already ended with a merge decision gives a new one when `apipe run` is started again after the update.

## Acceptance
- [ ] A test with the real Controller and fake GitHub reads: a full belt run with green CI and an approving reviewer ends with `mergeable`, exit 0.
- [ ] Tests, none of them `mergeable`: receipt for another head, PR or repository, a defects verdict, reviewer equal to an implementer, a superseded receipt, a negative comment, unreadable comments, no receipt.
- [ ] A test that restarts `apipe run` in QA_APPROVED.
- [ ] The existing kanban tests pass unchanged.
- [ ] `wsl_pytest tests -k "belt or mergedecide or merge or release or controller or provenance or board" -m "not slow"` passes.
- [ ] docs/portable-lifecycle-contract.md and docs/trial-runbook.md describe the source.

## Files
- src/agentic_pipeline/mergedecide.py, belt.py, belt_claude.py, the controller modules that hold the QA receipt, tests, docs

## Out of scope
- GitHub App (#796), CI events (#795), the reviewer's evidence (#747).

## Decisions
`deterministic-ci-waits`, `user-extensions`; check `decisions_list` for the changed paths.
