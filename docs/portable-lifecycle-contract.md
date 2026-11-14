# Portable lifecycle and adapter contract (provisional)

**Status:** draft for issues #130 and #131. This is a target contract, not a
description of an implemented or supported integration. Native delegation has
not been verified end to end for Codex, OpenCode, or Claude Code. In particular,
a local Claude Code 2.1.315 binary started successfully but the available
profile was not authenticated, so no real Claude delegation was tested. A
documented API, a matching role name, or a mock is not evidence that an adapter
meets this contract.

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

The current draft additionally refuses a new lease when any overlapping worktree
has recorded lease history, regardless of whether the lease was released, fenced,
or expired. No trusted termination proof is available, so the hold cannot yet be
cleared through the controller. Independent verification is disabled before any
command or artifact write until a trusted supervisor and durable reservation are
implemented. The board reports the hold and unsupported verification. This is a
cooperative, same-database guard only: other databases, direct database changes,
unmanaged writers, filesystem aliases and process descendants remain outside its
enforcement. It is not a physical fence or a functional end-to-end lifecycle.
Candidate databases with existing schema and no initialization marker are held
because an older verifier may still be running without a recorded lease. A fresh
candidate schema records its marker transactionally; it does not establish
anything about other databases or processes. Running older controller versions
alongside this draft is unsupported, since they do not honor the guard. Existing
Hermes boards are not migrated by this candidate-store marker.
Generic pending outbox actions cannot be dispatched until a supervised,
durably reconciled execution boundary exists; no callback is invoked and pending
intents remain pending. Worker checkpoint and completion receipt replays are
labeled historical and never authorize worktree reuse.
The controller accepts an optional `TrustedSupervisor` as the seam for that
future runtime. Production and the CLI construct it without one, so every hold
above stands. With a supervisor, a held operation proceeds only when the
supervisor attests that prior writers terminated, that the verifier is isolated,
or that dispatch is supervised; the attestation is the supervisor's claim, not
something the controller checks. Only tests supply a supervisor today. A
feature's own active lease does not hold its worktree, except against acquiring
a second lease.

Candidate worker recovery records a logical lease fence and historical
observations, not proof of worker termination or preserved, quiescent files.
Caller-registered resource identifiers are not trusted authority to signal a
process or delete a resource; historical cleanup records are unverified too.
Recovery does not yet quarantine the worktree or make a replacement worker
safe. The required fault matrix must continue to fail until process-tree
termination and resource cleanup can be verified by a trusted boundary.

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

Recovery fences the old owner before a replacement can write. It preserves
committed and dirty work, review history, and spent budgets; it cleans only
resources whose ownership is established. Unknown process state, unsupported
cancellation, or missing terminal evidence is an explicit hold, not a completed
run. No automatic reset of review history or inferred successful cleanup.

## Existing implementation and gaps

- `controller.py` has a SQLite journal, payload-bound idempotency, milestone
  leases, and owned-resource recovery. Its current candidate review and CI
  entry points accept caller-provided identities and CI states; they are not yet
  the authenticated boundary specified here. Stale CI notifications are
  refused, a changed head or PR invalidates a recorded success, QA requests
  cannot create success from their own argument, and review claims require an
  eligible stage and current success. These local consistency
  checks do not prove who observed CI or performed review; pre-existing success
  records are not independently revalidated on database open. `submit_release`
  is disabled and never invokes its caller-supplied provider callback. Enabling
  release requires authenticated evidence, durable intent and reconciliation,
  and an atomic exact-head and intended-base precondition. Do not use the local
  state checks as proof of release authority.
  Local release evaluation also requires each milestone to point to a valid,
  clean, passing evidence record for the same feature, milestone, repository,
  head, and contract; this consistency check does not authenticate the record.
- The repair path invalidates old milestone evidence and queues milestones for
  verification on the repaired head before targeted review. The current
  verifier executes a caller-specified command and is not an authenticated
  harness receipt, so this does not establish independent review or release
  authority. Targeted verification checks the reviewer against the recorded
  defect receipt, but does not authenticate that identity.
  Repair admission checks the recorded defect references and current head, but
  does not independently verify the claimed diff or changed paths. Adding the
  diff to the idempotency payload makes retries of older repair receipts fail
  closed with a payload conflict; they need explicit recovery, not silent replay.
- `verify_landing` reads the merged GitHub PR and target branch independently
  of the local worktree, checks commit ancestry and the changed paths' content
  and deletions, and fences the result against a changed controller revision.
  Its readback is a point-in-time observation and only supports GitHub; it does
  not establish that the earlier CI or review evidence was authenticated.
  The requested target branch must match the merged PR, but is not yet bound to
  an independently configured target in controller state.
  Existing `LANDED_VERIFIED` records produced by older local-worktree checks
  are not automatically revalidated and must not be treated as this evidence.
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

Cross-feature dependencies are journaled and shown on the local board. They
currently hold scheduling, acquisition, verification, successful CI admission,
review and release, including when a predecessor has a local `LANDED_VERIFIED`
flag. Trusted predecessor completion and reopening are not yet implemented, so
the hold cannot automatically clear; dependencies can be edited only while the
dependent feature is a draft, and adding them requires no prior outbox action.
Milestone dependencies remain scoped
to their feature contract. This is a fail-closed interim behavior, not complete
dependency support.
The board reports this hold as `WAIT_FOR_DEPENDENCIES`.

Duplicate lease-acquisition receipts are refused once the lease is expired,
replaced, or its feature revision changes. Lease expiration updates the lease,
milestone, feature revision, and journal in one transaction. This local ledger
does not authenticate the worker or prove that an expired process has stopped.
The journal event is `MILESTONE_LEASE_EXPIRED`.
Expiry frees the local lease, but does not terminate a prior process. A new
claim can therefore overlap physically with an old writer on the same worktree.
Do not dispatch replacement workers into that worktree until an enforceable
process fence or per-attempt worktree isolation and integration ownership are
implemented and verified.
Milestone verification requires verified prerequisites and a released worker
lease, and binds supplied artifacts to its idempotency payload. Receipts created
before that binding fail closed on replay and need explicit recovery. These
local checks do not authenticate the executor or its selected command.

The candidate controller's merge path remains shadow/disabled until a separate
owner-authorized cutover. The existing planner final approval and GitHub merge
authority remain in force; a board action or adapter result cannot activate or
replace them.

For a read-only troubleshooting observation, run
`python -m hermes_pipeline.ci_snapshot --repo OWNER/REPO --pr NUMBER --expected-head SHA --expected-base BRANCH`.
The result always identifies itself as non-authoritative and does not change
pipeline state. It wraps the existing portable CI observer and checks PR
identity and required-check policy around the CI read, but cannot prevent a
change and reversal between reads or authenticate the observer. A passing
result is not permission to advance review or release.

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
