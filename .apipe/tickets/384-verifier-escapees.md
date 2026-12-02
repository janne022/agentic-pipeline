# Ticket 384-verifier-escapees: run_isolated kills verifier descendants that leave the group

issue: #384
branch: claude/384-verifier-escapees

## Goal
`ProcessSupervisor.run_isolated` kills only the verifier's original process group. A child that calls `setsid` (or double-forks into a new session) survives verification; this was reproduced (#384). Kill such escapees too.

## Requirements
1. After the root exits or times out, `run_isolated` also terminates processes that left the group but descend from this run. The controller is a child subreaper, so an orphaned escapee is reparented to `os.getpid()`.
2. Never signal a process that belongs to something else: supervised leases from `spawn`, other concurrent `run_isolated` calls, or the controller's own children. Being a child of the controller is therefore not enough. Attribute an escapee to this run with a per-run random marker in the child environment, read back from `/proc/<pid>/environ` in the way `_read_token` does (a distinct variable name, value never logged or put in the record), or by descent from the root seen in a scan while it was alive. Unattributable processes are left alone.
3. `env` is passed "exactly" today and `record["env_keys"]` lists its names. If you add the marker, document it in the docstring and decide deliberately whether it appears in `env_keys`; check what consumes that field and `tests/test_verifier_supervision.py`.
4. Signal through the existing identity-checked path (`_signal_identity`, `(pid, start_time)`), SIGTERM then SIGKILL with the same time limits as `_kill_group`, and reap zombies reparented to us. Rescan until none are left, so an escapee that forks again is caught. A survivor of SIGKILL raises the same `RuntimeError`, naming pids.
5. The record gains `escapees_killed`: sorted pids, `[]` normally.
6. Update the module docstring and the limits in `docs/portable-lifecycle-contract.md` only if they state the old gap. A process that clears its environment AND double-forks before any scan may still escape: state that limit plainly.

## Acceptance
- [ ] `pytest tests/test_verifier_supervision.py tests/test_process_supervisor.py` passes (use the real file names if they differ).
- [ ] New tests on Linux: a `setsid` child is dead after `run_isolated` returns, and after a timeout; the same for a double-forked daemon; a process started by `spawn` under another lease and a second concurrent `run_isolated` both survive it; `escapees_killed` lists the pid. The first two fail on `origin/main`.

## Files
- src/agentic_pipeline/process_supervisor.py, tests/test_verifier_supervision.py

## Out of scope
The `/proc/<pid>/environ` exposure to a same-uid verifier; cgroups and namespaces; lease termination.

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
