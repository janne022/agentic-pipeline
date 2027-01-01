---
doc_id: pipeline-v2-operator-runbook
kind: reference
title: "Pipeline 2.0 Operator Runbook — Native Adapter, Exception Recovery, Rollout & Rollback"
status: current
covers:
  - src/agentic_pipeline/_controller_ci.py
  - src/agentic_pipeline/ci_admission.py
  - src/agentic_pipeline/_controller_dispatch.py
  - src/agentic_pipeline/native_adapter.py
file_hashes:
  - 49c581d4641f src/agentic_pipeline/_controller_ci.py
  - 589a973e1555 src/agentic_pipeline/_controller_dispatch.py
  - 167bcaeb47cb src/agentic_pipeline/ci_admission.py
  - 156b3f6109ed src/agentic_pipeline/native_adapter.py
fingerprint: sha256:7f44ec23403bee5706666673b93b5fb4a30f6f92febd744f38621acaad1550ae
---

# Pipeline 2.0 Operator Runbook — Native Adapter, Exception Recovery, Rollout & Rollback

This runbook documents operational procedures for Pipeline 2.0 native adapter lifecycle, RFC Section 20 exception recovery, user overrides, requirement amendments (`rebaseline`), flake classification, escaped-defect tracking, privacy/retention policies, and rehearsed rollout/rollback.

## 1. Native Runtime & Environment Probing

- Probe public native launcher: `hermes --print-runtime-command` returns the isolated runtime command without mixing virtualenv site packages.
- Probe capabilities: `agentic_pipeline.native_adapter.probe_native_environment()` returns the `version` string, `capabilities` (`kanban_db`, `scheduled_wait`, `worktree_ops`) and `runtime_isolation` (`true` whenever the runtime command could be read; `false` with `ok: false` when it could not).
- Native isolation: All operations on disposable boards clear `HERMES_DELEGATED_CHILD_CONTEXT` and `HERMES_KANBAN_TASK` to avoid child-delegation fences.

## 2. Exception & Recovery Runbooks (RFC Section 20)

- **Worker declares completion early**: `apipe controller request-qa` compares verified milestones against the approved contract. Missing milestones return `admitted: false` with `missing_milestones` and `scheduled_milestone_id`, spending 0 substantive QA budget.
- **CI pending at exact head**: `apipe controller process-ci --ci-state PENDING` records nonconsuming wait in `CI_WAIT` state. No model worker is invoked to poll CI and 0 review/repair budget is spent. When `--ci-state SUCCESS` arrives on the exact head, `qa_state` transitions to `ELIGIBLE` (with a bound PR and every milestone verified on that head), but only with a `ci_verdict` receipt (state `passed`, same head) and a launcher-issued per-run credential (HMAC over run id, head and expiry; secret held by the launcher/controller process only). A bare SUCCESS is refused (`ci_receipt_required`, `ci_credential_invalid`, `ci_admission_not_configured`). On non-Linux hosts admission is refused with `ci_admission_unsupported_platform`; the CLI `process-ci` has no authority and so refuses SUCCESS. Use `apipe controller observe-ci --feature <id> --pr <n>` instead: it runs the `ci_verdict` observer against GitHub for the feature's exact head, mints a credential inside the controller process (never printed or stored) and records SUCCESS only for a `passed` receipt. Notifications for an old head are still recorded and ignored.
- **CI passed but PR HEAD moved**: `apipe controller evaluate-release --expected-head-sha <new_sha>` rejects stale evidence (`STALE_HEAD_EVIDENCE`). `apipe controller invalidate-mutation` invalidates affected milestone evidence and re-queues verification for the new head.
- **QA finds missing behaviors or weak tests**: `apipe controller record-review --verdict DEFECTS_FOUND` records substantive defects (`SOURCE_DEFECT` vs `TEST_DEFECT`), increments `substantive_qa_reviews` (one review, plus at most two after a new head replaced an approval: "Review after a new head" in `docs/portable-lifecycle-contract.md`) and `source_repair_rounds` (max 2 repairs per contract, "Two repairs per contract" there). Worker commits a bounded repair, then runs `record-repair` with the real old and new head SHAs (the controller reads the change in the feature worktree and refuses a missing commit, a new head that does not descend from the old one, an empty change, or `--affected-path` values that are not exactly the changed paths; `--repair-diff` is a free-text description and the controller records the sha256 of the real diff), and original reviewer performs targeted verification (`verify-targeted`; a failed one takes `--defects-json`, which a second repair answers).
- **Tool rejects a terminal/review call**: `validate_native_review_metadata` and `ControllerError` return field-level structured errors (`code`, `category`, `field_path`, `expected_schema`, `provided_type`, `retryable`, `required_action`) without debiting review or repair budgets.
- **Worker exits unexpectedly (`zero exit without protocol`, `crash after commit`, `runtime deadline`)**: `apipe controller recover-worker --outcome zero_exit_without_protocol|crash_after_commit|runtime_deadline|no_receipt` fences the expired or interrupted lease, leaves committed and dirty worktree files in place, and returns a fresh pinned session package (`resumed_session_package`) for the same milestone in `CHECKPOINTED` state. A lease that a newer one replaced is refused (`stale_or_fenced_lease`). It cleans only processes that the same controller process started with `spawn_supervised_process` and verified as ended. Identifiers registered with `register-resource` are never signalled or deleted; they are listed in `unresolved_resources`. A CLI call is a new process, so it cleans nothing that a belt or another controller started, and the worktree hold stays until `apipe run` can prove the recorded processes ended (see "Operating worktree holds" in `docs/portable-lifecycle-contract.md`).
- **Visual or accessibility quality rejected despite BDD green**: `apipe controller record-review --verdict REJECTED_VISUAL` (or `REJECTED_A11Y`) with concrete viewport/element/screenshot evidence transitions `qa_state` to `DEFECTS_FOUND` and blocks release (`QA_NOT_APPROVED`).
- **Repeated substantive source failures / quota ceilings**: `apipe controller evaluate-escalation` escalates tier only on repeated substantive source defects (never on `CI_WAIT` or `QUOTA_TIMING`). `apipe controller check-ceilings` reports an exceeded token, call or wall-time ceiling with `action: CHECKPOINT_DECISION` and `completion_allowed: false`; the caller has to act on it.

## 3. User Model Overrides & Requirement Amendments

- **User model overrides**: Pass `--override-json '{"tier":"strong","model":"gpt-6.1-sol","provider":"openai-codex","reason":"operator pin"}'` to `apipe controller route-milestone`. Overrides are validated against the trusted allowlist (the repository's model policy, or `DEFAULT_CODEX_ALLOWLIST` when that is missing, invalid or read from a linked worktree; unauthorized providers and models fail with `SECURITY_INCIDENT`) and recorded in `model_selections` with `user_override=1`.
- **Spec verification (#148)**: `acquire_lease` on a `schema_version: 2` contract is refused with `spec_verification_required` until an independent verifier records an `ACCEPTED` verdict for the CURRENT contract hash (`apipe`-style CLI: `record-spec-verification --feature F --verifier V --planner P --contract-hash H --verdict ACCEPTED|REJECTED|INCONCLUSIVE --finding ...`). The verifier must differ from the planner, the session that approved the contract and every worker that leased the feature (`spec_verifier_not_independent`). Re-approving a changed contract makes the verdict stale. Names are plain strings and are NOT authenticated; the checks catch self-review, not a caller who lies. Contracts without `schema_version: 2` (only possible for rows approved before #147) are not gated.
- **Requirement & oracle amendments (`rebaseline`)**: Implementation workers cannot edit frozen feature/step/harness files (`frozen_oracle_modified`). When an authorized contract change occurs, planner runs `agentic_pipeline.acceptance_executor.rebaseline(root, baseline, trusted_digest, approver="planner", reason="...")` and re-approves the contract (`approve-contract`), which increments `contract_version`, records the new harness digest, and invalidates stale evidence.

## 4. Shadow Mode, Rehearsed Rollout & Disaster Recovery / Rollback

- **Shadow mode comparison**: `agentic_pipeline.native_adapter.run_shadow_comparison(board, controller)` replays native board tasks into the controller journal (`shadow-<task_id>`) while verifying `legacy_mutations == 0` on the native board.
- **Rollout rehearsal & atomic backup**: `rehearse_rollout(board, rollback_dir)` checkpoints WAL and uses SQLite online backup (`src_conn.backup(dst_conn)`) to write a self-contained snapshot (`board_backup.db`) and return its sha256.
- **Tested rollback**: `execute_rollback(rollback_dir, board)` removes stale `-wal`/`-shm` files, restores `board_backup.db`, and runs `PRAGMA integrity_check`. It does not compare the snapshot with the returned sha256; do that before you restore. Historical events, counters, and active-card sentinels (`claim_lock`) are preserved, and legacy dispatch (`claim_task(..., force=True)`) resumes without invented approvals.
- **Controlled cutover switch**: The controller merges only when the manifest has `release: {enabled: true}` (off by default; `submit-release` then merges through `merge-exec`, and `apipe run` calls it only with `release.auto_merge` as well, #829; with `release.full_suite` it merges only after that workflow succeeded on the exact head: it starts the workflow and has to be run again. The suite runs on the head, not on the merge result with a newer base, and can be dispatched only once its file is on the default branch). `evaluate_release` is shadow-only and native `planner_final_approval` remains authoritative. Enabling live controller merge or cross-profile skill installation requires explicit owner approval after independent QA and landing. A feature left in `MERGING` whose merge did not happen is returned with `apipe controller resolve-unmerged`.

## 5. Privacy, Redaction, Retention, Flake & Escaped-Defect Policies

- **Privacy & redaction**: `redact_sensitive_payload(payload)` returns a copy with these redacted: every value under a key that contains `token`, `secret`, `api_key`, `password` or `authorization`, strings that start with `sk-`, `ghp_` or `Bearer `, and strings that are one email address. A secret inside a longer string is not found.
- **Retention**: `evaluate_retention_policy(events, current_time, retention_seconds)` identifies transient events (`heartbeat`, `ping`) older than the retention window (default 30 days) for garbage collection while preserving immutable audit events (` immutable_audit_preserved: true`).
- **Flake management & `NOT_MEASURED`**: `classify_flake_outcomes(...)` distinguishes `INFRASTRUCTURE_FLAKE` (no source change, infra/CI wait error) from `DETERMINISTIC_REGRESSION` and `UNSTABLE_TEST_OR_PRODUCT_DEFECT`, requiring a clean rerun and never waiving a failure (`waived: false`). `record_unmeasured_metric(metric, reason)` records `NOT_MEASURED` rather than fabricating passes or dollar costs.
- **Post-merge escaped defects**: `record_escaped_defect(controller, ...)` logs escaped defects by severity, requirement ID, and model into `telemetry_events` for reliability-adjusted model evaluation (`evaluate_demotion`).

## ASVS scope mapping (#148)

A `schema_version: 2` contract may declare an OWASP ASVS scope. This is **coverage intent, not certification**: it says which ASVS categories the plan intends to cover, never that the product conforms to ASVS.

```json
"asvs": {"version": "5.0.0", "in_scope": ["V8.2"],
         "mappings": [{"category": "V8.2", "requirement_ids": ["REQ-1"], "invariant_ids": [], "asvs_ids": ["V8.2.1"]}]}
```

- **Pinned standard.** The list is OWASP ASVS 5.0.0, vendored byte for byte in `third_party/owasp-asvs-5.0/` and pinned by commit and sha256 in its `VENDORED.md`. `agentic_pipeline.asvs` refuses to load it if the sha256 differs (`ASVS_DATA_UNVERIFIED`). Licence: CC BY-SA 4.0, attribution in `VENDORED.md`.
- **Scope.** `in_scope` lists chapters (`V8`) or sections (`V8.2`). Contract approval refuses a version other than `5.0.0` (`ASVS_VERSION_MISMATCH`), an unknown category (`ASVS_UNKNOWN_CATEGORY`) or ASVS id (`ASVS_UNKNOWN_ID`), a mapping outside the scope, and an in-scope category that no contract requirement or invariant maps to (`ASVS_UNMAPPED_CATEGORY`, "unmapped in-scope ASVS category"). A security-relevant contract (a milestone with surface `auth`, or an invariant verified by `security`; `api`, `db` and `controller` alone do not count) must carry `asvs` at approval (`ASVS_MAPPING_REQUIRED`, `$.asvs`), and every mapped requirement or invariant needs an acceptance case (`ASVS_MAPPING_NO_CASE`). Contracts approved earlier are not re-checked. Spec verification lists the mapped case ids; no evidence exists yet at that point, so none is checked there. Final QA needs current-head passing evidence for every mapped case through the existing traceability check (`TRACEABILITY_INCOMPLETE`), because each mapped case is a coverage case; there is no separate ASVS evidence refusal.
- **Evidence.** `record_spec_verification` appends the in-scope categories to the verdict's findings and returns them under `asvs`.
- **Bumping the pin.** Download the new official file at a new OWASP/ASVS commit into `third_party/owasp-asvs-5.0/` (new directory name for a new major version), update `commit`, `tag`, `path`, `raw`, `sha256` and `size` in `VENDORED.md`, update `PINNED_VERSION`/`DATA_NAME` in `src/agentic_pipeline/asvs.py`, and list any new directory under `vendored:` in `.apipe/pipeline.yaml`. Contracts naming the old version are then refused until re-planned.
