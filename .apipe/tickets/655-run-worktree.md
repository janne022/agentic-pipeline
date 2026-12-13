# Ticket 655-run-worktree: apipe run: use the feature worktree; stops name the next command

issue: #655
branch: claude/655-run-worktree

## Goal
`apipe run` works in the feature's own worktree, and its stops say what to run next (#655). Today `--project` defaults to `.` (cli.py:430), and the Claude adapter launches every worker and qa-judge there. The belt never compares that directory with the feature's `canonical_worktree`. `ClaudeImplementer.start` passes an ownership of only `run_id` and `lease_id`, so the adapter's `worktree_mismatch` check cannot fire. Run from the main checkout, a worker would edit `main`. The first live run (#470) found this, along with a stop message for a DRAFT feature that does not name the command to run.

## Requirements
1. Without `--project`, `apipe run` uses the feature's recorded worktree (`canonical_worktree` from the controller). A `--project` that resolves to a different directory is refused with exit 2 before any worker starts. So is a missing or non-existent recorded worktree.
2. The implementer passes the worktree in its ownership, so the adapter's `worktree_mismatch` check is live.
3. The `owner_decision` stop for a DRAFT or CONTRACT_APPROVED feature names the next command in `needed:`: `apipe controller approve-contract ...` for DRAFT, and the spec-verification / approval step for CONTRACT_APPROVED. Read the controller's state machine for the right command names. Use the documented commands from docs/trial-runbook.md; tests/test_trial_runbook.py checks them.

## Acceptance
- [ ] Test: run without `--project` from another directory launches the worker in the feature's worktree.
- [ ] Test: a different `--project` exits 2 and launches nothing.
- [ ] Test: the DRAFT stop's `needed:` contains `approve-contract`.
- [ ] Existing belt tests pass.

## Files
- src/agentic_pipeline/belt.py (run_cli, stop text), src/agentic_pipeline/belt_claude.py (ownership), src/agentic_pipeline/cli.py (the --project default), tests

## Out of scope
#656 (verification cases); approvals themselves (owner-only).

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
