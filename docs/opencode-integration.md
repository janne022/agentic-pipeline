# OpenCode integration

**Status:** implemented for the tested version only. The adapter passes its
deterministic conformance tests, and the opt-in live probe exercises a
disposable project, controller, and board projection. It does not authorize
production dispatch, independent review, CI admission, or a live board
migration.

- Tested harness: OpenCode `1.18.10`.
- Adapter: `src/hermes_pipeline/opencode_adapter.py`.
- Deterministic tests: `tests/test_opencode_adapter.py`.
- Live probe: `scripts/probe_opencode_integration.py`.

Any other OpenCode version is refused by `start` and by the live probe until it
is tested and added to `SUPPORTED_VERSIONS`.

## Setup

Use an existing authenticated OpenCode account. Do not copy credentials into a
disposable tree.

```powershell
hpipe opencode version
hpipe opencode capabilities
hpipe opencode config --project . --model opencode/big-pickle --write
```

`hpipe opencode config --write` refuses to replace an existing `opencode.json`
unless `--overwrite` is passed. The generated file contains only two agents:

| Agent | Read/glob/grep/list | Edit/bash | Task delegation | External/web |
| --- | --- | --- | --- | --- |
| `hpipe-implementer` | allow | allow | deny | deny |
| `hpipe-reviewer` | allow | deny | deny | deny |

Role permissions are tool exposure, not an OS sandbox and not an authenticated
identity. The reviewer configuration is enough to observe denied write attempts
in the tested version; it is not enough to claim independent ownership.

Start the native server in the project:

```powershell
opencode serve --hostname 127.0.0.1 --port 4097
```

The adapter uses these native endpoints:

| Operation | Native surface |
| --- | --- |
| start | `POST /session`, `POST /session/:id/prompt_async` |
| observe | `GET /session/status`, `GET /session/:id/message?limit=N` |
| cancel | `POST /session/:id/abort`, then observe |
| recover | observe a persisted session; no automatic replay |
| events | `opencode run --pure --format json` |

## Lifecycle mapping

```python
from hermes_pipeline.opencode_adapter import OpenCodeAdapter, OpenCodeServer

server = OpenCodeServer(project_dir).start()
adapter = OpenCodeAdapter(project_dir=project_dir, version="1.18.10", server=server)
run = adapter.start(task, "hpipe-implementer", prompt, {
    "run_id": "run-1",
    "lease_id": lease_id,
    "head_sha": base_sha,
})
observation = adapter.observe("run-1")
adapter.bind_head("run-1", final_head_sha)
receipt = adapter.build_receipt("run-1", outcome="completed", summary="milestone done")
adapter.submit_worker_receipt(
    controller, receipt,
    expected_revision=current_revision,
    idempotency_key="opencode-verify-request",
)
server.stop()
```

`submit_worker_receipt` only calls
`controller.request_milestone_verification`. It never marks a milestone
verified, never records a review verdict, and never marks CI green. The
controller response records `worker_claim_trusted: False`.

The receipt contains the native session ID, tool names/statuses, parent/child
task session IDs, source head, lease and run identity, and a receipt digest. It
is explicitly marked `launcher_observed: true`, `authenticated: false`, and
`controller_validation_required: true`.

## Supported, unverified, and refused

| Capability | State | Evidence boundary |
| --- | --- | --- |
| Role-scoped session start | implemented | native session returned by `POST /session` |
| Observation | implemented | status, messages, tool parts |
| Cancellation | implemented | `abort` response plus observed state |
| Persisted-session inspection | partial | terminal or interrupted state is reported; in-progress work is not replayed |
| Worker receipt to controller | implemented | receipt is a claim; controller re-checks lease and revision |
| Reviewer write denial | observed in the live probe | tool exposure only, not identity or sandbox proof |
| Independent reviewer provenance | **refused** | a local role and session do not authenticate a distinct owner |
| Exact-head CI | **unsupported in the adapter** | use `portable_ci.observe_ci`; the adapter never accepts a worker-asserted CI state |
| Automatic crash recovery | **unsupported** | a new run or manual resume is required; work preservation is not inferred |
| Live board mutation | **not performed** | the probe writes only a disposable controller database |

`capabilities()` keeps implemented operations separate from operations verified
by a recorded live probe. Without a `verified=` list it reports no verified
operations, so documentation cannot be mistaken for evidence.

`submit_review_receipt` always raises
`unsupported_reviewer_provenance`. `submit_result` also refuses reviewer
receipts. `assert_distinct_reviewer` rejects the implementer as reviewer and
rejects sharing the implementer's native session.

## Negative controls

The deterministic suite covers:

- unsupported version before session creation;
- duplicate run start and unconfigured role;
- malformed event lines, foreign session identity, and missing terminal state;
- missing native session during observe/cancel/recover;
- receipt binding mismatch, forged authentication claim, observation mismatch;
- completed claim from an interrupted run;
- reviewer receipt refusal and self-review/same-session refusal;
- controller stale revision and worker-claim trust;
- malformed tool and child-session evidence.

The live probe additionally attempts concurrent claims, lease recovery,
duplicate CI events, stale-head CI, reviewer write denial, self-review, and
release admission without an authenticated review. It prints only structural
evidence, not prompts or model text.

## Live probe

```powershell
python scripts/probe_opencode_integration.py --live --scratch "$env:TEMP\ocprobe"
```

The scratch directory must be outside any repository or agent configuration
tree. The probe uses the invoking account's existing OpenCode authentication,
creates a temporary git project and controller database, and removes them unless
`--keep` is passed. It may persist normal OpenCode sessions in that account.

Expected result shape:

```json
{
  "result": "passed",
  "version": "1.18.10",
  "checks": {
    "concurrent_claim_refused": {"ok": true},
    "implementer_completed": {"ok": true},
    "independent_verification": {"ok": true},
    "reviewer_provenance_refused": {"ok": true},
    "release_not_eligible_without_authenticated_review": {"ok": true}
  },
  "not_verified": ["authenticated_reviewer_provenance", "authenticated_exact_head_ci"]
}
```

## Recorded live evidence

On 2026-11-03, the live probe ran against OpenCode `1.18.10` with the existing
authenticated account and a disposable git project:

```powershell
python scripts/probe_opencode_integration.py --live --scratch "$env:TEMP\ocprobe"
```

The probe returned `result: passed`. Observed structural checks:

| Check | Observation |
| --- | --- |
| Implementer completion | native state `completed`; `write` tool call; marker file matched |
| Controller verification | independent command verified `M1` on the committed head |
| Board visibility | board projection showed `feature_state: QA_READY`, `qa_state: ELIGIBLE` |
| Reviewer write denial | reviewer session completed with only `glob`/`read`; `reviewed.txt` absent |
| Reviewer provenance | receipt refused with `unsupported_reviewer_provenance` |
| Self-review | adapter and controller both returned `self_review_rejected` |
| Release admission | not eligible; reason `QA_NOT_APPROVED` without an authenticated review |
| Concurrent claim | second lease refused with `worktree_lease_busy` |
| Lease recovery | interrupted lease recovered to `CHECKPOINTED`, then reacquired |
| Duplicate CI event | repeated idempotency key changed no budget or attempt counters |
| Stale CI head | stale `SUCCESS` did not become `QA_READY` |
| Failed CI | failed state did not admit QA and spent no review budget |
| Cancellation | running session aborted; native state `aborted`; no replay claimed |

CI admission in this probe used a caller-supplied state and is explicitly marked
`ci_authenticated: false`. The probe writes a disposable controller database and
does not mutate a live board.

## Version-specific limits

- The JSON event shape used by `normalize_run_events` was observed on
  `1.18.10`; task evidence is the `task` tool with
  `state.metadata.parentSessionId/sessionId`.
- The server status map returned by `/session/status` is empty after an abort;
  aborted state is read from the assistant `MessageAbortedError`.
- An isolated XDG configuration without provider authentication cannot run a
  live delegation. The probe uses existing authentication instead.
- Server cancellation stops the observed native run. It does not prove that all
  child processes, persisted children, or uncommitted work are cleaned up. Use
  controller-owned resource registration and recovery for those claims.

## Boundaries preserved

- No automatic migration and no live board mutation.
- No change to existing CI gates or Hermes history.
- Merge/landing authority remains with the existing policy; this adapter does
  not submit or authorize a release.
- A failed, missing, or unreadable native observation is a hold, never a
  successful completion.
