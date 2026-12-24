# Ticket 838-ci-evidence: The merge decision accepts a gate's successful CI job on the exact head

issue: none
branch: none

## Goal
The merge decision accepts a gate's successful CI job on the exact head instead of running that gate again on the operator's machine (#838). Owner decision, 23 December 2026: "yea I approve", to the question whether a check that passed in CI on the exact commit counts, instead of being run again on the PC.

Why: `d-ladder` runs `apipe check` in a fresh temporary worktree. A gate with `setup: node` cannot pass there on any machine, because `setup` is only read when the workflow is generated. So no feature of this repository can reach "mergeable", and run 4 of #651 stopped on it with every other condition met.

## Requirements
1. Condition d (`mergedecide._check_ladder`) splits the gates planned for the head:
   - **Diff gates** (`g0-laziness`, `secrets`, `db-guard`, and `supply-chain` as today) always run locally against the real diff, whatever CI says.
   - **Command gates** (declared or custom, with a `cmd`) that have their own job in the generated workflow are judged by that job. They are not run locally.
   - A planned gate that is in neither group runs locally as today. No planned gate is left out silently: the evidence names every gate and how it was judged (`ci` with the run id, or `local`).
2. A CI job counts only when all of this is read live from GitHub in this decision:
   - it is a GitHub Actions job of the pipeline workflow file (`.github/workflows/pipeline.yml`) of this repository, for the event `pull_request`, from a head in the same repository (not a fork);
   - its run's head sha is exactly the decided head;
   - it belongs to the newest run and attempt for that head, and its conclusion is `success`.
   The job name comes from the function that generates the workflow, not from a second list.
3. Not met: the job is missing, skipped, cancelled, neutral, timed out or failed. Pending or queued is not met and says that it waits. A read that fails, is truncated or is ambiguous is `blocked`, as for the other conditions. A check or status with the same name from another app or workflow never counts.
4. **A pull request that changes what CI runs cannot use its own CI as evidence.** When the diff touches `.github/workflows/**`, `.apipe/pipeline.yaml` or the vendored gate code, every gate runs locally as today, and the evidence says why. Use the existing enforcement-path list of the merge step (D-M2) if it fits; do not write a second one.
5. A failing local gate is named with the end of its recorded output (from `last-check.json`, bounded, with secrets redacted by the existing helper). The same for the synthetic rows of `_run_ladder_in_worktree`.
6. `merge_exec` and `Controller.submit_release` get the rule through the same function; no second implementation.
7. The module text, README, docs/srs.md (FR-CI-007), docs/std.md (TC-CI-06), docs/portable-lifecycle-contract.md and docs/trial-runbook.md say what condition d requires now, and what was given up: there is no second, independent run of the test suite before a merge.

## Acceptance
- [ ] A decision for a manifest whose `e2e` gate declares `setup: node`: "mergeable" when all command gates succeeded in CI on the head, with neither Node nor pnpm on the machine, and no command gate is started locally.
- [ ] Not met or blocked, each with a test: job missing, skipped, cancelled, neutral, failed, pending, from another head, from another workflow, from another app, from a fork, from an older run while a newer one is pending or failed, unreadable, truncated.
- [ ] A diff gate that fails locally blocks although all CI jobs succeeded.
- [ ] A pull request that changes the workflow or the manifest is judged by local runs, although its CI is green.
- [ ] A gate added to the manifest without a job in the workflow is run locally, not skipped.
- [ ] The evidence of a failed local gate shows the gate and the end of its output, without a planted token.
- [ ] `merge_exec` and `submit_release` refuse in the same cases (one test each).
- [ ] The existing tests of the merge decision pass; where one pinned the local run of a command gate, the PR names it and says what replaces it.

## Files
- `src/agentic_pipeline/mergedecide.py`: `_check_ladder` (464), `_failing_rows`, `_rows_unreadable`, module text
- `src/agentic_pipeline/mergerepo.py`: `_run_ladder_in_worktree` (246); `apipe check` takes gate names as arguments
- `src/agentic_pipeline/mergeauth.py`: `actions_runs_for_sha` (253), `check_runs_for_sha` (358), `run_job_outcomes` (375); `src/agentic_pipeline/ci_verdict.py` for how required checks are read today
- `src/agentic_pipeline/citemplate.py`: where job names are made
- `tests/test_mergedecide.py`, `tests/test_mergeexec.py`, `tests/test_mergerule.py`, `tests/test_merge_freshness.py`, `tests/v2/test_controller_merge_receipt.py`

## Out of scope
- The auto-merge setting (#829, open branch `claude/829-auto-merge`; it changes `merge_exec` and the D-M2 list in `mergedecide.py`: keep this change away from those lines).
- Making `apipe check` do a gate's `setup` locally.
- Why `unit` failed once in the first decision of run 4.
- The `gates:` block and the generated workflow.

## Decisions
- `deterministic-ci-waits`: GitHub remains the merge authority; incomplete evidence fails closed.
- `user-extensions`: the generic gates stay spine and are never weakened; custom gates are never skipped quietly.
