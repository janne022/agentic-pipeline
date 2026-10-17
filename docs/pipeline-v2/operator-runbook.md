# Pipeline 2.0 Operator Runbook — Native Adapter, Rehearsed Rollout & Rollback

This runbook documents operational procedures for Pipeline 2.0 native adapter lifecycle, shadow mode comparison, rollout rehearsal, disaster recovery / rollback, and privacy/retention policies.

## 1. Native Runtime & Environment Probing

- Probe public native launcher: `hermes --print-runtime-command` returns the isolated runtime command without mixing virtualenv site packages.
- Probe capabilities: `hermes_pipeline.native_adapter.probe_native_environment()` checks version string, `kanban_db`, `kanban_db_scheduled_wait`, and `runtime_isolation`.
- Native isolation: All operations on disposable boards must clear `HERMES_DELEGATED_CHILD_CONTEXT` and `HERMES_KANBAN_TASK` to avoid child-delegation fences.

## 2. Shadow Mode Replay & Parity Verification

- Before enabling any live controller cutover, shadow mode replays legacy Kanban board events against the new controller journal.
- Execution: `hermes_pipeline.native_adapter.run_shadow_comparison(board, controller)`
- Verification: confirms zero mutations on the legacy board (`legacy_mutations == 0`) while replaying task transitions.

## 3. Rehearsed Rollout and Disaster Recovery / Rollback

- Rehearsal procedure:
  1. Take a durable snapshot of the SQLite database and its WAL file using `rehearse_rollout(board, rollback_dir)`.
  2. Plant sentinels: active-card sentinels (in running or claimed status) and listener sentinels.
  3. Rehearse controller cutover and migration in isolated state.
- Rollback procedure:
  1. If anomaly or rejection occurs, invoke `execute_rollback(rollback_dir, board)`.
  2. The snapshot replaces the board file and resets WAL.
  3. Verify that historical events, counters, and active-card sentinels remain identical to baseline.
  4. Verify that legacy dispatch path (`claim_task(..., force=True)`) resumes immediately without invented approvals.

## 4. Privacy, Redaction, and Retention Policies

- Redaction: `redact_sensitive_payload(payload)` scrubs API keys (`sk-*`), GitHub tokens (`ghp_*`), Bearer tokens, passwords, and email addresses from recorded artifacts and journals.
- Retention: `evaluate_retention_policy(events, current_time, retention_seconds)` evaluates transient events (e.g. heartbeat) older than the retention window (default 30 days) for garbage collection while preserving immutable task audit trails.
- Telemetry & Flake Policy: `record_unmeasured_metric(metric, reason)` explicitly marks incomplete or unavailable metrics as `NOT_MEASURED` rather than inventing dollar costs or fabricating passes.
