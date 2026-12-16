# Ticket 652-run-store-claim: Claude run store: atomic claim, clear stale-entry wait

issue: #652
branch: claude/652-run-store-claim

## Goal
Two belts on one state directory can never both launch the same run, a stale `launching` entry tells the owner exactly how to clear it, and a hostname failure is tested (#652).

`RunStore.put` (`src/agentic_pipeline/belt_claude.py`) loads, modifies and writes back `claude-runs.json` with no lock and no exclusive create; `ClaudeImplementer.start` does a write-ahead `put` of a `launching` record, then launches. Two belts can both pass the check and both launch.

## Requirements
1. Atomic claim: `ClaudeImplementer.start` claims the run id with an exclusive create (`os.open(path, O_CREAT | O_EXCL | O_WRONLY)`) of a per-run lock file next to the store (e.g. `<state_dir>/claude-runs.d/<run_id>.claim`), before the write-ahead record. The loser of the claim gets the typed wait (`orphan_wait`) and launches nothing. Also make `RunStore.put`/`delete` read-modify-write safe against concurrent writers (a lock file held with `O_EXCL` retry for a bounded time, or `fcntl.flock` on POSIX with a portable fallback) and write atomically (temp file + `os.replace`). The claim file is never removed automatically while the store holds a record for the run (that is what makes "launched at most once" hold across processes).
2. Stale `launching` wait message names the store file path and the run id and says how to clear it: "after checking that no claude process runs on <worktree>, remove the entry <run_id> from <store path> (and <claim path>)".
3. A `socket.gethostname()` failure launches nothing and returns a typed wait (fail closed) — add the test; fix the code if it does not already do this.
4. Keep the #686 boot-id fields and resume behaviour unchanged.

## Acceptance
- [ ] Test: two `ClaudeImplementer` instances (separate objects, same state dir, fake adapter counting launches) race `start` on one run id from two threads (use a barrier); exactly one transport launches, the other gets the wait.
- [ ] Test: the stale-`launching` wait message contains the store path, the claim path and the run id.
- [ ] Test: with `socket.gethostname` raising OSError, `start` launches nothing.
- [ ] Test: concurrent `RunStore.put` of different run ids from several threads leaves all records present (no lost update).
- [ ] tests/test_belt_claude*.py and `-k "belt or claude"` pass in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/belt_claude.py
- tests (new file tests/test_belt_claude_claim.py)
- docs/portable-lifecycle-contract.md if it describes the run store

## Out of scope
Usage/quota recording (#670). Anything in belt.py.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
