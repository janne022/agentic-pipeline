# Ticket 767-prune-fresh: Keep a new worktree without commits when pruning

issue: none
branch: none

## Goal
`apipe worktrees --prune` never removes a worktree that has no commits of its own yet (#767).

## Requirements
1. A clean worktree whose branch has no commits of its own is not "merged", also when its base has moved on. It is listed as "no commits yet" and kept by `--prune`.
2. A branch that was really merged is still found and removed: by merge commit, by fast-forward and, if main handles it today, by squash. Say in the code how a merged fast-forward branch is told apart from a fresh one; if git cannot tell them apart, keep the worktree and say why in the listing.
3. Dirty, locked and detached worktrees behave as on main.

## Acceptance
- [ ] A test with real git repositories: fresh branch, then a new commit on the base, then `--prune`: the worktree is still there.
- [ ] A test: a merged worktree is removed.
- [ ] A test: the listing names the state "no commits yet".
- [ ] `wsl_pytest tests -k "worktrees"` passes.

## Files
- src/agentic_pipeline/worktrees.py
- its tests, and the docs that describe `--prune`

## Out of scope
- The planner role text (PR #760).

## Decisions
none expected; check `decisions_list` for the changed paths.
