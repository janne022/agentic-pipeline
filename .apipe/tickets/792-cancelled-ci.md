# Ticket 792-cancelled-ci: A CI failure that reports cancelled starts the fix, and a failed PR lookup is repeated

issue: none
branch: none

## Goal
A CI job that failed and then cancelled its own run starts the bounded CI fix, and one failed PR lookup after a worker's push does not strand the feature (the first two items of #792).

## Requirements
1. A required check that ended `cancelled` counts as failed when its job has a step with the conclusion `failure`. This repository sets `ci.cancel_run_on_failure`, so the job whose tests failed cancels its own run and ends as `cancelled`.
2. A job without a failed step stays "cancelled from outside" and stops with the owner decision, as today. So does a job whose steps cannot be read, are empty, or cannot be tied to the check on this exact head.
3. The read is bounded: only jobs behind required checks that ended `cancelled`, with the call and time limits every other `gh` read has. A failed or slow read never turns the receipt green or into a failure; a transient error keeps its present handling.
4. The fix worker is told the job and the failed step. The names come from outside: they are redacted, cut and marked like the other evidence. The state shown in receipts, the board and the messages stays honest ("cancelled after step X failed", not "failed").
5. After a worker pushed, a PR lookup that fails or finds nothing is repeated, bounded, before the run is filed as a failure. When it still fails, the new head is not lost: the next `apipe run` continues from the pushed commit instead of stopping "off head" or waiting for ever. No path accepts a commit that is not pushed or a PR of another branch.
6. The one-fix-per-commit bound and the attempt budget stay as they are.

## Acceptance
- [ ] First failing tests: a receipt with a cancelled required job with a failed step starts exactly one fix and its prompt names the step; without a failed step, with unreadable steps, and with a failed step in a job that is not required or on another head, it stops as today.
- [ ] A test with the real controller: the lookup fails once, then succeeds (the run goes on); it fails every time (the run stops, and a second `apipe run` continues from the pushed commit).
- [ ] A read-only comparison with a real cancelled run of this repository shows that the assumed job and step fields exist (name the run in the PR).
- [ ] tests/test_gh_timeouts.py lists every new `gh` call.
- [ ] The whole `unit` selection passes; `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/ci_verdict.py, mergeauth.py (the job reader), belt.py (the failed-CI branch at about 1428, the check at about 1539), belt_claude.py (`_completed`, `_pr_for`), tests, docs/portable-lifecycle-contract.md, docs/trial-runbook.md

## Out of scope
- The other items of #792, the merge decision's own view of checks (a cancelled check is still not green), `_controller_dispatch.py`.

## Decisions
Check `decisions_list` for the changed paths; `deterministic-ci-waits` applies.
