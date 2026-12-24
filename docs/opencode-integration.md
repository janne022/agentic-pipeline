---
doc_id: opencode-integration
kind: feature
title: "OpenCode integration"
status: current
covers:
  - src/agentic_pipeline/agent_render.py
  - src/agentic_pipeline/opencode_adapter.py
file_hashes:
  - 5d7874a1346b src/agentic_pipeline/agent_render.py
  - 4a465c1f97f4 src/agentic_pipeline/opencode_adapter.py
fingerprint: sha256:ba04ec681fe12ae231fffd15a103713b577faf67cdd5a8704e353940cb99ff7a
---

# OpenCode integration

**Status:** experimental. Earlier disposable probes exercised the tested
version; the hardened adapter still needs a complete new live lifecycle run.
It does not authorize
production dispatch, independent review, CI admission, or a live board
migration.

- Tested harness: OpenCode `1.18.10`.
- Adapter: `src/agentic_pipeline/opencode_adapter.py`.
- Deterministic tests: `tests/test_opencode_adapter.py`.
- Live probe: `scripts/probe_opencode_integration.py`.

Any other OpenCode version is refused by `start` and by the live probe until it
is tested and added to `SUPPORTED_VERSIONS`.

## Setup

Use an existing authenticated OpenCode account. Do not copy credentials into a
disposable tree.

```powershell
apipe opencode version
apipe opencode capabilities
apipe opencode config --project . --model opencode/big-pickle --write
```

`apipe opencode config --write` refuses to replace an existing `opencode.json`
unless `--overwrite` is passed. The generated file contains only two agents:

| Agent | Read/glob/grep/list | Edit/bash | Task delegation | External/web |
| --- | --- | --- | --- | --- |
| `apipe-implementer` | allow | allow | deny | deny |
| `apipe-reviewer` | allow | deny | deny | deny |

Role permissions are tool exposure, not an OS sandbox and not an authenticated
identity. A reviewer run with no observed write does not prove that an attempted
write would be denied or establish independent ownership. Before starting a
reviewer session, the adapter reads the server's effective rules and requires
blanket denials for edit, bash, task, webfetch and websearch, with no later
possibly matching allow or ask rule. Missing or malformed rules cause refusal.
Before starting an implementer session, the adapter applies the same rule to
`external_directory`, `task`, `webfetch` and `websearch` (edit and bash stay
allowed). A missing, malformed or overridden rule refuses the run before a
session is created. These checks read configured rules; they do not prove an
attempted external write is denied at runtime, and they do not protect against
another process under the same OS user.

`OpenCodeServer` starts its own server on `127.0.0.1` with native port `0`
and a freshly generated password. It reads the selected port from that
process's startup output and disables proxy and redirect handling for its
client. The password does not protect against a process running as the same OS
user, and this transport is not reviewer identity proof.

The adapter uses these native endpoints:

| Operation | Native surface |
| --- | --- |
| start | `GET /global/health`, `GET /agent`, `POST /session`, `POST /session/:id/prompt_async` |
| observe | `GET /session/status`, `GET /session/:id/message?limit=N` |
| cancel | `POST /session/:id/abort`, then observe |
| recover | observe a persisted session; no automatic replay |
| events | `opencode run --pure --format json` |

## Lifecycle mapping

```python
from agentic_pipeline.opencode_adapter import OpenCodeAdapter, OpenCodeServer

server = OpenCodeServer(project_dir).start()
adapter = OpenCodeAdapter(project_dir=project_dir, version="1.18.10", server=server)
run = adapter.start(task, "apipe-implementer", prompt, {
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
verified, never records a review verdict, and never marks CI green. Its return
value records `worker_claim_trusted: False`.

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
| Reviewer write denial | **unverified** | no write was observed, but no denied attempt was established |
| Native subagent delegation | **unverified** | current role configuration denies task delegation |
| Independent reviewer provenance | **refused** | a local role and session do not authenticate a distinct owner |
| Exact-head CI | **unsupported in the adapter** | use `portable_ci.observe_ci`; the adapter never accepts a worker-asserted CI state |
| Automatic crash recovery | **unsupported** | a new run or manual resume is required; work preservation is not inferred |
| Live board mutation | **not performed** | the probe writes only a disposable controller database |

`capabilities()` reports no verified operations. Caller-supplied operation
names are rejected; a name alone is not evidence of a live probe.

`submit_review_receipt` always raises
`unsupported_reviewer_provenance`. `submit_result` also refuses reviewer
receipts. `assert_distinct_reviewer` rejects the implementer as reviewer and
rejects sharing the implementer's native session.

## Negative controls

The deterministic suite covers:

- unsupported version before session creation;
- duplicate run start and unconfigured role;
- malformed event lines, foreign session identity, and missing terminal state;
- failed or malformed status and message reads during observe/cancel/recover;
- receipt binding mismatch, forged authentication claim, observation mismatch;
- completed claim from an interrupted run;
- reviewer receipt refusal and self-review/same-session refusal;
- controller stale revision and worker-claim trust;
- malformed tool and child-session evidence.

The live probe additionally attempts concurrent claims, lease recovery,
duplicate CI events, stale-head CI, reviewer no-write observation, self-review, and
release admission without an authenticated review. It prints only structural
evidence, not prompts or model text.

## Live probe

```powershell
python scripts/probe_opencode_integration.py --live --scratch "$env:TEMP\ocprobe"
```

The scratch directory must exist and be outside any repository or agent
configuration tree (otherwise the probe exits 2). The probe uses the invoking account's existing OpenCode authentication,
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
  "not_verified": ["authenticated_reviewer_provenance", "authenticated_worker_ownership", "authenticated_exact_head_ci", "native_subagent_delegation", "reviewer_write_denial", "automatic_crash_replay", "live_board_mutation"]
}
```

## Recorded live evidence

On 2026-11-03, before the subsequent transport and completion hardening, the
live probe ran against OpenCode `1.18.10` with the existing authenticated account
and a disposable git project:

```powershell
python scripts/probe_opencode_integration.py --live --scratch "$env:TEMP\ocprobe"
```

That earlier probe returned `result: passed`; it does not verify the current
adapter revision. Observed structural checks:

| Check | Observation |
| --- | --- |
| Implementer completion | native state `completed`; `write` tool call; marker file matched |
| Controller verification | independent command verified `M1` on the committed head |
| Board visibility | board projection showed `feature_state: QA_READY`, `qa_state: ELIGIBLE` |
| Reviewer no-write observation | reviewer session used only `glob`/`read`; `reviewed.txt` absent; an attempted denial was not established |
| Reviewer provenance | receipt refused with `unsupported_reviewer_provenance` |
| Self-review | adapter and controller both returned `self_review_rejected` |
| Release admission | not eligible; reason `QA_NOT_APPROVED` without an authenticated review |
| Concurrent claim | second lease refused with `worktree_lease_busy` |
| Lease recovery | interrupted lease recovered to `CHECKPOINTED`, then reacquired |
| Duplicate CI event | repeated idempotency key changed no budget or attempt counters |
| Stale CI head | stale `SUCCESS` did not become `QA_READY` |
| Failed CI | failed state did not admit QA and spent no review budget |
| Cancellation | running session aborted; native state `aborted`; no replay claimed |

After transport and completion hardening, the same disposable probe was run
again on Windows with OpenCode `1.18.10` and returned `result: passed` for its
partial lifecycle checks. The reviewer used `read` and created no file; this
still does not establish a denied write attempt or native subagent delegation.
Separate transport controls observed HTTP 401 without or with the wrong password
and successful access with the generated per-launch password. These observations
do not authenticate a worker or protect against another process under the same
OS user.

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
- A native HTTP 404 on the status or message read maps to state `missing` (terminal, never a
  completion); recovery reports `native_session_missing` and holds. Other read
  failures raise.
- A session with no assistant message yet and no status entry is `running` for
  5 seconds after `start()` (measured on a monotonic clock, injectable as
  `clock=` for tests), then `interrupted`.
- `cancel()` reports `cancelled` only for a native abort. An `interrupted` run
  is returned as `interrupted` with `cancelled: false`.
- `submit_result` compares the receipt's `observed_state`, `tool_calls` and
  `child_sessions` to the last launcher observation; the receipt `summary` and
  `evidence` stay caller-supplied claims: the observation has no summary to compare,
  so the summary is bound only by the receipt digest (a changed summary with a
  stale digest is refused) and reaches the controller as an untrusted claim.

## Agent role config (`apipe agent`)

`apipe agent init --harness {claude,opencode,codex} [--repo .] [--force]`
renders the six canonical roles from `src/agentic_pipeline/agent_roles_data/`
into the harness config: `.claude/agents/<role>.md`, the `agent` section of
`opencode.json` (merged; unrelated keys and agents are kept), or a marked
block of `[profiles.<role>]` tables in `.codex/config.toml` (read-only roles
get `sandbox_mode = "read-only"`). A differing existing file or entry is a
conflict: the command lists it and exits 1 unless `--force` is given. No model
names are rendered; the routing policy picks the model by tier.

`apipe agent doctor --harness ... [--repo .] [--allow-agent NAME ...]` prints
`missing:`, `misconfigured:` and `unknown:` roles and exits 1 unless the config
matches the manifest (0 when clean, 2 for an unreadable config). `--allow-agent`
(repeatable) stops NAME being reported as `unknown`; a built-in role name is
still checked for `missing` and `misconfigured`.

A read-only `opencode.json` is renewed and stays read-only, also on Windows. A
read-only Claude role file that would change is refused with its path (exit 2)
before anything is written.

For opencode, `init` keeps the key order of your `opencode.json` (new keys are
appended; an up-to-date file stays byte-identical) and writes it atomically
(temp file, then replace; a symlinked file stays a symlink). Read-only roles
with Bash get a pattern table instead of `"allow"`: `"*": "deny"` first, then
allowed read commands (git read commands, `gh pr view/diff/checks`, pytest, the
gate runner), because OpenCode applies the last matching pattern. These
patterns are a guard rail, not a sandbox. A read-only role that still has
`bash: allow` is reported as `misconfigured`; re-run `init --force`. Neither command starts a
harness. Whether the harness enforces the rendered permissions is unverified
until the owner runs `scripts/probe_agent_permissions_live.py`. The adapters'
run start does not call the doctor yet.

### How OpenCode matches bash permission patterns

Read from the source at OpenCode `1.18.10`, tag `v1.18.10`, commit
`7902e04c3a67f7c69726bc955efb46e29214c797` (repository `anomalyco/opencode`).
Do not rely on this for another version without reading it again.

- The bash tool parses the command line with tree-sitter-bash and takes every
  `command` node in the tree, nested ones included
  ([`shell.ts` L123-125, L392-411](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L392-L411)).
  Each node's source text is one pattern. If the node is the direct child of a
  `redirected_statement`, the pattern is the text of that statement, redirection
  included ([`shell.ts` L119-121](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L119-L121)).
- All patterns go to one permission request; one `deny` rejects the whole call
  ([`permission/index.ts` L72-81](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/permission/index.ts#L72-L81)).
  A pattern is matched against the rules with `findLast`, so the last matching
  rule wins ([L28-36](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/permission/index.ts#L28-L36)).
  The config object's keys become rules in insertion order ([L186-199](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/permission/index.ts#L186-L199)).
- `*` matches any text including newlines, and a trailing ` *` is optional
  ([`wildcard.ts`](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/core/src/util/wildcard.ts#L3-L14)).

| Form | Matched | Result for the read-only table |
| --- | --- | --- |
| `a ; b`, `a && b`, `a \|\| b`, `a \| b`, newline | per command | each command is checked; `git status; rm x` is denied by `*` |
| `$(...)`, backticks, `<(...)` | the inner command is a nested `command` node and is matched too | `git log $(rm x)` is denied |
| `a > f` | not split: the pattern is `a > f` | `git status *` would allow it; the last table entry `*>*` denies it |

The `*>*` entry also denies a `>` inside a quoted argument and `2>&1`; that is
accepted. Not covered: a redirection on a compound, such as `(git status) > f`
or `{ git status; } > f`. The pattern is the inner command without the
redirection, so no pattern can see it. This is a guard rail, not a sandbox.

### Skipped nodes, runtime approvals, heredocs and `&`

This section comes from reading the source files at the pinned commit
(fetched with `gh api`, read as text, never run). It is not from a live run of
OpenCode. The tree-sitter-bash grammar is not part of those files, so where a
claim below depends on the shape of the parse tree (marked "grammar"), it is an
inference from how `shell.ts` reads the tree, not something the files state.

Base: `https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/`

- **Skipped nodes.** `CWD` is the set `cd`, `chdir`, `popd`, `pushd`,
  `push-location`, `set-location`
  ([`shell.ts` L28](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L28)).
  A command node is added to the patterns only when its first token is not in
  `CWD`
  ([L407-410](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L407-L410)).
  A skipped node contributes no pattern, so the permission table never sees it.
  The same words are in `FILES`, so their path arguments are checked for
  `external_directory` instead
  ([L397-405](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L397-L405)).
- **No pattern at all.** If no pattern was collected, `ask` returns before it
  calls `ctx.ask` for the shell permission
  ([L282](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L282)).
  Nothing is evaluated, not even `"*": "deny"`, and the command runs.
- **Runtime approvals.** The permission state holds an `approved` list
  ([`permission/index.ts` L23-26](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/permission/index.ts#L23-L26)).
  Each pattern is evaluated against `ruleset, approved`, so approved rules come
  after the config and, with `findLast`, win over it, including over a `deny`
  ([L72-74](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/permission/index.ts#L72-L74)).
  A reply other than `once` pushes an `allow` rule for each `always` pattern
  ([L143-151](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/permission/index.ts#L143-L151)).
  The `always` pattern for a bash call is the command's arity prefix plus ` *`
  ([`shell.ts` L409](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L409)).
  The list lives in per-instance state, and `ask` receives only the calling
  call's `ruleset`; nothing in this file keys `approved` by agent. A deny stops
  the call before any approval is requested (L75-79), so a read-only role under
  this table is not itself asked; but an approval given to another agent in the
  same instance is not scoped away from it, as far as these files show.
- **Heredocs.** The pattern is the text of the whole `redirected_statement`
  ([`shell.ts` L119-121](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L119-L121)).
  Grammar: a heredoc is a redirection of its command, so the pattern is the
  command, `<<EOF`, the body and the terminator as one string with newlines.
  `*` matches newlines (regex flag `s`,
  [`wildcard.ts` L13](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/core/src/util/wildcard.ts#L13)).
  Under the table, `git status <<EOF ...` matches `git status *`, and a `>`
  anywhere in the body matches `*>*` and denies the call.
- **`&`.** `shell.ts` takes `command` nodes only and uses their own text
  ([L123-125](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L123-L125)),
  so a command before or after `&` is matched on its own like one before `;`.
  Grammar: the `&` token is not part of the command node's text. Nothing in
  the fetched files confirms this; it is unverified.

### Redirection on a skipped or missing command

`parts` drops `redirection` items from a command's arguments
([`shell.ts` L99](https://github.com/anomalyco/opencode/blob/7902e04c3a67f7c69726bc955efb46e29214c797/packages/opencode/src/tool/shell.ts#L99)),
so a redirect target is not a path argument and is never checked for
`external_directory`. The only path check is on the arguments of the
`FILES` commands (L397-405) and on the working directory (L626). Under
`READ_ONLY_BASH` (`*` deny, allowed commands, then `*>*` deny), by reading the
source:

| Command | Strings matched | Result |
| --- | --- | --- |
| `cd . > file` | none: the `cd` node is skipped (L407); its argument `.` is inside the project, so no `external_directory` either | allowed, no check; writes `file` (grammar: `cd .` is a `command` under a `redirected_statement`) |
| `> file` | none (grammar: a `redirected_statement` with no command node) | allowed, no check; creates or empties `file` |
| `cd . && > file` | none: `cd` skipped, the other side has no command node | allowed, no check; writes `file` |
| `: > file` | `: > file` (the `:` command is not in `CWD`; the pattern includes the redirection) | denied: `*` then `*>*` |
| `x=1 > file` | none (grammar: a lone assignment is not a `command` node) | allowed, no check; writes `file` |

For the four allowed rows the permission is never asked, so no table entry can
change them. The reason is in the `ask` early return (L282), not in a missing
rule.

**Accepted gap.** A redirection on a skipped (`cd`, `pushd`, ...) or missing
command can create or overwrite a file inside the project under the read-only
role, and this cannot be closed by the rendered permission config. The config
is only consulted for patterns that were collected, and none is. The
`edit` permission is not consulted by the bash tool, and `external_directory`
is asked only for `FILES` arguments and a working directory outside the
project. Removing the gap would mean removing `bash` from the role, which
removes allowed commands. What remains is the role text (the manifest describes these roles as
read-only, and the body text is what tells the role what it may run) and the
review of the diff. The table is a guard
rail, not a sandbox.
