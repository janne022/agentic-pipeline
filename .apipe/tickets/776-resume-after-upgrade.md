# Ticket 776-resume-after-upgrade: Resume a feature after a station upgrade

issue: none
branch: none

## Goal
A feature that is in progress can be resumed after the station was upgraded, also when a role changed (#776).

## Requirements
1. At the start of `apipe run`, a role file in the feature's worktree is accepted when it equals the station's rendering (as today), or when its content equals the same path at the feature's trusted base commit. The base is the commit that the controller recorded when the feature was created or approved, never a value from the worktree or the branch.
2. An accepted older role gives one note that names the roles and the base commit. The run goes on.
3. Refused as today, with `agent_role_preflight_failed`: a role changed after the base (in a commit, the index or the working tree), a missing role, an unreadable or unknown base commit, a base that is not an ancestor of the head. The message says what to do.
4. Line endings do not matter for the comparison if they do not matter today.
5. Find which role text the belt's worker and reviewer really use (the worktree's file or the station's). If they use the worktree's file, make sure that an older reviewer role still gives a verdict that the belt can read, or give the reviewer the station's text. Say in the PR which it is.
6. List in the PR every other check at the start or resume of a run that compares the worktree with the installed station (testing skills, guard settings, schema version, contract format, belt state file), and what happens after an upgrade. Fix a check only if it would strand a feature for the same reason and the fix is small; otherwise report it.
7. `agent_render.validate` keeps its result for its other callers (doctor, install).

## Acceptance
- [ ] Tests with a real git repository and the real Controller for each case in 1 and 3.
- [ ] A test: a feature created with older role files, in the state of live run 4 (QA_DEFECTS, all milestones VERIFIED), resumes through `_run_supervised` with the current station and starts the repair.
- [ ] `wsl_pytest tests -k "belt or agent_render or agent_roles or preflight" -m "not slow"` passes.
- [ ] docs/trial-runbook.md says what happens when the station is upgraded during a feature.

## Files
- src/agentic_pipeline/belt.py (start of `_run_supervised`, `check_preflight`)
- src/agentic_pipeline/agent_render.py if a helper is needed there
- tests, docs/trial-runbook.md

## Out of scope
- Upgrading the worktree itself, and changing the role texts.

## Decisions
Check `decisions_list` for the changed paths.
