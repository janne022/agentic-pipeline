# Ticket 817-restart-hold: apipe run continues after a restart when its worker had ended normally

issue: none
branch: none

## Goal
`apipe run` can be started again after its worker ended normally and the earlier `apipe run` ended (live run 4 of #651 is stuck on this).

## Requirements
1. `release_stranded_worker_holds` also releases an ended lease (EXPIRED, FENCED, RELEASED) whose supervised roots are already CLEANED with the outcome `terminated_verified` of another supervisor instance. Today it looks only at ACTIVE rows, so such a lease is skipped, and `_writers_terminated` accepts only the instance that recorded the termination. Every later write is then refused with `worktree_writer_unverified`.
2. The proof stays as strict as in #735: for every supervised root of the lease, ACTIVE or CLEANED, `prove_root_ended` and `prove_belt_ended` must both succeed now. The recorded outcome alone never releases a hold. Any other recorded outcome, missing or malformed data, a live process, a survivor in the session or group, a live earlier belt, and any platform but Linux keep the hold.
3. The original termination record is kept next to the new proof; the release is journaled as today and is idempotent. An ACTIVE lease whose root is CLEANED is not released by this path unless the ticket's tests show that it is safe; if in doubt keep the hold.
4. When a hold is kept, `apipe run` says which lease and why (still running worker, still running earlier `apipe run`, incomplete record), not only the general text. The general text no longer says that worker supervision is "not yet supported".
5. No existing case that keeps a hold today is released, except the one in requirement 1.

## Acceptance
- [ ] First a failing test with the real supervisor and the real `Controller`: a worker is spawned, ends, is verified as terminated, its lease is RELEASED with `verification_requested`; the process that ran it ends; a new controller releases the hold and the repair lease of a QA_DEFECTS feature is granted. Use the record of run 4 as the model (see the issue).
- [ ] An end-to-end test of `apipe run` in child processes: the first run stops after a review with defects, a second process continues with the repair worker.
- [ ] Each case of requirement 2 keeps the hold, for CLEANED roots too; a lease with one ACTIVE and one CLEANED root needs both proven.
- [ ] `wsl_pytest tests -k "stranded or quarantine or supervis or belt or lease or controller" -m "not slow" -n 8` and the whole `unit` selection pass.
- [ ] docs/portable-lifecycle-contract.md ("Releasing a stranded hold") and docs/trial-runbook.md say what a restart can continue from; `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/_controller_dispatch.py (`release_stranded_worker_holds`, `_release_stranded_lease`), _controller_verification.py (`_stranded_hold_released`, the refusal text), belt.py (only the printed reason), tests, the two documents

## Out of scope
- An operator override, other platforms, `apipe controller` commands, the proof functions themselves.

## Decisions
Check `decisions_list` for the changed paths. The owner decision on #168, as changed by #735, applies: release only on proof that the worker and the earlier run ended.
