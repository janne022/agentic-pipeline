# Ticket 666-belt-supervisor: Belt: run workers and verification under the process supervisor

issue: #666
branch: claude/666-belt-supervisor

## Goal
A real `apipe run --harness claude` on Linux can verify milestones and go on to a merge decision (#666). Today `belt.run_cli` builds `Controller(args.db)` with no process supervisor, so verification is refused with `verification_supervision_unsupported`. The claude adapter also starts workers with a plain `subprocess.Popen`, so the supervisor could not attest that they ended, and later steps would be refused with `worktree_writer_unverified`.

## Requirements
1. On Linux, `run_cli` builds one `ProcessSupervisor` and passes it to the controller, as `apipe controller` does (#276). On other platforms, or when the supervisor is unavailable, the run stops before a worker starts, with a reason saying what is missing.
2. A claude worker that holds a milestone lease is launched through `Controller.spawn_supervised_process` on that same controller, as docs/portable-lifecycle-contract.md requires. The adapter still reads its stream-json output, its exit code and its pid, and the run-store write-ahead behaviour (#650) is kept. Reviewer runs hold no lease; say how they are launched and show that they do not leave a worktree hold.
3. No hold, attestation or approval check is loosened. The test-only and simulation supervisors stay out of production code.
4. A run stays in one process from first dispatch to merge decision. The default wait for a running worker and for pending CI is long enough for real work (at least 4 hours each) and can be set on the command line. When the belt does exit while waiting, or is restarted after a worker ran, it says that the worktree hold cannot be released by a new process and names the documented limit (#168).
5. `resolve_strategy` gets the testing skills it needs from a source checkout and from an installed wheel, or the run refuses before a worker starts, naming the missing path.

## Acceptance
- [ ] Linux test through `run_cli` with the real `ProcessSupervisor`, where only the claude executable (a stub script that emits stream-json and commits) and the GitHub ports are fakes: an approved one-milestone feature reaches a merge decision. On the base commit it fails with `verification_supervision_unsupported`; the PR body shows that output.
- [ ] The same setup with two dependent milestones, and with one failed attempt followed by a successful retry.
- [ ] Test: with the supervisor unavailable, the run stops before any worker starts.
- [ ] Test: a worker that leaves a live descendant process behind does not get its lease attested as ended while that process lives.
- [ ] Test: restarting the belt after a worker ran reports the hold and its reason, and starts no second worker.
- [ ] docs/portable-lifecycle-contract.md and docs/trial-runbook.md describe what `apipe run` now supports, including the single-process limit.

## Out of scope
Continuing after a belt restart (owner decision, #168); Windows and macOS; the follow-ups from the #665 review; a live claude run.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
