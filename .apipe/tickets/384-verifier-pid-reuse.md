# Ticket 384-verifier-pid-reuse: Verifier clean-up cannot signal a reused pid

issue: #384
branch: claude/384-verifier-pid-reuse

## Goal
The clean-up after an isolated verifier never signals a process that is not part of the run, also if Linux reuses the pid of the root (#384, follow-up from the review of #532), and the timing-dependent test of the group clean-up is stable.

## Requirements
1. `ProcessSupervisor.run_isolated` in `process_supervisor.py` keeps the root as a zombie until the group is killed and the descent is recorded: wait with `os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)` (with `os.WNOHANG` in a bounded loop, or a pidfd with a timeout), and reap with `popen.wait()` only after `_kill_group`. While the root is not reaped, its pid, pgid and sid cannot be reused.
2. The identity of the root is `(pid, start_time)`, read once after the start; descent is recorded only for that identity. If the start time cannot be read, descent is not used.
3. `_kill_group` and `_group_members` still treat a zombie as dead, and do not reap the root themselves before its exit status is stored in `popen`. The return code of the run is right in every case: normal exit, exit by signal, timeout, a root that exits while its children live.
4. `_run_group_with_timeout` in `_controller_verification.py`: look for the same problem. `killpg` after a timeout is safe as long as the child is not reaped; state why, or fix it. A child that closes its output and lives on, or an exception other than a timeout, must not leave the group running or signal a reused pid.
5. `tests/v2/test_verification_reservation.py::test_timed_out_verify_reaps_process_group_before_release` failed once in a full run and passed on its own. Find out why, with a reproduction: candidates are a killed grandchild that stays a zombie because an earlier test made the test process a subreaper (`os.kill(pid, 0)` succeeds for a zombie), and a pid file that is not written within the timeout of 2 s on a loaded machine. Fix the test for the cause found: a zombie counts as dead, and the test does not depend on speed. If the cause is in the product (zombies that the controller never reaps), fix that within this ticket if it is small, otherwise report it.
6. Nothing else changes: timeouts, record, errors, escapee handling, behaviour on other platforms.

## Acceptance
- [ ] Failing first: a test that simulates reuse of the root's pid (for example through a patched `descendants`/`_snapshot` or a hook between exit and scan) shows that a foreign process is signalled on `main`, and is not here.
- [ ] A test that the root is still a zombie while the group is killed, and reaped afterwards; tests for the return codes of requirement 3.
- [ ] The reproduction of requirement 5 fails before the fix and passes after it; the test passes 30 times in a row, alone and after `tests/test_process_supervisor*.py` in the same process, also under CPU load.
- [ ] The supervisor, quarantine, reservation and verifier tests pass in WSL; no process is left behind after the run.

## Files
- src/agentic_pipeline/process_supervisor.py, _controller_verification.py, tests/v2/test_verification_reservation.py, the test files of the supervisor

## Out of scope
A separate uid, `hidepid`, cgroups or namespaces for the verifier; `runner.py`.

## Decisions
- Run the decision-citation gate and cite whatever it names (`deterministic-ci-waits` covers waits: read it before writing a loop).
