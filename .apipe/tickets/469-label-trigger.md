# Ticket 469-label-trigger: The label workflow starts on pull requests

issue: none
branch: none

## Goal
The label workflow starts on pull requests of this repository (refs #469, follow-up of #800).

## Requirements
1. Since #800 every run of `.github/workflows/labels.yml` ends in `startup_failure`. GitHub's annotation on run 51243127902: "GitHub restricts `pull_request_target` on public repositories by default. To allow the event trigger, configure an Actions policy." The policy stays as it is; the workflow uses `pull_request` with the same five types.
2. Everything else stays: the GitHub-hosted runner, the job's two permissions, the fork condition, the checkout of the default branch without a stored token, pinned actions, no PR text in the script.
3. A pull request whose token is read-only (Dependabot) is skipped instead of failing.
4. The comments in the workflow, docs/labels.md and the test say what is true now: with `pull_request` the workflow file comes from the pull request's merge commit, so a branch in this repository can change it. That gives nobody a new power, because whoever can push a branch here can already add a workflow with a write token; forks get a read-only token and are skipped. Say also that GitHub starts no `pull_request` run while the PR has a merge conflict.

## Acceptance
- [ ] The trigger test fails on main and passes here; another test refuses `pull_request_target` in every workflow file of this repository.
- [ ] The `labels` run of this PR itself starts, succeeds on a GitHub-hosted runner, and sets labels (run id and the labels in the PR).
- [ ] `wsl_pytest tests -k "label or citemplate or rule_enforcers" -m "not slow"` passes.

## Files
- .github/workflows/labels.yml, docs/labels.md, tests/test_labels_workflow.py

## Out of scope
- The Actions policy and other repository settings; `apipe labels` itself.

## Decisions
Check `decisions_list` for the changed paths.
