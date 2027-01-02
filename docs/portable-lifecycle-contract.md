---
doc_id: portable-lifecycle-contract
kind: feature
title: "Portable lifecycle and adapter contract (v1)"
status: current
covers:
  - src/agentic_pipeline/capabilities.py
  - src/agentic_pipeline/_controller_base.py
  - src/agentic_pipeline/_controller_ci.py
  - src/agentic_pipeline/_controller_dispatch.py
  - src/agentic_pipeline/_controller_release.py
  - src/agentic_pipeline/_controller_verification.py
  - src/agentic_pipeline/process_supervisor.py
file_hashes:
  - 637d757641a1 src/agentic_pipeline/_controller_base.py
  - 49c581d4641f src/agentic_pipeline/_controller_ci.py
  - 4ff4374ea38a src/agentic_pipeline/_controller_dispatch.py
  - aad6bd9e79f8 src/agentic_pipeline/_controller_release.py
  - 52441eae1e43 src/agentic_pipeline/_controller_verification.py
  - 98a19009802a src/agentic_pipeline/capabilities.py
  - 4d4e62cfacb7 src/agentic_pipeline/process_supervisor.py
fingerprint: sha256:d9ae2b40706a9d6a4c13b1d6f88fdb547cb350fd6f056a1fd0aca7d9cc0f7bee
---

# Portable lifecycle and adapter contract (v1)

**Status:** v1, frozen 2026-12-02 at commit `27d832f2afb6c1d2c7831be825f5e1371ec0c669`.
The freeze covers the interface and the tables below, not a support claim: it
describes a target contract, not a production-supported integration. Conformance
(`tests/conformance`) passes on OpenCode, but runs on fakes. A launcher-observed
OpenCode `1.18.10` adapter has deterministic coverage and a passing disposable
live probe; it refuses authenticated reviewer provenance and does not authenticate
GitHub CI. Codex (`codex_adapter.py`) and Claude (`claude_adapter.py`) adapters
exist, but no live Codex delegation was verified end to end. On 2026-12-13 one
authenticated live Claude probe on Windows native had both roles complete with zero
malformed events, and the process had exited when terminal was observed
([#136](https://github.com/janne022/agentic-pipeline/issues/136)); permission
enforcement, reviewer independence, CI binding, resume and group kill with a real
`claude` remain unverified. Reviewer provenance is
not authenticated on any harness. A documented API, a matching role name, or a
mock is not evidence that an adapter meets this contract.

This contract preserves the existing exact-head CI, independent review, owner
fencing, and delivery requirements. It does not authorize changing those
requirements, migrating a live Hermes board, installing a runtime patch, or
merging a PR. The accepted `deterministic-ci-waits` decision remains in force;
any incompatible change requires its normal decision process.

## Boundary and minimum interface

For the future portable store, the pipeline controller owns task state and
decisions. Existing Hermes boards retain their current native card/run authority;
no mirrored controller state may silently become a second authority. A harness
adapter reports capabilities, requests a bounded delegated run, observes its
native identity and outcome, and requests cancellation or recovery where the
harness supports it.
The interface must provide these operations, whether implemented as methods,
commands, or supported native events:

- `capabilities()` reports harness and version, available operations, constraints,
  and which capabilities were actually verified. Unknown is distinct from
  unsupported and supported.
- `start(task, role, context, ownership)` requests a run and returns the native
  session/run identifier plus enough information to correlate later events.
- `observe(run)` returns a structured state and evidence reference; `cancel(run)`
  and `recover(run)` report their actual result or explicitly report unsupported.
- `submit_result(receipt)` submits a result for controller validation. A receipt
  identifies the task, run, role, source revision, attempt/generation, outcome,
  and evidence. It is a claim until validated by the trusted controller boundary.

The controller exposes state reads and validated transition requests to the CLI,
board, and adapters. Caller-provided strings, agent text, process exit code,
and successful tool calls alone do not establish identity, completion, review,
or CI success. The implementation must identify an enforceable trust boundary
for each harness and reject requests when caller identity or ownership cannot be
verified. A role prompt or a shared local file is not an authentication boundary.
If native tools cannot supply that boundary, the workflow remains unsupported;
do not silently fall back to weaker approval.

## Ownership, handoffs, and evidence

Each task has a stable ID, contract version, source repository, current revision,
and auditable transitions. Each attempt has a distinct run identity, intended
role, parent task, source head, and ownership generation. A worker's authority
is scoped to its owned task and current lease/generation. A stale, expired,
revoked, or superseded owner cannot commit lifecycle transitions. Concurrent
writers to the same canonical worktree require an exclusive fenced lease;
parallel work requires explicitly isolated worktrees and an integration owner.

The candidate controller currently rejects active leases for overlapping paths
recorded in the same database, including Windows case variants. This is only an
admission check: it does not prove a worker or its descendants stopped after a
lease ended, protect against separate databases or unmanaged writers, reserve a
worktree for verification, or establish filesystem identity against path changes.
Until those boundaries are enforced, it cannot provide safe worker handoffs or
substantiate portable harness support. See #168.

The controller additionally refuses a new lease when any overlapping worktree
has recorded lease history, regardless of whether the lease was released, fenced,
or expired. The hold is cleared only by the termination proofs described below.
Independent verification is refused before any command or artifact write unless a
trusted supervisor attests verifier isolation; it then holds a durable reservation
on the worktree while the command runs. The board reports the hold and unsupported
verification. This is a
cooperative, same-database guard only: other databases, direct database changes,
unmanaged writers, filesystem aliases and process descendants remain outside its
enforcement. It is not a physical fence or a functional end-to-end lifecycle.
Candidate databases with existing schema and no initialization marker are held
because an older verifier may still be running without a recorded lease. A fresh
candidate schema records its marker transactionally; it does not establish
anything about other databases or processes. Running older controller versions
alongside this version is unsupported, since they do not honor the guard. Existing
Hermes boards are not migrated by this candidate-store marker.
Generic pending outbox actions cannot be dispatched until a supervised,
durably reconciled execution boundary exists; no callback is invoked and pending
intents remain pending. Worker checkpoint and completion receipt replays are
labeled historical and never authorize worktree reuse.
The controller accepts an optional `TrustedSupervisor` as the seam for that
runtime. A controller built with neither `supervisor=` nor `process_supervisor=`
keeps every hold above. With a supervisor, a held operation proceeds only when the
supervisor attests that prior writers terminated, that the verifier is isolated,
or that dispatch is supervised; the attestation is the supervisor's claim, not
something the controller checks. A `ProcessSupervisor` (Linux) supplied through
`process_supervisor=` attests writer termination only for leases whose roots
this controller instance spawned and verified terminated. It attests verifier
isolation (#276) while it is available: `run_isolated` runs the verification
command in a new session and process group with an allowlisted, credential-scrubbed
environment (`APIPE_VERIFIER=1`, and its own pytest temp root, below), kills leftover group members, and the journal
records pgid, sid, env names (never values) and `escapees_killed`. Descendants
that left the group (`setsid`, double fork) are killed too: they are attributed to
the run by a per-run random marker the supervisor adds to the verifier environment
(not listed in the env names) or by descent from the root seen in a scan, and
processes of other runs or leases are never signalled (#384). Accepted gaps: the
verifier runs as the same uid, so it can read `/proc/<pid>/environ` of other
processes of that user, and a process that clears its environment AND double-forks
before any scan sees it is not attributable and may survive. Isolation
here means a separate process group and a scrubbed environment, not a uid, pid
namespace or cgroup boundary. The CLI (`apipe controller`) and
the belt (`apipe run`) build one on Linux only,
so on Windows and macOS `verify-milestone` stays refused with
`verification_supervision_unsupported`. Supervised outbox dispatch is not attested
by any production supervisor, so outbox dispatch stays refused (#168). After a
controller restart, attestation is unavailable, so worktree holds stay (fail
closed) unless `apipe run` can prove the recorded processes ended ("Releasing a
stranded hold" below). A feature's own active lease does not hold its worktree, except against
acquiring a second lease.
Git HEAD and clean-status checks, and rehashing recorded artifacts, are
point-in-time observations. They do not exclude later writes, prove control of
ignored executable or configuration files, or provide an atomic filesystem and
database boundary. A trusted supervisor and worktree isolation remain necessary
before these observations can authorize independent verification or handoff.

Candidate worker recovery records a logical lease fence and historical
observations, not proof of worker termination or preserved, quiescent files.
Caller-registered resource identifiers are not trusted authority to signal a
process or delete a resource; historical cleanup records are unverified too.
Recovery does hold the worktree: after recovery, expiry, checkpoint,
verification request or block, overlapping worktrees stay held (fail closed,
`worktree_writer_unverified`) until a `TrustedSupervisor` attests that the prior
writer terminated, and the hold survives a controller restart (see
`tests/test_worktree_quarantine.py`; the one exception is under "Releasing a
stranded hold" below). That hold is a cooperative same-database
guard. It does not quarantine file contents or make a replacement worker safe
against unmanaged writers, other databases or filesystem aliases.

### Temporary files of a verification command (#859)

pytest without `--basetemp` takes a numbered directory under
`<temp root>/pytest-of-<user>` and removes old ones there when it exits. In a shared
temp directory those can be whole runs of others, and removing them counts against
the command's time limit. So every verification command gets
`PYTEST_DEBUG_TEMPROOT` set to a fresh directory (`apipe-vt-*`) under the
controller's temp directory, outside the target's work tree. `command_argv` does
not change.

- A value already in the command's environment is kept, and a command that sets the
  variable itself (`env PYTEST_DEBUG_TEMPROOT=... pytest`) wins. The supervised
  verifier's scrubbed environment never carries the controller's own value.
- The directory is removed after the command, also when it fails or is killed at its
  limit. Links inside it are not followed. If the command replaced the directory,
  nothing is deleted.
- Read-only directories inside it are made writable first, not on Windows and never
  through a link. After an error the removal goes on with the rest.
- The controller waits at most 30 seconds for the removal. A directory it could not
  remove is named in a warning; the result of the verification does not change.
- The run counts as finished when the command has ended. An interrupt during the
  removal does not keep the worktree held.
- If no directory can be made, or it would lie in the work tree, the command runs
  without one and a warning says so.
- A controller that is itself killed leaves its directory behind.

### Lease and reservation lifetimes (#753)

A lease and a verification reservation end after their lifetime (TTL). `expires_at`
holds the end as a wall-clock time. On Linux the controller also stores the boot id
and the `CLOCK_BOOTTIME` deadline, in the `boot_deadlines` table. One rule decides
expiry everywhere (`lease_clock.ends_at`: `expire_leases`, the active-lease check,
reservations and the widget):

| Situation | Clock that decides |
| --- | --- |
| Linux, same boot id as stored | `CLOCK_BOOTTIME` only. A wall-clock change in either direction does not move the end; suspended time counts. |
| Another boot id (reboot, another machine) | wall clock (`expires_at`) |
| No stored row, or a null, non-numeric or infinite value, or a deadline further away than the lifetime | wall clock |
| Windows, macOS, or a boot id that cannot be read | wall clock |
| An injected `now` (`expire-leases --now-epoch`) | that time against `expires_at`; the boot clock is not read |

So on Linux a lease can be live after `expires_at`, or over before it, when the wall
clock changed. Recorded times (`expires_at`, `expired_at`, journal stamps) stay wall
clock. Accepted gaps: where the clock stops while the machine does not run (a paused
virtual machine, which can include WSL2 while the Windows host sleeps), that time does
not count towards the lifetime; processes in different Linux time namespaces that
share one database read different boot clocks. A station of an older version still
reads and writes the database: it ignores the table and uses `expires_at`.

### Trusted process supervision (Linux)

A controller constructed with a `ProcessSupervisor`
(`src/agentic_pipeline/process_supervisor.py`) can launch worker processes with
`spawn_supervised_process`. The controller process becomes a child subreaper
(`prctl(PR_SET_CHILD_SUBREAPER)`) and starts each worker in a new session. It
records the worker's pid, process group, session, and kernel start time
itself; the caller does not supply them. Before it starts the process, it commits a start
intent to `spawn_intents`; it is removed only as "Start intents" below states. Detached
descendants, including
double-forked or `setsid` daemons, are reparented to the controller. They are
attributed to a lease through parent links, previously observed members, the
root's session, or an inherited supervision token. Any reparented process that
the supervisor cannot attribute makes the lease unverified and is never
signalled. The module docstring defines this rule.

Before signalling, the supervisor checks each process identity (pid plus start
time), using a pidfd where the kernel supports one. On a mismatch it sends no
signal. Termination sends SIGTERM, then SIGKILL, and reaps the processes. A root
is `terminated_verified` only when it is reaped and no attributed descendant
remains at the final scan. Elapsed time alone never counts as proof. Recovery
records supervised roots with that outcome in `cleaned_resources`. It sets
`worker_termination_verified` only when the same supervisor instance spawned
every supervised root of the lease and verified each one. Receipts show both
`termination_requested` and the outcome for each resource.
Checkpoint, verification request, external block and TTL expiry also stop and
verify supervised writers before releasing ownership. If they cannot, the
release is refused and the lease stays `ACTIVE`, holding the worktree, until
recovery reports it. Leases without supervised processes keep the previous
behaviour. A release therefore has to run in the controller process that owns
the supervisor. A separate CLI process cannot release a supervised lease.

Explicit limits:

- Linux only. Other platforms, or a failed `prctl`, report the supervisor
  unavailable. Spawning then fails with `process_supervision_unavailable`, and
  every attestation is false.
- Attestation lasts only as long as one supervisor instance in one controller
  process. After a restart, the earlier instance's records are reported as
  `unverified_foreign_supervisor_instance` and are not signalled.
- This boundary does not contain a hostile process. A process that leaves the
  subreaper's tree by other means (a privileged helper, ptrace, another
  supervisor or a container runtime) is outside it. A fork rate that outruns
  the bounded termination deadline is reported unverified.
- Liveness is judged per thread group. A zombie leader with a live thread is
  alive, is signalled, and blocks verification. A session id counts as proof
  of membership only while its leader's exact identity (pid and start time)
  still exists.
- Without pidfd support (Linux before 5.3), a signal is sent with `os.kill`
  after re-reading the process identity. A pid reused in that window is a
  residual race. `capabilities()["pidfd_signals"]` reports which path is used.
- While the controller is a subreaper, unrelated orphans of its other children
  are reparented to it. The supervisor reaps only processes it attributed and
  recorded, so such orphans can accumulate as zombies until the controller
  exits. `close()` clears the subreaper flag after the last supervisor in the
  process closes, but only if the flag was not already set before.
- Termination runs before the SQLite write transaction. The transaction then
  re-checks the lease and classifies only the stored outcomes. If the state
  changed in between, it fails closed, and a stopped worker's lease stays held.
- Caller-registered identifiers from `register_owned_resource` are still never
  signalled and remain `unverified_no_supervisor`. The same applies to
  container resources and database namespaces, which are out of scope.
  `worker_termination_verified` covers only the supervised process trees.
  `candidate_quiescence_verified` remains false.

The required fault matrix and chaos suite run with a supervisor and derive
their results from observed facts. The supervised root and its detached
grandchild must be reaped. An unrelated process and a caller-registered
process must stay alive, with the caller-registered process reported
unverified.

### Operating worktree holds (Linux supervisor only)

Support boundary (owner decision on #168, "Linux supervisor only"): the only
supported way to release a worktree hold is a `ProcessSupervisor` on Linux, in
the same controller process that spawned the worker. There is no supported
release on other platforms, after a controller restart, or by operator override.
Container isolation is not provided. One exception changes this decision (#735, #817,
see "Releasing a stranded hold" below): after a restart, the belt may release a hold
when the recorded worker and the earlier run provably ended. A lease that was taken over without
a worker, or that `apipe run` took, and that started nothing is not a hold once it has ended (#824,
#826, below).

`apipe run` (the belt, #666) lives inside that boundary. On Linux it builds one
`ProcessSupervisor` and gives it to its controller, as `apipe controller` does. A
claude worker that holds a milestone lease is started through
`Controller.spawn_supervised_process` on that controller, with its stdout going to a
regular file the adapter tails, so no unread pipe can stall it. Reviewer runs hold
no lease: they start as plain children of the belt, in its session with a process
group of their own, and leave no hold. Where the supervisor is unavailable the run
exits before any worker starts. The belt has no merge command: with `release.auto_merge`
it merges only through `submit_release` and `verify_landing` (#829, under "`apipe run`
and the merge" below). One `apipe run` process must stay alive from the first
worker to the merge decision (`--worker-wait-hours`, `--ci-wait-hours`, 4 hours each by
default). A belt that exits while a worker or a verification may still run leaves its hold. The next
`apipe run` releases a hold only on the proof described next; without it, it says why,
starts no second worker and does not go on.

No second worker under one lease (#826). `spawn_supervised_process` refuses a start with
`lease_worker_may_run` (`INFRA_WAIT`) while the lease has an ACTIVE supervised root of another
supervisor instance, or an open start intent of one (an intent id names its instance; an older one
counts as another's). This also covers a run whose `belt/<feature>.json` was lost: it waits
(exit 3), names the lease, and goes on once the worker has provably ended, except in the repair
stage, where it stops with `owner_decision` (exit 1). No second worker starts in either case.

Only one `apipe run` works on a feature at a time (#820): the run holds a kernel lock
on `belt/<feature>.lock` beside the controller database until its process ends. A second
one exits 2 with `run_in_progress` and does nothing. A run that finds the worktree held
by another verification or, when it verifies, by a writer lease
(`worktree_verification_in_progress`, `verification_writer_active`) ends waiting (exit 3); it
is not a failed attempt. A run that died after the controller recorded a routing decision
goes on with that decision: the same idempotency key with the same content returns the
record, and with other content is refused (`idempotency_payload_conflict`). A decision
recorded by an earlier version carries another payload, so repeating its key is refused the
same way. A lease request that the controller journaled for a run id cannot be repeated once
that lease has ended. A milestone or repair dispatch whose lease was never saved therefore takes a
new run id (a repair is charged for it only as "Counting killed workers" below says). A CI fix whose lease was never saved keeps
its run id only while that can succeed: the milestone holds that run's own lease, or no lease of it
was journaled and its routing record repeats. A journaled lease that ended and started nothing (`apipe run`
takes its leases for supervised starts) is taken over by the same CI fix (#826). Otherwise the ordinary retry
of the milestone runs, then a new CI fix run, which is charged no extra attempt for that.

Releasing a stranded hold (#735; changes the #168 owner decision "no release after a
controller restart"). The controller database already records, per supervised root,
the supervisor instance, pid, start time (field 22 of `/proc/<pid>/stat`), session id
and process group id. At start, `apipe run` calls
`Controller.release_stranded_worker_holds(feature, actor="belt")`. It looks at every
lease on an overlapping worktree that still holds it and whose supervised roots all
belong to another supervisor instance. A root is proven ended only when no process has
its pid, or the process at that pid has a different
start time (the pid was reused), and no other process at least as young as the root is
still in its session or process group. A missing, non-integer or unreadable field,
a live process, a zombie, `/proc` unreadable, or a platform other than Linux is not, and
the hold stays. On proof, one transaction per lease marks the ACTIVE roots CLEANED
(`termination.outcome` `foreign_proven_ended`, with actor and proof), fences
a lease that is still ACTIVE (its milestone returns to CHECKPOINTED, as at expiry),
advances the feature revision and appends a `RUN_EXITED_WITHOUT_TERMINAL` event whose
details carry `outcome: stranded_hold_released`, the actor, and per root the pid, start
time and how it was proven (`no_such_pid` or `start_time_differs`). The belt then
takes the run over or schedules a new attempt ("Take over or continue", below). A root of the
current supervisor instance is never touched by this path.

The release also looks for living processes that carry the lease's supervision token (#826):
`HERMES_SUPERVISION_TOKEN` in `/proc/<pid>/environ` starting with `<instance>:<lease>:`. One such
process keeps the hold, also after it left the worker's session and group, and `apipe run` names
its pid. A process whose environment cannot be read (another user's) is no evidence either way.
Accepted gap: a descendant that detached into a new session of its own and cleared its environment
(or whose environment cannot be read) is not covered, since a dead supervisor left no record of it.

The owning belt must have ended as well. Each root also records the belt process that
spawned it: `belt_pid`, `belt_start_time` and `belt_boot_id`. The hold is released only
when that belt is proven gone by the same rules (no process with the pid, a different
start time, or a different boot id, which proves a reboot); a belt that is still alive
may be about to verify, release or retry, so two belts must not act on one feature.
Rows without belt data (written before this rule) keep the hold; nothing proves their
belt gone. A resource row whose metadata cannot be parsed keeps the hold and `apipe run`
names the row on stderr. The event details carry the belt proof per root.

A worker that ended normally (#817). Its own run verified it, marked the root CLEANED
(`terminated_verified`) and ended the lease (`RELEASED` on a verification request or a
checkpoint), but only that run's supervisor can attest it. So a restart also releases an
ended lease (`EXPIRED`, `FENCED` or `RELEASED`) whose CLEANED roots record
`terminated_verified` by the supervisor that spawned them, with empty `surviving_pids`
and `unattributed_pids`. The recorded outcome alone releases nothing: every supervised
root of the lease, ACTIVE or CLEANED, must pass the worker proof and the belt
proof above now. A CLEANED root keeps its `termination` record and gets the new proof
beside it as `stranded_release`. So a restart can continue after a worker that was
still recorded as running and has ended, and after a finished worker, for example with
a feature left in `QA_DEFECTS` that waits for its repair worker.

Take over or continue (#826). The rules are the same for a milestone, repair and CI fix worker.

- While the worker may live, later runs wait and start nothing.
- Before a supervised worker starts, the run store records its stream file with the run id, the
  session id and the lease. A record that cannot be written starts nothing.
- `Controller.interrupted_worker` names the latest worker of the worktree only when it provably ended,
  no lease of its milestone was released (a checkpoint or a verification request) since it, and the
  head and contract are those it was dispatched on.
- Its result is taken over, under its own run id and a take-over lease, when the stream file holds the
  complete run: every line ends and parses, every `init` and `result` event names the recorded session,
  and the last event is a `result`. No exit status is asked for. A result that reports a usage limit is
  not taken over.
- Without such a result, a push counts as finished only when the worktree is clean (the controller's
  receipts aside), HEAD is a new descendant of the recorded head, HEAD equals the remote-tracking ref of
  the branch, and an open pull request is at that HEAD. HEAD must also differ from where this worker started,
  which the run store records before the worker exists: a commit an earlier attempt pushed is not its work.
  A run record without that start commit proves no push.
- A taken-over result goes through the same checks as one from a live process, and verification is
  unchanged. The worker's own claim is still no evidence.
- Otherwise one new worker starts, under a new run id. Its prompt says that it continues and names the
  changed files and unrecorded commits, at most 20 of each, marked as data. What the killed worker costs is
  in "Counting killed workers" below.
- A run record without a stream file (written before this rule) is handled as before: a milestone or
  repair gets a new worker, and a CI fix run waits for its run id.

Counting killed workers (#826; owner decision of 23 December 2026). A worker killed together with its run
is not a failed attempt, at most twice. The same holds for a run killed after it took a lease and before its
worker started.

- From the third on it counts: one product failure of the milestone (milestone and retry workers, failing id
  `worker-killed`), one used try of a repair, and for a CI fix the stop for a run without a new commit, with
  no further fix worker. A CI fix head therefore gets at most three workers that are killed.
- The allowance is per contract, and for a repair and a CI fix also per head. It starts again after
  `resolve_failure_decision` for the milestone (journal event `FAILURE_DECISION_RESOLVED`).
- It is counted from the journal's lease events, so a lost `belt/<feature>.json` or a new run id does not
  reset it. A lease counts once it is over and its worker, if one was started, is proven ended, no run
  released a lease of that run (a checkpoint or a verification request), no attempt was filed for it and its
  recorded stream does not end in a usage limit. A worker that ends by itself with an error, a timeout or a
  usage limit is charged as it is when its run lives.
- Every killed call is recorded as one call in the telemetry, without tokens or time, before the quota
  ceilings are read. The ceilings apply to every successor.
- A run cannot tell a worker that crashed without a result after its run was killed from one killed with it;
  both count as killed.

After a lost state file the successor of a CI fix gets the CI fix prompt again: the run journals the failing
checks and the CI excerpt (`WORKER_NOTE_RECORDED`) before it takes the lease. A CI fix that an earlier
version started has no such record, and its successor gets the milestone prompt.

The command to run again (#826). Every `resume:` line, and the `resume` field of `--json`, is the
`apipe run` command with the options of the run: `--db` (as a full path), `--harness`,
`--worker-wait-hours`, `--ci-wait-hours`, `--verification-timeout`, `--json` and `--no-merge`, shell-quoted;
an option at its default is left out. `--project` is left out because a run works in the feature's recorded
worktree and refuses any other one.

A dependent milestone on a changed worktree (#826). `schedule_next_milestone` and `acquire_lease` ask
for a clean worktree on the recorded head. They also accept one whose latest worker lease was the same
milestone's, whose worker provably ended, and whose HEAD equals or descends from the recorded head. The
recorded head does not move. In every other case the refusal is `stale_dependency_worktree`, and
`apipe run` stops with `owner_decision`, naming the changed files and both heads. Accepted gap: edits
that someone else makes in the feature's worktree count as the ended worker's.

A lease under which nothing was started (#824, #826). To take a run over, the belt takes the lease with
`acquire_lease(..., takeover=True)` and starts no worker under it. The exceptions are the workers of a CI fix
whose earlier lease ended before a result was handed over: the successor of a worker that ended without a
result, and the worker of a run that never launched. Both are started under such a lease. `apipe run` takes its
other leases (milestone, repair, CI fix) with
`supervised_starts=True` (#826) when its worker port starts every worker through
`spawn_supervised_process`; `apipe controller acquire-lease` and other callers take ordinary
leases, whose holder may start a process the controller does not see. The take-over lease is granted
only when the worktree is available, so the earlier worker's lease has already been released on the
proof above. The flag is no part of the idempotency payload, so a replay across an upgrade does not
conflict. The controller records two things:

- in `takeover_leases`, that the lease was taken over or is for supervised starts only, and the
  controller process that took it (pid, start time, boot id), in the transaction that takes the lease;
- in `spawn_intents`, a start announced by `spawn_supervised_process` ("Start intents" below).

A lease with a row in `takeover_leases`, no start intent and no recorded resource has started
nothing. Once it has ended (a hand-over to verification, a checkpoint, an expiry, a fence) it holds
no worktree, and no proof about any run is needed: a start needs an ACTIVE lease. While it is ACTIVE
it holds, and `apipe run` releases it only when the belt proof above shows that the process that
took it has ended. So a run killed between taking a lease and starting its worker does not hold the
worktree for good. The run store's `launching` record, written before the start intent, is dropped
on the same record: no intent and no process for its lease means that nothing was started, and the
run id can be launched.

Start intents. An intent is committed before the process exists. It is removed only:

- in the transaction that records the process;
- when the controller did not call the supervisor at all;
- when the supervisor's error states that no program of the start can still run
  (`no_process_remains`): it refused before `Popen` (supervision unavailable, lease id, argv), or
  `Popen` raised and left no child. `ProcessSupervisor` reads that from the `Popen` object, not from
  the exception's type: no fork happened, or `exec` failed and CPython waited for the child.

Every other end of a start keeps it: the run ended during the start or before the record; an
interrupt; a child whose identity could not be observed (it ran, and may have started a process in
another session); a record that could not be written (`discard` kills the root's group and attests
nothing); an error without the statement, also from another supervisor implementation; a removal
that fails. A kept intent holds the worktree for good, on every lease, taken over or not, also when
a later worker of the same lease is recorded and proven ended, and also against the attestation of
the run that started them. This is stricter than before: an ordinary lease with such a recorded
worker was released.

This declaration (take-over or supervised starts) assumes the holder starts processes for the lease through
`spawn_supervised_process` only. A controller of a version before this rule writes no intent: if it
spawned under another controller's such lease and was killed before recording the process,
the lease would read as one that started nothing. Do not downgrade while a run is unfinished.

Leases written before this rule have no row in `takeover_leases`, and nothing else recorded shows
that no process was started under them, so they stay held. The same is true of an ordinary lease
(no `supervised_starts`) whose run ended between taking it and recording its worker. No command
releases such a hold. After
checking that no worker runs on the worktree, the owner continues in a new worktree outside it, on a
new branch, as a new feature.

A hold is kept in these cases, and `apipe run` names the lease and the reason on stderr:

- the worker, or a process in its session or process group, is still running;
- a living process carries the lease's supervision token;
- the earlier `apipe run` that spawned it is still running;
- a verification of the worktree was started, never recorded as finished, and its
  verifier is not proven to have ended (below);
- an incomplete record: unreadable metadata, a missing or non-integer identity field, a
  CLEANED root with any other or a partial termination record, a process row that is not
  a supervised worker, no recorded worker at all (except a lease with a `takeover_leases` row and
  no start intent, above), or an unknown status;
- a start intent that was not removed ("Start intents", below);
- such a lease with nothing started that is still ACTIVE and whose run is not proven to have ended;
- an `ACTIVE` lease with a CLEANED root. With all its roots CLEANED it lapses at its TTL
  and a later run can release it. With one root CLEANED and one ACTIVE it cannot be
  expired (the ACTIVE root is another instance's) and stays held;
- a platform other than Linux.

No command and no operator override releases a kept hold.

An interrupted verification (#817). The verify command leads a session of its own, so it
outlives an `apipe run` that is killed, and it is not a process row of any lease. Before
it starts, the controller writes a row to `verification_runs` with the worktree and the
boot id, and adds the verifier's pid, start time, session and process group as soon as it
exists. The row is removed when the command returned (passed or failed), timed out after
its processes were killed, or never started. It is also removed when adding the identity
failed, the verifier was killed without error (nothing of it survived, in its group or outside it,
#826) and is proven gone by the worker proof (#820). A killed controller, an interrupt and a verifier that survived SIGKILL leave it. The row is separate from the reservation: the
reservation lapses at its TTL, which proves nothing about the verifier. While a row of an
overlapping worktree remains, no stranded hold is released and no writer lease is taken
(`worktree_verification_in_progress`), also where the hold was released earlier. A row
goes only on proof: a different boot id, or the worker proof above on the recorded
identity. A row without an identity (the controller died between writing the row and
recording the process) goes only with a reboot. A new verification is not refused by the
row, only by a live reservation, as before. Rows are written on Linux only, the one place
where a hold is ever released. Gaps: the same detached descendant as for a worker; a
controller of an older version on the same database neither writes nor reads the rows;
and a verification interrupted before this rule left none.

One addition that changes none of the above (#686): the run store records the machine's
boot id next to the pid and host. A different boot id on the same host is proof that a
recorded worker ended, so the belt resumes it through the existing resume path instead of
waiting on a pid that may have been reused. Unknown boot ids, other hosts and unknown pids
still wait. A resume rewrites the record with the current boot id and the new pid, so a
later belt process on the same boot waits on the resumed worker. The run store keeps the
last 20 000 characters of the resume context per run; records written before #686 carry no
context and resume with the short generic prompt "Continue the interrupted work."

A hold refuses the operation with a `ControllerError`. `to_dict()` returns its
`code`, `category`, `retryable` and `required_action`. Holds are checked by
`acquire_lease`, `approve_contract`, `schedule_next_milestone`,
`request_final_qa`, `process_ci_notification`, `record_review_verdict`,
`record_repair`, `record_targeted_verification`, `enqueue_outbox` and
`reconcile_outbox`, and when replaying a historical worker receipt.

| Code | Category, retryable | Trigger |
| --- | --- | --- |
| `worktree_lease_busy` | `INFRA_WAIT`, yes | An `ACTIVE` lease on an overlapping worktree (same path, parent or child, after `realpath` and `normcase`) belongs to another feature, or the feature already holds one lease and asks for a second. A concurrent insert that loses the unique active-lease index raises the same code. |
| `worktree_writer_unverified` | `ACCEPTANCE_GAP`, no | An overlapping lease ended (expiry, checkpoint, recovery, verification request or block) and no supervisor attests that its writers terminated, or a start intent of it was not removed (#824). Not a take-over lease that started nothing (#824). |
| `worktree_history_unknown` | `ACCEPTANCE_GAP`, no | The database was created before the verifier-history marker existed (legacy schema), so earlier verifier writers cannot be ruled out. It holds every worktree in that database. |

How to see a hold:

- The local board shows a `Worktree hold` row in the feature facts, and the
  next action `WAIT FOR WORKTREE SUPERVISION`. The same values are the
  `worktree_hold` and `next_safe_action` fields of `Controller.get_feature`.
- A refused call carries the code and `required_action` described above.
  There is no `apipe` subcommand that lists holds.

Recovery:

1. `worktree_lease_busy`: wait. It is retryable. The other lease ends by
   `record_checkpoint`, `request_milestone_verification`, an external block, or
   `expire_leases` once its TTL passes. Ending a supervised lease also stops and
   verifies its processes, and is refused while they cannot be verified.
2. `worktree_writer_unverified`: the hold lifts only when a `TrustedSupervisor`
   returns exactly `True` from `attests_writers_terminated(worktree, lease_id)`
   for every ended overlapping lease, and only for a lease with no start intent
   left ("Start intents" above; no attestation and no proof lifts that one). In production that is a controller built
   with `Controller(db, process_supervisor=ProcessSupervisor(...))`, which wraps
   it in `ProcessSupervisorAttestation`. Workers must be launched with
   `spawn_supervised_process` from that same instance. Recovery with
   `recover_interrupted_worker` (or expiry or the other release operations)
   then terminates and verifies the roots. A supervisor that did not spawn the
   lease's roots, or any restarted controller, cannot attest, so the hold
   stays until `apipe run` can release it on proof (above). Do not reuse the worktree, delete its lease rows or edit the
   database to clear it.
3. `worktree_history_unknown`: unsupported to clear. Start a fresh controller
   database, or keep the legacy one read-only. A supervisor does not lift it.

`ProcessSupervisorAttestation` attests verifier isolation
(`attests_verifier_isolation`) while its supervisor is available, so
`verify-milestone` runs on Linux (the limits of that isolation are listed above). It
does not provide supervised outbox dispatch (`attests_supervised_dispatch` is
always false), so outbox dispatch stays refused.

Reviews require a distinct, authorized reviewer run whose identity is bound to
its controller-issued assignment and native session, not a reviewer name supplied
by the submitter. The reviewer cannot be an implementer for the candidate under
review. Approval must identify the exact repository, PR, full head SHA, contract,
review result, and verifiable provenance. A targeted verification is bound to the
stored original reviewer and cited repair; two matching caller-provided names
are insufficient. A role configuration that says “read only” is not proof of
independence or permission enforcement. Release still requires the existing
authoritative merge checks and final approval policy.

Codex subagents [inherit their parent session's sandbox](https://learn.chatgpt.com/docs/agent-configuration/subagents). A reviewer child of a
workspace-write implementation session therefore cannot obtain an independently
enforced read-only sandbox from its role instructions. A Codex implementation
should evaluate a separately launched read-only review session, with its own
controller assignment and native identity, and use native delegation inside
that session only where useful. The controller must still authenticate and bind
the review receipt; a second session alone does not establish that boundary.
Do not silently weaken reviewer isolation to fit a single parent.

CI evidence must come from an authorized GitHub policy/check reader, not a
worker- or board-supplied `SUCCESS` flag. Bind the receipt to repository, PR,
full current head and base, required-check policy and observed result. Recheck
the PR snapshot at the handoff and before release; changed head/base, a closed
PR, missing checks, stale or malformed evidence, or a superseded wait cannot
authorize review. Authentication and transient retrieval failures are not source
failures and remain safe retryable waits or actionable diagnostics. Required
check failures return actual evidence to the implementation flow.

## Durable waits and recovery

When checks are pending, persist the owned task's versioned wait generation and
the intended independent reviewer. A wait is an explicit opt-in from the active
owned worker run after PR publication; legacy scheduled cards and free-text
reasons are not implicitly converted into waits. A bounded non-agent tick may re-read CI;
elapsed time or retry count never proves success. Pending CI consumes no
substantive review or source-repair allowance. Apply a result only if the
generation, task ownership, PR snapshot and reviewer assignment still match.
An atomic compare-and-set and payload-bound idempotency key ensure duplicate,
concurrent, restarted, or replayed ticks produce at most one handoff. Preserve
the original reviewer and verification metadata across a repair. A pending tick
does not schedule a worker, clear human/dependency/quota holds, complete a task,
or merge a PR. On success it requests the recorded reviewer; on failed checks it
returns evidence to the implementer through the existing flow.

A check that ended `cancelled` is a failed check only when a step of the job
behind it failed: with `ci.cancel_run_on_failure` a failing job cancels its own
run. A job without a failed step was cancelled from outside and stays
"cancelled", as does one whose steps cannot be read or cannot be tied to the
check on the exact head (#792). This changes who gets the evidence, not what is
green: a cancelled check never satisfies a required check.

A commit that a worker pushed is not dropped because its pull request could not
be read. Verification may start from a commit that the remote-tracking ref
shows as pushed; CI admission, review and merge decision wait until GitHub
shows that commit as the head of an open pull request of the same branch (#792).

Recovery fences the old owner before a replacement can write. It preserves
committed and dirty work, review history, and spent budgets; it cleans only
resources whose ownership is established. Unknown process state, unsupported
cancellation, or missing terminal evidence is an explicit hold, not a completed
run. No automatic reset of review history or inferred successful cleanup.

## Existing implementation and gaps

- `codex_adapter.py` implements the same adapter contract over an injectable `codex app-server` stdio
  transport (issue #134, PR 1). It is tested only against a fake that replays shapes recorded by the
  probes (`tests/test_codex_adapter.py`, registered in the shared conformance suite); no live run exists.
  Every capability stays `unverified` until the owner runs `scripts/probe_codex_adapter_live.py`.
- `claude_adapter.py` (#274) drives headless Claude Code (`claude -p`, `--output-format stream-json`) in the
  lease worktree through an injectable transport (`SubprocessTransport` in its own process group; offline
  fake `tests/conformance/claude_fake.py`, registered in the shared conformance suite). Roles, tools and
  access come from `agent_roles_data/manifest.json`; read-only roles get `--tools` limited to their read tools (no Bash/MCP), `--disallowedTools` naming
  shell, write and delegation tools, `dontAsk` mode and `--permission-prompts none`; every run gets
  `--max-turns`, a wall-clock timeout and `--strict-mcp-config`
  (never `--bare`); write roles get `--setting-sources project,local`; the prompt follows a `--` separator; init `mcp_server_errors`/`plugin_errors` fail the
  run; the final `result` event is authoritative, not the exit code, and error results are read from
  `errors`; the model comes from `DispatchRouter` when one is given (routing record in the receipt,
  refusal with no fallback). Receipts are launcher-observed claims with the session id, exit status, a
  bounded output excerpt and reported files touched. Confirmed by the live probe of 2026-12-13 (Windows
  native, [#136](https://github.com/janne022/agentic-pipeline/issues/136)): the stream-json event shapes
  of a completed run (zero malformed events, `success` result) and `--session-id` on a fresh start (the
  run completed with the adapter's session check passing). Still unverified until a further probe
  (`not_verified`): `--resume`,
  the exact `--tools`/`--disallowedTools`/`dontAsk`/`--permission-prompts` semantics (so read-only enforcement),
  the `Task` vs `Agent` tool name, the init error field names, result error subtypes, and group
  termination with a real `claude`. Unrecognised or inconsistent output resolves to `unknown`.
- **What a read-only run loads (#781).** The reviewed worker can write everything in its worktree, so a
  read-only run (`qa-judge` and every other read-only role, on a start and on a resume) loads none of it:
  `--restricted`, `--setting-sources user`, `--disable-slash-commands`, `--strict-mcp-config`, no
  `--mcp-config`, `--settings` holding only the guard hook as `apipe install claude` renders it, and
  `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`. It loads managed settings,
  that hook, the role instructions of the installed station and the belt's prompt: no project or user
  settings, hooks, agents, skills, commands, MCP servers or `CLAUDE.md`. The working directory is still the
  worktree, so the reviewer reads the files there as data. From the inherited environment the adapter removes
  the variables that would load project files again or switch the hook off
  (`claude_adapter.REVIEWER_REMOVED_ENV`) and `PATH` entries that are relative or inside the worktree, and it
  sets `APIPE_HOME` to the station's checkout. It refuses to start (`unsafe_reviewer_permissions`) when any of
  this is missing, or when the station or the `claude` path is inside the worktree. This needs Claude Code
  2.1.248 or later; there is no fallback. Not covered: a worker runs as the same user, so it can change files
  outside its worktree that the user can write, the station and `claude` among them. That the flags have this
  effect was observed once by hand (the comment on #781); the tests check what is passed, not what Claude Code
  does with it.
- **What a write run loads.** `--setting-sources project,local` in the worktree: its settings files with their
  hooks, permissions, environment and default agent, `CLAUDE.md` and what it imports, its agents (the role
  file named by `--agent`), skills and commands; `.mcp.json` is not loaded (`--strict-mcp-config`). A worker
  can write these, so a worker of an earlier milestone can influence a later one. This is not closed.
- Codex and OpenCode have no equivalent of the read-only isolation: their adapters start in the worktree with
  its project instructions and configuration. `apipe run` has no belt ports for them.
- `opencode_adapter.py` implements role-scoped server runs, observation,
  cancellation, persisted-session inspection, launcher-observed receipts, and
  controller verification requests for OpenCode `1.18.10`. It refuses review
  receipts because a local role and session are not an authenticated owner; CI
  evidence remains outside the adapter. A live disposable probe records the
  supported and refused paths in `docs/opencode-integration.md`.
- `controller.py` has a SQLite journal, payload-bound idempotency, milestone
  leases, and owned-resource recovery. Its candidate review entry points accept
  caller-provided identities; they are not yet the authenticated boundary
  specified here. A CI `SUCCESS` for the current head is admitted only with a
  `ci_verdict` receipt for that exact head and a per-run credential that the
  controller process issued (`_controller_ci.py`, `ci_admission.py`, Linux only;
  `apipe controller observe-ci` is the supported path). `PENDING`, `FAILED`,
  `CANCELLED` and `STALE` are taken from the caller. A notification for another head
  is journaled and ignored, a changed head or PR invalidates a recorded success, QA
  requests cannot create success from their own argument, and review claims require
  an eligible stage and current success. These local consistency checks do not prove
  who performed review; pre-existing success records are not independently
  revalidated on database open. `submit_release` never invokes its caller-supplied
  provider callback. Without `release: {enabled: true}` in `.apipe/pipeline.yaml`
  (off by default) it merges nothing: an ineligible feature is refused with
  `release_not_eligible` before `release_disabled` is checked, and an eligible one
  is refused with `release_disabled`. With it, it requires release
  eligibility, a bound PR, the reviewed head, CI `SUCCESS`, traceability, an approval
  on that head by a reviewer name that never held a worker lease, and no open failure
  decision; it journals `RELEASE_MERGE_REQUESTED` (feature state `MERGING`) before
  it calls `merge-exec` with that head pinned, then records `RELEASE_MERGED` or
  `RELEASE_MERGE_REFUSED` (#277). A request with no known outcome stays `MERGING`.
  Reviewer names are not authenticated, so the local state checks alone are not proof
  of release authority; `merge-exec` makes its own live checks.
  Its gate condition (also that of `merge-decision` and `apipe run`, #838) runs
  the diff gates and every gate without a CI job locally, and takes a command
  gate from its job in the generated workflow: GitHub Actions, `pull_request`,
  this repository, the exact head, the newest run and attempt, `success`. A diff
  that changes what CI runs is judged by local runs only. The test suite is not
  run a second, independent time before the merge; GitHub's result is taken.
  Local release evaluation also requires each milestone to point to a valid,
  clean, passing evidence record for the same feature, milestone, repository,
  head, and contract; this consistency check reads local evidence rows and
  does not authenticate their provenance.
- The repair path invalidates old milestone evidence and queues milestones for
  verification on the repaired head before targeted review. The current
  verifier executes a caller-specified command and is not an authenticated
  harness receipt, so this does not establish independent review or release
  authority. Targeted verification checks the reviewer against the recorded
  defect receipt; it authenticates that identity only where `approvals.require_signature` demands a signed
  verdict (above).
  Repair admission checks the recorded defect references and current head, and
  reads the change and its paths from the feature's worktree (#384). Adding the
  diff to the idempotency payload makes retries of older repair receipts fail
  closed with a payload conflict; they need explicit recovery, not silent replay.
- `verify_landing` reads the merged GitHub PR and target branch independently
  of the local worktree, checks commit ancestry and the changed paths' content
  and deletions, and fences the result against a changed controller revision.
  It takes a `MERGING` feature and, for a merge made by hand (#855), a
  `QA_APPROVED` one; no other state. From `QA_APPROVED` the final QA receipt
  (`mergeprovenance.controller_receipt`, below) and the conditions of
  `evaluate_release` must still hold for the current head and contract, checked
  again in the writing transaction (`landing_approval_not_current`; a worktree
  hold alone does not refuse). `LANDING_VERIFIED` then records
  `submitted_by_controller: false` and `merged_by` (the login GitHub names, or
  null) and no merge decision; from `MERGING` it records
  `submitted_by_controller: true`. Records written before #855 carry neither.
  So `LANDED_VERIFIED` does not imply a `RELEASE_MERGE_REQUESTED` event. It
  holds the release lock of `submit_release` and `resolve_unmerged`.
  Its readback is a point-in-time observation and only supports GitHub; it does
  not establish that the earlier CI or review evidence was authenticated.
  The requested target branch must match the merged PR, but is not yet bound to
  an independently configured target in controller state.
  Existing `LANDED_VERIFIED` records produced by older local-worktree checks
  are not automatically revalidated and must not be treated as this evidence.
- `resolve_unmerged` (`apipe controller resolve-unmerged --feature F
  --expected-revision N --approver NAME --idempotency-key K`, #789) is the
  owner's way out of `MERGING` when the merge did not happen. It applies only to
  the latest `RELEASE_MERGE_REQUESTED` without a recorded outcome, while the
  feature still has that request's repository, PR and head and an approved QA.
  It reads the PR ten times through the timed `gh` path, 4 s before each read.
  Every read must succeed and show `state` `OPEN` or `CLOSED`, `mergedAt`,
  `mergeCommit` and `autoMergeRequest` null, and the requested head. Anything
  else is refused and changes nothing (`release_pr_merged` points to
  `verify_landing`; `release_unmerged_unproven` otherwise). On success the
  feature returns to `QA_APPROVED` and `RELEASE_UNMERGED_RESOLVED` records the
  approver, the time and each read. The old `submit_release` key is then refused
  (`release_resolved_unmerged`); a new key passes every release check again.
  `submit_release` and `resolve_unmerged` hold one OS lock file per feature next
  to the database (`release_in_progress`), so a request whose process is still
  running cannot be resolved.
  Limits: the approver name is not authenticated (a name that held a lease on
  the feature is refused, and `approvals.require_signature` does not cover this
  operation); the lock does not reach between Windows and WSL sharing one
  database; the reads are point-in-time and do not show a merge GitHub performs
  later, for example from a merge queue or a `gh` process that outlived a killed
  controller.
  `merge-exec` treats a merge command ended by a signal as unknown. It reports a
  refusal after two reads that show the PR unmerged only when `gh` itself exited
  non-zero with a listed message that says nothing was merged; any other ending
  re-reads in full and, without a merge to show, is unknown, never a refusal: GitHub
  may still perform it, queued or with auto-merge armed (#829).
- `apipe run` and the merge (#829). With `release: {enabled: true, auto_merge:
  true}` in the manifest of the controller's root, after a `mergeable` decision the
  belt calls `submit_release` with the reviewed head and `repo.default_branch`
  pinned, then `verify_landing`. The setting covers only the repository the
  manifest's `repo:` block names, and not from the feature's worktree or a linked
  worktree; a setting switched on during a run does not count for it, and
  `--no-merge` ends one run with the decision. The key names the head and the
  number of its attempts the journal shows as refused or resolved unmerged, so it
  stays the same until one of those is recorded. With a pinned base `merge-exec`
  also refuses a diff on a path the base changed since the branch left it, and a
  comparison it cannot read completely: `verify_landing` would refuse that landing.
  It also leaves to the owner a diff on a path that `release.owner_paths` names
  (README), or on another spelling of the enforcement list; the list is journalled
  in `RELEASE_MERGE_REQUESTED`. So is a diff on a file that a gate command of the
  base's manifest names (README states the limit of that rule).
  With `release.full_suite` the newest `workflow_dispatch` run of that workflow
  on the exact head must also have succeeded: the belt reads it before
  `submit_release`, dispatches the workflow where there is none and ends (the next
  `apipe run` goes on), and `merge-exec` reads it again right before the merge.
  The suite runs on the head, not on the merge result with a newer base, and
  GitHub dispatches it only once the file is on the default branch; until then
  nothing is merged.
  A run that finds `MERGING` merges nothing: it verifies a landing GitHub shows,
  against the base the request pinned, and otherwise stops with the
  `resolve-unmerged` command. GitHub has no expected-base precondition, so a PR
  retargeted during the merge command lands elsewhere and stays `MERGING`.
- `apipe run` and a merge made by hand (#855). At `QA_APPROVED`, before the merge
  decision and also with automatic merge off or `--no-merge`, the belt reads the
  recorded pull request once by number. Merged at the approved head: it calls
  `verify_landing` against the default branch of the controller root's manifest
  (without one, the PR's base). Merged at another head, closed without a merge,
  or a refused `verify_landing`: a stop that records nothing. Open or
  unreadable: the merge decision as before.
- The current active-lease check validates an ID and expiry, but does not
  authenticate the calling process; feature state exposes active lease IDs,
  and the CLI accepts worker and run identifiers from the caller. A portable
  wait must first bind the native session and run to a trusted controller-owned
  assignment and lease generation. A copied lease ID is not ownership proof.
  A model-supplied session ID or token in a shared readable worktree is also not
  sufficient; the launcher needs a protected credential or authenticated
  process channel that the worker cannot forge.
  The current portable controller also has no configured non-agent CI tick or
  durable published-PR handoff, so a new standalone polling loop would not
  establish that boundary.
- `ci_verdict.py` reads required checks for a PR's head and base and rechecks the
  snapshot. Its receipt is useful input to a trusted wait consumer; integrating
  it with the portable controller still requires a protected admission path.
  Legacy branch protection must also be readable: a ruleset alone cannot prove
  that no additional legacy checks exist. When the legacy endpoint returns 404,
  a ruleset-only branch is accepted only if branch metadata says classic
  protection is disabled and an administrator-visible GraphQL rule list is
  completely empty. A missing, ambiguous or inaccessible list remains a hold.
  Required commit statuses are checked alongside check runs; app-bound contexts
  still require a matching check run from that app. This does not authenticate
  the observer as a controller handoff authority.
- `ci_wait.py` uses Hermes scheduled-wait APIs and an expected event/generation
  check. Its native dependency and first-party ownership boundary are not a
  portable implementation. Preserve the existing Hermes route and tests.
- `mergeprovenance.py` validates a completed independent native reviewer run
  and binds it to the PR, full head and posted comment using a read-only Hermes
  board snapshot. `mergedecide.py` separately checks live CI and provenance.
  A portable provenance source must provide equivalent trusted evidence; it
  must not bypass or weaken the existing merge decision.
- Controller features have their own source for that condition (#794). The caller
  names it: `apipe run`, `submit_release`, and `merge-decision` / `merge-exec`
  with `--feature <f> [--db <controller.db>]`. Without a name the kanban path
  above applies; nothing is guessed. `mergeprovenance.controller_receipt` reads
  the controller database read-only at the time of the decision and requires: the
  latest QA event of the feature is an approval (`REVIEW_APPROVED`, or a passed
  targeted verification); repository, PR, head and contract of that receipt and
  of the feature equal the ones being decided; `qa_state=APPROVED`,
  `ci_state=SUCCESS`, `feature_state` `QA_APPROVED` or `MERGE_READY` (`MERGING`
  only inside `submit_release`); and the reviewer held no worker lease of the
  feature (a feature with no lease does not qualify). A database that cannot be
  read blocks. A negative comment naming the head still blocks: here every PR
  comment counts, the author's own and short head citations included, and
  comments that cannot be read block. The decision also blocks, with or without
  `approvals.require_signature`, when git cannot read the feature's worktree.
  The evidence names feature, revision, reviewer and head. GitHub does not authenticate it: reviewer names are plain
  strings and whoever runs as the same OS user can write the database or call
  the controller CLI's review commands.
  Another feature in the same database that is bound to the same repository, PR
  and head, and whose latest QA verdict is a defect or a failed verification,
  blocks too; the evidence names it.
  That other feature cannot record an approval for the same head: after
  a defect the only approval left is the targeted verification of a repair, which needs a new head. To clear
  the block, answer that feature (record its repair, which moves it off this head, then verify it) or push a
  new commit. A new commit takes the negative verdict off the PR head, but the decision then needs an approval
  on that new head; a feature that already holds an approval gets one only as "Review after a new head" below
  says.
  **`submit_release` therefore merges on the controller receipt** when no
  `merge_exec_fn` is injected: it no longer needs a posted approval comment with
  kanban provenance. While review verdicts are unsigned (the default), a process
  with a shell that records a review under a name that held no lease can produce
  that receipt, and nothing on GitHub has to agree; a negative comment naming the
  head still blocks.
- With `approvals.require_signature: [review_verdict]` both QA verdict writes
  need a signature by an allowed signer named as the reviewer: `record-review`
  (payload kind `review_verdict`) and `verify-targeted` (payload kind
  `targeted_verification`, which also names the contract), each with
  `--print-payload` and `--signature-file`. The receipt verifies the signature of
  the approval again, so an approval recorded before the setting does not count,
  and it blocks when a manifest is invalid. The setting and the allowed signers are read from the controller's
  root and from the main checkout of the feature's worktree (`apipe run` has no
  `--repo`, so its root is the installation); the candidate worktree's own
  manifest is not read. A setting kept only in another `--repo` root is not seen
  by `apipe run`, `merge-decision` or `merge-exec`, and a bare repository has no
  main checkout to read. For a submodule or a `--separate-git-dir` target git names the git directory
  instead of the checkout, so a setting kept only in that target is not seen (#811). `apipe run` cannot sign: it stops before it starts a
  reviewer and prints the command. After a worker ran under `apipe run`, another
  process is refused with `worktree_writer_unverified` (#168) until a later `apipe run`
  has released that hold on proof ("Releasing a stranded hold"); the belt's stop message
  says to run `apipe run` once first.

Cross-feature dependencies are journaled and shown on the local board. They
currently hold scheduling, acquisition, verification, successful CI admission,
review and release, including when a predecessor has a local `LANDED_VERIFIED`
flag. Trusted predecessor completion and reopening are not yet implemented, so
the hold cannot automatically clear; dependencies can be edited only while the
dependent feature is a draft, and adding them requires no prior outbox action.
Milestone dependencies remain scoped
to their feature contract. This is a fail-closed interim behavior, not complete
dependency support.
The board reports this hold as `WAIT_FOR_DEPENDENCIES`. It takes precedence over
`WAIT FOR WORKTREE SUPERVISION`: a feature with both holds reports only
`WAIT_FOR_DEPENDENCIES` as its next action (the worktree hold still appears in
`worktree_hold`).

Duplicate lease-acquisition receipts are refused once the lease is expired,
replaced, or its feature revision changes. Lease expiration updates the lease,
milestone, feature revision, and journal in one transaction. This local ledger
does not authenticate the worker or prove that an expired process has stopped.
Journal event enum for events recorded against a milestone, listed once (the
controller writes exactly these with a milestone id):
`MILESTONE_SCHEDULED` (a schedule request; the id is the selected ready
milestone and is empty when none is ready), `MILESTONE_LEASE_ACQUIRED`,
`MILESTONE_LEASE_EXPIRED`, `MILESTONE_CHECKPOINTED`,
`RUN_EXITED_WITHOUT_TERMINAL`, `REQUEST_MILESTONE_VERIFICATION`,
`WORKER_NOTE_RECORDED` (what a run records for a later one; changes no state), `FAILURE_DECISION_RESOLVED`,
`MILESTONE_VERIFIED`, `BLOCKED_EXTERNAL`, `FINAL_QA_REFUSED` (final-QA
admission refused because milestones are missing; the id is the next ready
milestone, and empty when none is ready) and `MODEL_ROUTED` (a model selection
recorded for the milestone) and `MODEL_DISPATCH_ROUTED` (a dispatch routing
record). Every other event is feature-level and carries no
milestone id: `FEATURE_CREATED`, `FEATURE_CARD_UPDATED`,
`FEATURE_DEPENDENCIES_UPDATED`, `CONTRACT_APPROVED`,
`EVIDENCE_INVALIDATED_BY_MUTATION`, `FINAL_QA_ELIGIBLE`,
`CI_NOTIFICATION_PROCESSED`, `REPAIR_RECORDED`, `LANDING_VERIFIED`,
`PRODUCT_DIRECTION_APPROVED`, `TEST_CORRECTION_REQUESTED`,
`TEST_CORRECTION_APPROVED`, `TEST_CORRECTION_REJECTED`, `RUN_TRACE_NOTE`,
`RELEASE_MERGE_REQUESTED`, `RELEASE_MERGED`, `RELEASE_MERGE_REFUSED`,
`RELEASE_UNMERGED_RESOLVED`, and the
review and targeted-verification events (`SUBSTANTIVE_DEFECT_RECORDED`,
`REVIEW_APPROVED`, `REVIEW_INCONCLUSIVE`, `TARGETED_VERIFICATION_RECORDED`,
`TARGETED_VERIFICATION_FAILED`).
Historical expirations from before `MILESTONE_LEASE_EXPIRED` existed are not
backfilled.
A worker whose own lease expired and which retries the same acquisition receipt
is refused with `stale_or_fenced_lease`. This is the intended fence. The worker
must re-read the feature state (the revision advanced at expiry), then acquire
again with a new idempotency key.
Likewise, a scheduling replay is compared against the feature revision only. If
an unrelated change has advanced the revision since the receipt was made, the
replay fails with `stale_schedule_receipt`. Callers must re-read the feature
state and decide again; they must not retry the old receipt.
Expiry frees the local lease, but does not terminate a prior process. A new
claim can therefore overlap physically with an old writer on the same worktree.
Do not dispatch replacement workers into that worktree until an enforceable
process fence or per-attempt worktree isolation and integration ownership are
implemented and verified.
Milestone verification requires verified prerequisites and a released worker
lease, and binds supplied artifacts to its idempotency payload. Receipts created
before that binding fail closed on replay and need explicit recovery. These
local checks do not authenticate the executor or its selected command.
The source check after verification compares Git HEAD, tracked changes (working
tree and index) and non-ignored untracked files (`git ls-files --others
--exclude-standard`), exempting only the receipt paths the caller allows
(including the generated receipt and prior receipts). A file the verifier writes
that matches `.gitignore`, or one of those allowed receipt paths, is not
detected.
Integration readiness follows current milestone evidence. A feature with
several milestones verified at different commits therefore stays `ACTIVE`
until every milestone has been re-verified at the final head; evidence from an
earlier commit does not count once the head moves.

The candidate controller's merge path is off unless the repository's manifest
turns it on with `release: {enabled: true}`, which is the owner's cutover
decision; `apipe run` calls it only with `release.auto_merge` as well (#829). `evaluate_release` stays shadow-only. The existing planner final approval
and GitHub merge authority remain in force; a board action or adapter result cannot
activate or replace them.

For a read-only troubleshooting observation, run
`python -m agentic_pipeline.ci_snapshot --repo OWNER/REPO --pr NUMBER --expected-head SHA --expected-base BRANCH`.
The result always identifies itself as non-authoritative and does not change
pipeline state. It wraps the existing portable CI observer and checks PR
identity and required-check policy around the CI read, but cannot prevent a
change and reversal between reads or authenticate the observer. A passing
result is not permission to advance review or release. When the observer
returns `pending`, `auth_error` or `transient_error` before any CI receipt
exists, the result reports `head` and `base` as empty strings; the PR identity
is in the `snapshot` field.

## State-transition, error and capability tables

These tables describe the current candidate controller and adapters as frozen in
v1. See "Changing the contract" for how they change.

### Feature state transitions

Source of truth: `FEATURE_TRANSITIONS` in `src/agentic_pipeline/controller.py`;
`tests/test_lifecycle_contract_doc.py` fails if this table drifts from it. A
transition outside the table is refused. Milestone states
(`MILESTONE_TRANSITIONS`) are scoped to their feature and follow the lease
rules above.

| From | Allowed next states |
| --- | --- |
| `DRAFT` | `CONTRACT_APPROVED`, `CANCELLED` |
| `CONTRACT_APPROVED` | `READY`, `PAUSED`, `CANCELLED`, `SUPERSEDED` |
| `READY` | `ACTIVE`, `PAUSED`, `BLOCKED_EXTERNAL`, `CANCELLED`, `SUPERSEDED` |
| `ACTIVE` | `READY`, `ACTIVE`, `INTEGRATION_READY`, `PAUSED`, `BLOCKED_EXTERNAL`, `CANCELLED`, `SUPERSEDED` |
| `INTEGRATION_READY` | `ACTIVE`, `CI_WAIT`, `QA_READY`, `PAUSED`, `BLOCKED_EXTERNAL`, `CANCELLED` |
| `CI_WAIT` | `ACTIVE`, `CI_WAIT`, `QA_READY`, `PAUSED`, `BLOCKED_EXTERNAL`, `CANCELLED` |
| `QA_READY` | `ACTIVE`, `CI_WAIT`, `QA_DEFECTS`, `QA_APPROVED`, `PAUSED`, `BLOCKED_EXTERNAL` |
| `QA_DEFECTS` | `ACTIVE`, `CI_WAIT`, `QA_READY`, `PAUSED`, `BLOCKED_EXTERNAL`, `CANCELLED` |
| `QA_APPROVED` | `ACTIVE`, `CI_WAIT`, `MERGE_READY`, `LANDED_VERIFIED`, `PAUSED`, `BLOCKED_EXTERNAL` |
| `MERGE_READY` | `ACTIVE`, `CI_WAIT`, `MERGING`, `PAUSED`, `BLOCKED_EXTERNAL` |
| `MERGING` | `ACTIVE`, `MERGE_RETRY`, `LANDED_VERIFIED`, `BLOCKED_EXTERNAL` |
| `MERGE_RETRY` | `ACTIVE`, `CI_WAIT`, `MERGING`, `BLOCKED_EXTERNAL` |
| `LANDED_VERIFIED` | none (terminal) |
| `PAUSED` | `READY`, `ACTIVE`, `INTEGRATION_READY`, `CI_WAIT`, `QA_READY`, `CANCELLED` |
| `BLOCKED_EXTERNAL` | `READY`, `ACTIVE`, `CI_WAIT`, `QA_READY`, `CANCELLED` |
| `CANCELLED` | none (terminal) |
| `SUPERSEDED` | none (terminal) |

The release operations write the state directly, outside this table: `submit_release` moves `QA_APPROVED`
or `MERGE_READY` to `MERGING` and back when the merge is refused, and `resolve_unmerged` moves `MERGING`
to `QA_APPROVED`.

An `INCONCLUSIVE` review verdict keeps the feature in `QA_READY`, sets
`qa_state` to `INCONCLUSIVE` and spends no substantive QA budget. A further
`record_review_verdict` is refused (`review_not_eligible`) until
`request_final_qa`, or a `SUCCESS` CI result for the same head, re-admits the
feature, which sets `qa_state` back to `ELIGIBLE`.

### Review after a new head (#763)

A feature has one substantive review. It can have a further one only when a new
head replaced an approval. `record_review_verdict` decides this from the journal
and the feature row, never from an argument, and refuses with
`qa_budget_exhausted` unless all of these hold:

- the latest verdict of the feature is an approval (`REVIEW_APPROVED` or
  `TARGETED_VERIFICATION_RECORDED`); defects and a failed targeted verification
  are not, and an inconclusive review is not a verdict (it neither opens nor
  closes this);
- that approval was recorded under the current contract, so re-approving a
  changed contract opens nothing;
- its head is not the current head;
- the feature has not landed;
- fewer than two further reviews were recorded under this contract
  (`MAX_REVIEWS_AFTER_APPROVAL` in `_controller_release.py`).

**A stored signature approves once.** Where signatures are demanded, a further
review is also refused (`review_head_already_reviewed`) when the journal already
holds a verdict of the feature for that head, whatever the contract or the
verdict was: the `review_verdict` payload has no nonce, so the stored signature
would verify again after the head moved back. The way out is a new commit on top,
taken in, verified and reviewed with its own signature. Unsigned verdicts have
no such rule: there is no signature to replay. A targeted verification follows
the same rule (#823): with two repairs a later one can end on a head that already
has a verdict, after the head moved back to one of its ancestors. In signed mode
`record_repair` refuses such a new head, before the repair round is used (commit on
top, push, record the repair with that head), and `record_targeted_verification`
refuses it too, for a repair recorded before the setting was on; from there the
pull request can only be merged by hand or the work continued in a new feature.

The new review is a full review with the usual conditions (eligible final QA,
CI `SUCCESS`, a signature where one is demanded), and every milestone needs
current verification evidence on the new head (`review_evidence_not_current`).
The old approval counts for nothing on that head: the controller receipt and the
release checks name the head. The way there is `invalidate-mutation` with the
new head, `verify-milestone` for every milestone in dependency order, CI on the
new head, then the review. `apipe run` does not take these steps by itself.

**Two repairs per contract (#823, ADR-06).** A feature can record two repairs
under one contract (`MAX_REPAIRS`). The first answers the defects of a full
review. A further one starts when the latest verdict is a defect verdict on the
current head: a failed targeted verification of the repaired head, or a further
full review (above). Its defects are those of that verdict only, and it goes the
whole way again: repair lease, pushed commit, `record_repair`, verification of
every milestone, CI, targeted verification of the exact head by the original
reviewer. A third is refused (`repair_budget_exhausted`); the feature stays
`QA_DEFECTS` and gets no further review through a later head. The further full
reviews add no repairs: the count is every `REPAIR_RECORDED` of the contract.
`source_repair_rounds` counts the rounds debited: one for each full review with
defects, and never less than the repairs recorded.

A failed `record_targeted_verification` journals its `defects` (`verify-targeted
--defects-json`; `apipe run` passes the reviewer's). Without defects no further
repair starts. Where verdicts are signed the signature covers them. A failed
verification that an earlier version journaled has none: `apipe run` then takes
the ones it saved in its state file for that head, and `record_repair` accepts
them as `defects`, only while no signature is demanded.

**Recorded defects wait for their repair.** While `record_repair` can still
answer them (`QA_DEFECTS`, defects recorded on the current head and contract,
a repair round left), `schedule_next_milestone` and an `acquire_lease` without
`repair=True` are refused with `repair_lease_required`: either would move the
feature out of `QA_DEFECTS`, after which no repair can be recorded. This rule
covers those two operations only. `invalidate-mutation`, a refused
`request_final_qa` for a new head, `approve-contract` and `request-verification`
under a repair lease still end the chance to record the repair. The last one
takes the head given to it: with the repaired commit, `record_repair` is refused,
and the following `verify-milestone` moves the feature out of `QA_DEFECTS`. A
repairing worker therefore runs `record-repair` and does not request
verification under its repair lease.

### Error classes

Each class says what the caller must do. Codes are those raised by the
controller (`ControllerError`) or reported by the CI observers; none is
silently retried into success.

| Class | Examples | Meaning | Caller action |
| --- | --- | --- | --- |
| Stale or fenced | `stale_or_fenced_lease`, `stale_lease_receipt`, `stale_schedule_receipt`, `stale_worker_receipt`, `stale_review_receipt`, `stale_verification_head` | Receipt or lease predates the current revision, head or owner generation. | Re-read state, decide again with a new idempotency key. Never replay the old receipt. |
| Idempotency conflict | `idempotency_payload_conflict`, `missing_idempotency_key` | Same key with a different payload, or no key. | Fix the request. A same-payload replay returns the original result. |
| Contention or hold | `worktree_lease_busy`, `worktree_writer_unverified`, `worktree_history_unknown`, `verification_lease_active`, `worktree_verification_in_progress`, `verification_writer_active` | Another lease, unverified prior writer or unknown history holds the worktree. | Wait for a trusted supervisor attestation or isolate the worktree. After a restart only `apipe run` releases it, on the proof under "Releasing a stranded hold". |
| Unsupported capability | `process_supervision_unavailable`, `verification_supervision_unsupported`, `outbox_supervision_unsupported`, `release_disabled` | The boundary needed is not provided. | Fail closed; do not fall back to weaker approval. |
| Ineligible stage | `review_not_eligible`, `review_ci_not_ready`, `repair_not_eligible`, `milestone_dependency_unsatisfied`, `invalid_ci_state` | Request is valid but the feature is not in the stage that allows it. | Advance prerequisites first. |
| Evidence failure | `artifact_verification_failed`, `verification_source_changed`, `repair_evidence_not_current`, `stale_landing_evidence`, `landing_readback_unverified` | Evidence does not match the current source or readback. | Return actual evidence to the implementer; do not mark success. |
| CI retrievable | `pending`, `auth_error`, `transient_error` (CI observers) | Not a source failure. | Safe retryable wait or actionable diagnostic; consumes no review or repair budget. |
| CI failed | failed required check (`ci_verdict.py`) | Required check failed on the exact head. | Return evidence to the implementation flow. |
| Permission denied | adapter permission-evidence refusals (`opencode_adapter.py`) | Role configuration lacks or loosens required permission evidence. | Refuse to start the run; report. |

### Per-harness capability table

Rows cover every entry in `harness_inventory.HARNESSES`. A cell may say
`supported` only with a link to a test or document that evidences it;
otherwise it must say `unverified` or `unsupported`. "Supported" here means
observed in disposable or deterministic evidence, not production-approved.

| Harness | Delegated run | Observe / cancel | Recover | Independent reviewer provenance | Exact-head CI binding |
| --- | --- | --- | --- | --- | --- |
| `codex` | supported by the raw app-server probe ([probe test](../tests/test_codex_app_server_probe.py); [findings](portable-harness-delegation.md#codex-app-server-probe)); the adapter's own run is unverified until `scripts/probe_codex_adapter_live.py` is run ([offline tests](../tests/test_codex_adapter.py)) | unverified (adapter implemented, offline fake only; the `turn/interrupt` parameters and failure/in-progress statuses were never recorded) | unverified (adapter reports interrupted state and never replays; offline fake only) | unsupported: subagents inherit the parent sandbox, reviewer receipts are refused ([findings](portable-harness-delegation.md#preliminary-harness-findings)) | unverified |
| `opencode` | supported ([adapter tests](../tests/test_opencode_adapter.py); [integration doc](opencode-integration.md)) | supported ([adapter tests](../tests/test_opencode_adapter.py)) | supported, no replay: reports completed, interrupted or missing ([adapter tests](../tests/test_opencode_adapter.py)) | unsupported: adapter refuses reviewer receipts ([adapter tests](../tests/test_opencode_adapter.py)) | unsupported: CI is outside the adapter ([integration doc](opencode-integration.md)) |
| `claude` | supported for start only: one authenticated live probe on Windows native, 2026-12-13, started both roles and completed them (issue #136; [offline tests](../tests/test_claude_adapter.py); [findings](portable-harness-delegation.md#claude-code-availability)) | supported for observing stream-json events and the terminal state only: the same probe run saw zero malformed events, state `completed` and the process exited when terminal was observed (issue #136; [offline tests](../tests/test_claude_adapter.py)); cancel and process-group kill stay unverified (cancel kills the process group; verified offline only against a stub process and the fake, never against real `claude`) | unverified (resumes a persisted session id as a new turn; never claims replay; offline fake only) | unsupported: reviewer receipts are refused, a local session does not authenticate a separate owner | unverified |

## Required conformance evidence

For each claimed harness and version, run both shared deterministic tests and a
real disposable end-to-end lifecycle from intake through delegated implementation,
pending/successful exact-head CI, independent review, and board-visible completion.
Record commands, versions, permissions, account/environment requirements and
observed results. Explicitly report untested or unsupported capabilities.

Negative controls must reject forged or unassigned reviewer identities,
self-review and a changed reviewer on targeted verification; caller-asserted
CI success; stale head/base or policy; malformed, failed, pending or unreadable
checks; duplicate and superseded waits; stale leases and concurrent claims;
interrupted and missing runs; and denied permissions. Exercise the actual CLI,
board and adapter boundaries, including restart and cancellation. Test release
admission against a concurrent state change after evaluation. Verify that failed
or administrative waits do not spend review/repair budget and that no external
merge or live board mutation occurs in disposable tests.

## Changing the contract

A change to this contract bumps the version in the title, updates the freeze
date and the commit in the status line, and lists the affected tests under
`tests/conformance` and `tests/test_lifecycle_contract_doc.py` in the PR body.
