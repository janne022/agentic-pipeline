# Ticket 686-orphan-reboot: Belt re-checks an orphan worker after a reboot

issue: #686
branch: claude/686-orphan-reboot

## Goal
After a reboot or a belt restart, the belt re-checks a recorded worker instead of waiting forever: a worker whose process is provably gone is resumed through the existing resume path (#686).

`ClaudeImplementer._known` (`src/agentic_pipeline/belt_claude.py`) uses `pid_alive(pid)` alone, so a pid reused after a reboot reads as alive. The resulting `orphan_wait` is stored in the belt state's `dispatch.worker_run`, and `ClaudeImplementer.observe` returns `waiting_on` for it without ever checking again. Live run 3 is stuck on exactly this (pid 17666 is gone, the belt still waits).

## Requirements
1. Run store records `boot_id` (contents of `/proc/sys/kernel/random/boot_id`, stripped; None when unreadable) next to `pid` and `host`, in both the launching record and the final record. Add a small injectable `boot_id: Callable[[], str | None]` to `ClaudeImplementer.__init__` (default reads the file) so tests do not touch `/proc`.
2. In `_known`: same host, both boot ids known and different -> the process is gone (skip `alive`). Unknown boot id on either side -> today's behaviour. Other host, unknown pid, launching record -> today's fail-closed waits.
3. `observe`: a run carrying `orphan_wait` whose store entry has a session id re-evaluates through `_known(run_id, stored, context)` instead of returning the cached wait. It needs the resume context: store what `_known` needs on the run dict (for example the context string or the task) when `start` returns a wait, or re-derive it; keep the persisted belt state small (no full prompt duplication if avoidable: a short "Continue the interrupted work." resume prompt is acceptable when the original context is not available, but prefer passing the context through). If re-evaluation resumes the run, return the live observation as for an adopted run.
4. Docstrings and the "Operating worktree holds" section of `docs/portable-lifecycle-contract.md`: a reboot (different boot id) is proof that a recorded worker ended; nothing else changes about the #168 owner decision.

## Acceptance
- [ ] Test through `ClaudeImplementer` with a fake adapter/transport: a stored run with boot id "A", current boot id "B", same host, and `alive()` returning True is resumed (adapter `recover` called), not waited on.
- [ ] Test: a belt-state `worker_run` with `orphan_wait` and a store entry whose pid is now dead (same boot) is resumed on the next `observe`.
- [ ] Test: same boot id and alive pid -> wait; other host -> wait; record without boot id -> today's behaviour.
- [ ] tests/test_belt_claude*.py and tests/v2/test_belt_*.py pass in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/belt_claude.py
- docs/portable-lifecycle-contract.md
- tests

## Out of scope
Atomic run claims across belts (#652). Retry policy (#684).

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
