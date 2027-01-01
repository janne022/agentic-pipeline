# Ticket 829-full-suite-wait: Auto merge waits for the full test suite

issue: #829
branch: claude/829-full-suite-wait

## Goal
`apipe run` merges a pull request itself only after the whole test suite passed on the exact approved head. Owner's decision, 1 January 2027, on #849: "wait on the suite". Pull-request CI runs only the tests a diff can reach (`tools/affected_tests.py`), so today a break elsewhere shows up on `main` after the merge.

## Requirements
1. New manifest key `release.full_suite`: the file name of a workflow in `.github/workflows/` (a plain `*.yml`/`*.yaml` name, no path separator). It needs `release.auto_merge: true`. Absent: behaviour as before. This repository sets it to `full-suite.yml`.
2. New hand-written `.github/workflows/full-suite.yml`, `workflow_dispatch` only, input `head_sha`. The first step of each job fails unless `head_sha` equals `github.sha`; pass the input through `env`, never into a script by expansion. Two jobs, `full-suite` and `full-suite-graph`, run the same commands as the `unit` and `unit_graph` gates in `.apipe/pipeline.yaml` on the same runner labels; outside `pull_request` the selector runs everything, and `APIPE_TESTS_FULL=1` is set as well. `contents: read` only, no secrets, timeouts as the gates, actions and uv pinned as in the repository's other workflows. The job names differ from every required context.
3. In `Belt._merge_decision`, after a `mergeable` decision and the second policy read, and before `submit_release`, read the runs of exactly that workflow (by path) with event `workflow_dispatch` and `head_sha` equal to the approved head:
   - newest run completed/success: go on;
   - queued or running: merge nothing, end with a note naming the run and "run the same command again", as for unfinished CI today;
   - no run: dispatch it once on the pull request's branch with the head as input, merge nothing, end with the same kind of note;
   - completed with any other result: merge nothing, name the result and the run's URL; never dispatch again for that head by itself (say how the owner reruns it);
   - unreadable, malformed or a failed dispatch: merge nothing and say why.
4. The same evidence is checked again inside the merge path (`submit_release` to `merge_exec`, passed the way `owner_paths` is), right before the merge, so a result that changed or a head that moved refuses. A refusal is recorded like the other refusals before a merge. `merge-exec` and `submit-release` by hand do not change.
5. The setting is read at the start and again before the merge, like `owner_paths`; removed or changed during the run means nothing is merged.
6. The new workflow run must not be taken for the pipeline's run anywhere (`cievidence`, `_check_contexts`, `ci_verdict`, admission).
7. README, the runbook and `docs/` text on auto merge say that a merge waits for the full suite, that `apipe run` starts it and must be run again, and the limits: the suite runs on the head, not on the merge result with a newer base; the workflow can be dispatched only once its file is on the default branch, and until then nothing is merged.

## Acceptance
- [ ] Tests for each case of requirement 3, with fake GitHub answers, showing that no merge call happens except after success on the exact head; including a run of another workflow with the same job names, a run at another head, a `pull_request` run, and an older success followed by a newer failure.
- [ ] A test that the check inside the merge path refuses when the result changes between the decision and the merge.
- [ ] A test that two consecutive runs of the belt dispatch the workflow once.
- [ ] A test of the workflow file: trigger, permissions, head check, job names, and that its commands equal the two gates' commands.
- [ ] Manifest tests: absent, valid, wrong type, path separator, without `auto_merge`.
- [ ] With the key absent, the existing auto-merge tests pass unchanged.
- [ ] `scripts/doc-stale.py docs`: 0 not ok; gates secrets, g0-laziness, db-guard pass.

## Files
`src/agentic_pipeline/{manifest,_controller_release,mergedecide,mergeauth,belt}.py`, `.apipe/pipeline.yaml` (only the `release:` block), `.github/workflows/full-suite.yml`, README, the auto-merge docs, tests beside the existing auto-merge, release-boundary, mergedecide and manifest tests.

## Out of scope
The pull-request CI and its test selection, `.github/workflows/pipeline.yml`, required contexts, polling or waiting inside the belt, retries of a failed suite, #855.

## Decisions
`deterministic-ci-waits` (GitHub stays the merge authority; exact head; incomplete evidence fails closed) and `user-extensions`, both scoped to `src/agentic_pipeline/**`.
