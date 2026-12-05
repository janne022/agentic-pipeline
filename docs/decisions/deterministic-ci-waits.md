---
key: deterministic-ci-waits
status: accepted
decided_by: janne
decided_at: 2026-10-10
scope: src/agentic_pipeline/**
supersedes: none
evidence:
  - "Janne-approved CI-reader and opt-in wake-up contract: kanban t_3b550e05"
  - "Native Hermes public begin_scheduled_wait/apply_scheduled_wait_result APIs are deployed separately and are consumed without raw task-status SQL"
  - "PR handoff prevention and local-only native integration: kanban t_1129ee15"
enforced_by:
  - test:tests/test_ci_wait.py::test_tick_keeps_changed_pr_head_pending
  - test:tests/test_ci_wait.py::test_legacy_scheduled_tasks_do_not_starve_due_waits
---

# Deterministic CI verdicts and native scheduled waits

## Decision

GitHub remains merge authority. CI waits are explicit per-task opt-ins; free-text reasons and legacy scheduled cards are never inferred as CI waits. Pipeline reads current PR head/base and existing branch-required checks, fail closed on incomplete evidence, and returns structured pending/failed/passed/auth/transient receipts. A changed head or base is pending and requires a fresh wait.

The waiter uses Hermes' public atomic scheduled-wait APIs. It does not write task status directly, complete or merge a task, clear human/dependency/quota blocks, or schedule a worker while checks are pending. Failed CI returns work to its implementer; passed CI requests the recorded independent reviewer.

## Operator setup

Preview only (no file or cron writes):

```sh
scripts/register-ci-wait-cron.sh
```

After planner approval and deployment of this reviewed change, register the bounded native no-agent tick:

```sh
scripts/register-ci-wait-cron.sh --apply
```

The job runs every five minutes, handles at most one due wait per tick, and uses no agent. Existing same-name jobs are left untouched. Remove the job ID shown by `hermes cron list --all`, then remove `ci-wait-tick.py` from the active profile's Hermes `scripts/` directory to roll back. No service or daemon is introduced.

Start an opt-in wait only from the task's active owned worker run, after publishing the PR:

```sh
uv run apipe ci-wait begin --task TASK_ID --pr-url https://github.com/OWNER/REPO/pull/NUMBER --reviewer qa-judge
```

Read-only verdict:

```sh
uv run apipe ci-verdict --repo OWNER/REPO --pr NUMBER
```

## Native review prerequisite protocol

`apipe ci-wait observe OWNER/REPO NUMBER` emits the same JSON verdict without
importing any native board writer. This is the supported read-only subprocess
boundary for the local native review-gate candidate. Required policy must be
nonempty and the PR must still be open; old-head or absent-policy green is not
authorization. The observer evaluates one captured required-check policy and
returns pending if a later read differs. This is point-in-time evidence, not an
atomic GitHub snapshot or an authenticated review handoff. The subprocess must
be bounded and run with the normal scrubbed
profile environment, never copied worker claim pins.

The separately delivered native patch parks PR-bearing request_review calls on
their existing card and processes due waits from dispatch_once, on its existing
board connection. It replaces manual opt-in for those handoffs only after an
operator installs the patch. Pending CI does not consume a semantic review or
repair allowance. Truly non-PR reviews retain their existing behavior. No extra
cron registration is required for this integration; do not register a parallel
monitor. Toolkit publication alone does not install or activate native prevention.
