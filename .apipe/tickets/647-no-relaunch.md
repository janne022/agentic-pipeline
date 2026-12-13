# Ticket 647-no-relaunch: Claude implementer: never relaunch a run id after a restart

issue: #647
branch: claude/647-no-relaunch

## Goal
Claude implementer: never relaunch a run id after a restart (#647).

## Requirements
1. The claude implementer persists `{run_id: run record}` (session id, project dir, start time) under the belt `state_dir`, with atomic writes.
2. On `start`, a run id that is already recorded is never relaunched. The implementer returns the stored record and reports its state through `ClaudeAdapter.recover` (claude_adapter.py:519). It resumes with `--resume <session_id>` only when the adapter has no terminal evidence and no live process exists. Otherwise the belt gets a typed wait (exit 3) telling the owner to check for an orphan process.
3. Update the wording at belt.py:57 if needed.

## Acceptance
- [ ] Test: two separate implementer instances (simulating two processes) share one state_dir. The second `start` with the same run id launches no transport.
- [ ] Test: a run recorded as terminal is observed as completed or failed, not relaunched.

## Out of scope
Other belt follow-ups (#646, #647, #648 are separate PRs); the live run (#470).

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
