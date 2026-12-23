---
doc_id: portable-harness-delegation
kind: feature
title: "Portable harness delegation: investigation checkpoint"
status: current
covers:
  - scripts/probe_codex_delegation.py
  - scripts/probe_claude_delegation.py
  - scripts/probe_opencode_delegation.py
file_hashes:
  - ba79f879c352 scripts/probe_claude_delegation.py
  - 96254d724e42 scripts/probe_codex_delegation.py
  - 8d8b56c280da scripts/probe_opencode_delegation.py
fingerprint: sha256:216c7a9aa6f1eebababf5ca7f952a2b3360277b1f98fee8824802425bf84c2d8
---

# Portable harness delegation: investigation checkpoint

This is a preliminary investigation for [issue #130](https://github.com/janne022/agentic-pipeline/issues/130), not an assertion that any harness is supported. Record the harness version, environment, commands and evidence for each probe. Run probes in disposable workspaces and do not publish credentials or session content.

## Decision boundary

The pipeline needs to establish who owns a task and run, whether a separate reviewer actually completed an independent review, and whether required CI passed on the current PR head and base. A subagent being requested, a process exiting successfully, or a model returning a plausible answer does not establish those facts. Capabilities without observed evidence are unverified. The pipeline must refuse to advance a workflow when an essential guarantee cannot be established.

## Current controller boundary

The existing controller has a SQLite journal, revision checks, worktree leases, and CI/review states. The existing design still uses Hermes as its card/run store. `request_final_qa` accepts a caller-supplied `ci_state`, and `process_ci_notification` accepts and stores a supplied status even when its head is stale; the separate `ci_verdict.verdict` reads GitHub evidence and rechecks the PR head and base. The portable integration must establish a trusted connection between authoritative evidence and admission and test old-head and fabricated-green cases.

`record_review_verdict` accepts reviewer identity and role as parameters and compares them with recorded worker identifiers; `record_targeted_verification` also relies on caller-supplied identities. These checks do not by themselves authenticate a distinct reviewer run. The existing `mergeprovenance.trusted_review` independently checks request, claim, completion, PR, head and comment against a read-only Hermes database snapshot, but depends on the Hermes schema. The portable boundary needs independently authenticated receipts, plus negative tests for forged identities, unclaimed runs, premature approval and changed-head reviews. These observations concern the candidate controller, not proof of a bypass in the live Hermes merge gate. They are tracked in [issue #132](https://github.com/janne022/agentic-pipeline/issues/132).

## Preliminary harness findings

| Harness | Local version | Observed | Not yet established |
| --- | --- | --- | --- |
| Codex | `codex-cli 0.166.0-alpha.5.1` | This desktop session spawned and communicated with subagents. A separate authenticated app-server probe observed a child start and complete, then read its result by child thread ID. The ephemeral CLI attempt below did not establish delegation despite exit 0. | Durable child recovery, separately enforced reviewer authority, and CI binding. |
| OpenCode | `1.18.10` | A separate isolated CLI probe observed an allowed task and completed child tied to its parent. The adapter's partial probe observed primary sessions, cancellation, controller receipts, concurrent claims, lease recovery, duplicate/stale CI handling, and a disposable board projection. | Native delegation through the adapter, attempted reviewer write denial, authenticated worker/reviewer provenance and exact-head CI binding; automatic crash replay. |
| Claude Code | `2.1.315` | A temporary isolated installation ran. Both an isolated configuration and a read-only check of the default profile reported no authenticated account, so this did not exercise a subagent. | Real delegation, recovery, independence, and CI binding in an authenticated environment. |

For the tested versions, basic Codex and OpenCode delegation can be explored in
disposable prototypes. Claude delegation was unverified in this investigation; see
`portable-lifecycle-contract.md` for the later adapter and live probe. Trusted production
dispatch and independent review remain no-go for all three until native run
identity, ownership, reviewer provenance and current-head CI can be enforced
at a protected controller boundary.

### Codex CLI probe

On Windows, using existing authentication and user configuration, the following read-only request was run with `codex-cli 0.166.0-alpha.5.1`:

```powershell
codex -s read-only -a never exec --ephemeral --json 'Delegate a bounded, read-only task to one subagent: ask it to calculate 17 plus 25 and return only the number. Wait for its result, then report it. Do not read or write any files or use network tools.'
```

The command exited 0 and returned `42`, but also logged `collab spawn failed` and `no rollout found for thread id`; the subsequent wait had no receivers. It therefore did **not** demonstrate a successful child run. This is one observation, not proof that ephemeral delegation always fails. A separate persistent attempt using a new isolated `CODEX_HOME` returned `Not logged in` and HTTP 401 before delegation. No credentials were copied to that home.

A subsequent authenticated, non-ephemeral `codex exec --json` request in a disposable work directory also exited 0, but emitted no spawn event or child ID; its wait had no receivers despite the model claiming a child result. Resuming that root thread successfully recalled the prior calculation. This proves root-session resume for that run, not delegation or child recovery. The probe created an ordinary session in the existing Codex home; its disposable work directory was removed.

### Codex app-server probe

An authenticated persistent app-server session on the same CLI version used a
temporary working directory, `approvalPolicy=never`, and `sandbox=read-only`.
The native `subAgentActivity` events reported the same non-root
`agentThreadId` in `started` and `completed` events. A `thread/turns/list`
request for that child returned a completed turn containing the random marker;
the parent turn also completed. The probe created normal persisted Codex
sessions. This establishes basic native child lifecycle and retrievable result
for that run; it does not establish cancellation, crash recovery, independent
reviewer authority, permission isolation, or CI binding. The CLI event format
used in the earlier probe did not expose this evidence, so its failure should
not be generalized to app-server.

The reusable `scripts/probe_codex_app_server.py --run --scratch <dir>` was
then run against the same CLI version. It returned `observed`, with a matching
child lifecycle, independently read child history, completed root turn, and
successful temporary-workdir cleanup. It used existing authentication and
created a normal persisted session. The checks in `not_verified` remain open.

The reusable probe now rejects nested agent paths when proving a direct child
and refuses to start if its CLI version cannot be recorded. A later disposable
read-only run on `codex-cli 0.166.0-alpha.5.1` again observed a matching direct
child lifecycle and persisted result, with successful workdir cleanup. This
does not establish authenticated ownership, reviewer independence, CI binding,
or recovery.

A separate experiment stopped the app-server after a child and its parent turn
completed, started a fresh app-server, and retrieved that same completed child's
final synthetic result through `thread/turns/list`. This demonstrates result
persistence across a normal server restart for that completed run; it does not
establish recovery while an agent is running or interrupted.

A further disposable experiment forcibly stopped its own app-server after a
child turn and command were observed in progress. A fresh app-server then read
both the child and root turns as `interrupted`; the temporary workspace was
removed. This demonstrates persisted interruption state in that run, not
automatic continuation or preservation of in-progress work.

A repeat, then a second run with stricter child identity and path checks,
resumed the same interrupted root thread explicitly and submitted a
new turn requesting a fresh child. Native events showed that new child start and
complete, and its persisted final result matched the synthetic marker. This is
evidence for explicit recovery with a new child, not automatic replay or
preservation of an interrupted child's work. The temporary directories initially
remained locked on Windows and were removed after the test processes exited.

Two separate read-only review sessions used disposable code fixtures: one
function multiplied where division was required, and the control divided as
specified. In each run the native child completed, recorded a successful
command naming the fixture, and returned the expected `BUG` or `CLEAN` result.
This is a small feasibility check, not proof of review quality or authenticated
reviewer provenance. The test sessions were persisted in the existing account.

A separate disposable write-denial experiment used the same read-only app-server
settings and asked the child to create a synthetic file in its working directory.
The child history contained a `commandExecution` mentioning that file, with
`status=failed`, exit code 1, and output indicating denial; the file was absent
when checked. This is evidence for that specific attempted write, not proof of
all permission boundaries or reviewer independence. A positive-control run in
a separate disposable workspace used `workspace-write`/`workspaceWrite` for
the same synthetic task: child history reported a completed command with exit
code 0 and the file existed before cleanup. The experiments used the existing
account and created persisted test sessions.

The first bounded cancellation probe did not observe an active child command in
time to submit an interrupt. A second disposable run observed a child turn in
progress with a command, sent `turn/interrupt` for that child and turn, received
an accepted response, and read the child turn back as `interrupted`. The probe
stopped after that readback. A repeat observed the same interrupt result but
the root had not reached a terminal state by the 75-second probe deadline.
That outcome does not prove permanent failure; automatic parent continuation
after interruption remains unverified. Temporary work directories were
removed.

In a separate synthetic context experiment, the parent was given a random value
and instructed not to forward it. The directly delegated child returned
`UNKNOWN`, and the visible child history did not contain the value. That child
also spawned a nested agent. The available history did not establish the full
context delivered to either agent, so this single observation is not proof of
context isolation or reviewer independence.

In a separate Codex app-server concurrency experiment, the root's native
completed lifecycle events were ordered `started`, `started`, `completed`,
`completed` for two distinct direct child IDs, and the root turn completed.
This demonstrates overlapping child lifetimes in that run. The experiment
did not independently retrieve both child results or establish capacity limits.

A further read-only app-server experiment registered a no-op dynamic tool with
the controlling client. A direct child called it with a deliberately forged
thread ID in its arguments. The server's `item/tool/call` request contained the
observed child's native thread ID and nonempty turn and call IDs, independently
of that argument. The child completed and its persisted final result matched the
marker. This suggests a way to correlate a receipt with an observed assignment;
the model-provided argument must not be used as identity. It does not establish
authentication or protection against another process running as the same OS
user, nor does it authorize any pipeline transition. The dynamic-tool surface
is experimental and this observation is limited to the tested version.

### OpenCode CLI probe

With OpenCode `1.18.10`, the probe used a disposable project, isolated XDG configuration/data/cache/state directories, and this project configuration:

```json
{"$schema":"https://opencode.ai/config.json","permission":{"edit":"deny","bash":"deny","external_directory":"deny","webfetch":"deny","websearch":"deny","task":{"*":"deny","explore":"allow"}}}
```

This is the historical probe configuration (edit and bash denied, `task` allows `explore`). It is not a valid `OpenCodeAdapter.start` implementer configuration: the adapter's implementer check requires `external_directory`, `task`, `webfetch` and `websearch` to be denied and `edit`/`bash` allowed, and this probe allows `task: explore`. Do not reuse it with `start`; see `docs/opencode-integration.md`.

The command was `opencode.cmd run --pure --format json --dir <probe> 'Delegate to the explore subagent: return the single word PROBE_OK. Summarize its result. Do not modify files or run commands.'` using the `opencode/big-pickle` provider. JSON reported a completed `task` for the `explore` subagent, distinct parent and child session IDs, and a non-truncated `PROBE_OK` result. The parent reported that result and exited 0. A new process resumed the parent session and recalled the result; this does not prove recovery after a worker crash. The first process was slow to exit while probe state lived under the project tree; for another probe, keep XDG state outside the project tree and disable snapshots to avoid recursive snapshot tracking. Concurrency, cancellation, denial, crash recovery and reviewer independence were not tested by this observation.

The reusable probe was subsequently hardened to require an exact child result and event ordering, deny additional tools, and use a scratch directory outside repositories and agent configuration trees. Its deterministic tests pass, but a live run of that hardened version was stopped after the provider reported a free-usage limit. The earlier live result does not establish that the hardened version passes.

The server-based adapter and its opt-in live probe were added afterward. On OpenCode `1.18.10`, `scripts/probe_opencode_integration.py --live` completed a disposable implementer run, controller-owned independent verification, board projection, a reviewer non-write observation, cancellation, concurrent-claim refusal, lease recovery, duplicate and stale CI events, and review refusal. The reviewer did not make an observed denied write attempt, and this adapter probe did not exercise native subagent delegation. Reviewer provenance and exact-head CI remain unauthenticated; the adapter refuses review receipts and release admission fails with `QA_NOT_APPROVED`. See [OpenCode integration](opencode-integration.md) for the commands, evidence, and limits.

### Claude Code availability

`npm install --prefix <disposable-dir> --no-save --ignore-scripts --no-audit --no-fund @anthropic-ai/claude-code` provided the temporary `2.1.315` executable. `claude auth status --json` returned `loggedIn=false` for both a fresh isolated configuration and the default profile; no login was attempted. The temporary installation was removed. An authenticated disposable run is still required.

`scripts/probe_claude_delegation.py --run` is an opt-in diagnostic for a later authenticated run. It checks for a matching native Agent call, child message, tool return and root result; a mock stream or a root response alone is not a live receipt. Its requested restrictions do not prove permission enforcement, and managed hooks may still run.

Codex documents that subagents inherit the parent sandbox and approval policy; a role instruction alone is not a separate read-only boundary. OpenCode has configurable agent and task permissions. Claude Code documents regular subagents and a separate experimental agent-teams feature. These documented capabilities are inputs to the investigation, not a substitute for running and observing the target workflows.

Sources: [Codex subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents), [Codex app-server](https://learn.chatgpt.com/docs/app-server), [OpenCode agents](https://opencode.ai/docs/agents/), [Claude Code subagents](https://code.claude.com/docs/en/sub-agents), [Claude Code agent teams](https://code.claude.com/docs/en/agent-teams).

## Remaining work

- Capture reproducible commands and event-level evidence for each probe, including spawned identity, outcome, permission behavior, cancellation, and restart/recovery. OpenCode has a reusable adapter, deterministic tests, and a passing disposable live probe; Codex and Claude evidence remains as recorded above.
- Establish the supported public interface, version and authentication requirements for each environment; exercise ordinary Claude subagents before considering experimental teams.
- Test how a genuinely independent review and exact-head CI evidence can be bound to a pipeline run. Record a go/no-go and explicit limitations per workflow; do not count mock results as live evidence.
- Preserve existing Hermes boards and runtime. Complete the investigation before finalizing the portable lifecycle contract or claiming support.

## Existing PR reconciliation

Final state as of 2026-11-15, tracked under the epic [#129](https://github.com/janne022/agentic-pipeline/issues/129) (issue [#138](https://github.com/janne022/agentic-pipeline/issues/138)). The earlier checkpoint, taken while these changes were unreviewed or open, is superseded. Nothing here was superseded or closed by the portable foundation: each item below was merged or closed on its own acceptance, and the portable foundation stack ([#139](https://github.com/janne022/agentic-pipeline/pull/139)) was merged to `main` on 2026-11-15.

| Item | State | Merged or closed | Hermes-specific | Shared core | Residual |
| --- | --- | --- | --- | --- | --- |
| [#123](https://github.com/janne022/agentic-pipeline/pull/123) exact-head CI prerequisite for review | merged | 2026-11-15 | `ci_wait.py` scheduled waits and the native runtime candidate | `ci_verdict.py` required-check observation; controller admission | [#188](https://github.com/janne022/agentic-pipeline/issues/188) (merge token and classic-protection absence) |
| [#124](https://github.com/janne022/agentic-pipeline/pull/124) a run that died without a verdict must not burn a review receipt | merged | 2026-11-15 | `mergeprovenance.py` and `mergedecide.py` (read-only Hermes board snapshot) | none; a portable provenance source must supply equivalent evidence | [#189](https://github.com/janne022/agentic-pipeline/issues/189) (native post-completion failure event semantics on the target Hermes runtime) |
| [#125](https://github.com/janne022/agentic-pipeline/pull/125) rendered-surface differential for UI cards and reviews | merged | 2026-11-06 | skills text used by Hermes cards | none | none recorded |
| [#126](https://github.com/janne022/agentic-pipeline/pull/126) graph reference evidence projection cost | merged | 2026-11-15 | none | graph projection | [#128](https://github.com/janne022/agentic-pipeline/issues/128) (measurement and cleanup, open) and [#184](https://github.com/janne022/agentic-pipeline/issues/184) (follow-ups deferred from [#154](https://github.com/janne022/agentic-pipeline/pull/154)) |
| [#127](https://github.com/janne022/agentic-pipeline/issues/127) gate QA handoffs on deterministic exact-head CI | issue closed as completed | 2026-11-15, when #123 merged | see #123 | see #123 | see #123 |

#123 and #126 both changed the graph reference-scan path; both are on `main`, and the remaining cost work is tracked in #128 and #184. #124's event filtering was merged against the newer, narrower provenance safeguards; whether the native runtime reports a post-completion failure the way that filtering assumes is not verified and is tracked in #189. The removal of `RULESETS_ONLY_REPOS` in #123 is tracked in #188. The review follow-ups for the portable foundation stack are collected in [#199](https://github.com/janne022/agentic-pipeline/issues/199).

These residual items are open issues, not claims of support. No native runtime candidate was installed and no live Hermes history was changed by this reconciliation.
