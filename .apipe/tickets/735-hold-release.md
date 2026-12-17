# Ticket 735-hold-release: Belt: release a stranded worktree hold when the recorded worker has provably ended

issue: #735
branch: claude/735-hold-release

## Goal
Issue #735: when `apipe run` finds a worktree hold left by an earlier belt process, release it if the recorded worker has provably ended, instead of waiting forever (live runs 2 and 3 of #651 were stranded this way). If the worker may still be alive, keep today's WAITING behaviour.

## Requirements
1. Read first: the WAITING path in src/agentic_pipeline/belt.py ("was started by an earlier belt process"), the run record / supervisor code in src/agentic_pipeline/belt_claude.py (pid, recover), the hold logic in the controller (grep `worktree_writer_unverified`, `release` in src/agentic_pipeline/_controller_*.py), and docs/portable-lifecycle-contract.md "Operating worktree holds". Find what the run record stores about the worker process.
2. If the record does not already let you prove the process ended, extend it: store pid plus a start-time token (Linux: /proc/<pid>/stat field 22; elsewhere: psutil is NOT a dependency — fall back to "cannot prove" on non-Linux). Proven ended = no process with that pid, or a process whose start-time token differs (pid reuse).
3. On proven-ended: release the hold through the controller's existing release mechanism (do not bypass it), with a journal event recording actor, recorded pid, start token and how it was proven gone; then continue the run as a fresh attempt.
4. Otherwise (alive, record missing, token unreadable, non-Linux): unchanged WAITING output.
5. Update docs/portable-lifecycle-contract.md "Operating worktree holds" with the new rule. This changes an owner decision noted there (#168); state the change plainly in the doc and the PR body.
6. Tests first, using a real short-lived child process (e.g. `sys.executable -c "import time; time.sleep(30)"`) as the fake worker, killed by the test.

## Acceptance
- [ ] Test: hold from an earlier belt process, worker process ended -> a new belt run releases the hold (journal event present) and proceeds.
- [ ] Test: worker still alive -> WAITING, hold kept.
- [ ] Test: pid reused (record's start token differs from the live process at that pid) -> treated as ended only if the token proves a different process; a missing/unreadable token -> WAITING.
- [ ] `wsl_pytest tests -k "belt or hold or supervisor or lifecycle" -m "not slow"` passes (state counts).

## Files
- src/agentic_pipeline/belt.py
- src/agentic_pipeline/belt_claude.py
- src/agentic_pipeline/_controller_*.py (only the release path)
- docs/portable-lifecycle-contract.md
- tests

## Out of scope
Pause points (#736), replay (#737), pruning (#738).

## Decisions
- Run the decision-citation gate and cite what it names.
