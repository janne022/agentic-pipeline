# Ticket 824-takeover-lease: A lease taken over without a worker does not hold the worktree

issue: none
branch: none

## Goal
A lease that `apipe run` takes over without starting a worker does not hold the worktree for good (#824).

## Requirements
1. When a run hands over a finished worker's result under a taken-over lease (`_resume_ci_fix`), the lease ends without a hold: the next steps (verification, CI, review) and later runs go on.
2. The controller, not the belt, decides this, on evidence it recorded itself: under this lease no process was started. The evidence is written so that a crash at any point cannot make a started process look like none: the intent to start is stored before the process exists, and a lease with a stored intent and no recorded process stays held.
3. The worker whose result is taken over ran under the earlier lease. That lease is still released only on proof that its worker and its run ended (#735, #817), before or together with the take-over.
4. An ACTIVE lease of a run that may still be alive is never released this way: the earlier run must have provably ended, or the lease belongs to this very run.
5. Every other place that takes a lease without starting a worker behaves the same. List them.
6. Leases from before this change carry no such evidence. They stay held, unless something already recorded proves that nothing was started; the message then says what the owner can do.

## Acceptance
- [ ] First a failing test with the real supervisor and `Controller` in child processes: the run is killed after the CI fix worker finished and before the hand-over; the second `apipe run` goes on to CI and to the merge decision, no second worker starts, and no hold is left.
- [ ] Kept holds: killed between lease and spawn, between the stored intent and the spawn, and between the spawn and its record; a live earlier run; a worker still alive.
- [ ] A database written by main opens and works; two controllers at once.
- [ ] The whole `unit` selection passes; docs/portable-lifecycle-contract.md states the rule; `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/_controller_dispatch.py (`acquire_lease`, `spawn_supervised_process`, `release_stranded_worker_holds`), _controller_verification.py (`_writers_terminated`, `_stranded_hold_released`), _controller_base.py (schema), belt.py (`_resume_ci_fix`, about 1625), tests, docs

## Out of scope
- The proof functions in process_supervisor.py, #820, the other items of #792, the number of repairs (#823).

## Decisions
Check `decisions_list` for the changed paths. The owner decision on #168, as changed by #735, applies: release only on proof.
