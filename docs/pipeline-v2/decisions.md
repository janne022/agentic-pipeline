# Architecture decisions — Pipeline 2.0 candidate

Status: all 11 architecture decisions (`ADR-01` through `ADR-11`) are implemented and verified with reproduced candidate test evidence in the completion ledger. Live runtime cutover and merge-permission changes remain shadow/disabled pending explicit owner authorization.

## ADR-01 — One BDD runner

Choose Cucumber.js (`@cucumber/cucumber` 12.2.0) as the canonical Gherkin orchestrator, with Playwright (`playwright` 1.56.1) as browser driver only (not a second BDD runner). Preserve pytest and existing fast tests in this Python toolkit; preserve consuming repositories' Vitest/native-CDP suites. Exact package versions, installed/latest distinctions, lockfile footprint and `minimumReleaseAge: 4320` cooldown are recorded in `pnpm-workspace.yaml`, `pnpm-lock.yaml`, and `docs/pipeline-v2/p1-testing.md`.
- **Evidence**: `cucumber.mjs`, `package.json`, `pnpm-lock.yaml`, `scripts/verify-p1.py`, `scripts/verify-p6.py`.
- **Reversal**: change adapter in `src/agentic_pipeline/acceptance_executor.py` after replay parity, without altering scenario semantics.

## ADR-02 — Independent oracle boundary

Planner freezes feature contract (`features/pipeline-v2/delivery.feature`, SHA-256 `16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62`) and requirement ledger. Acceptance author establishes executable RED and negative controls. Scenario, step, hook, runner and fixture hashes are frozen via `freeze`/`verify_frozen` and require `rebaseline` with explicit approver and reason.
- **Evidence**: `src/agentic_pipeline/acceptance_executor.py`, `tests/v2/test_acceptance_executor.py`, `features/support/steps.ts`, `scripts/verify-p1.py`, `scripts/verify-p6.py`.
- **Reversal**: ownership can be tightened; no unreviewed weakening.

## ADR-03 — Dedicated transactional controller journal

Use Python stdlib SQLite (`src/agentic_pipeline/controller.py`) in WAL mode for the controller append-only `journal_events` and materialized state (`features`, `milestones`, `leases`, `owned_resources`, `evidence_records`, `outbox`, `model_selections`, `telemetry_events`), with optimistic `expected_revision` compare-and-swap, idempotency payload hash binding, and `verify_journal_replay`. Native Kanban remains the card/run store through `src/agentic_pipeline/native_adapter.py` without direct native SQL writes.
- **Evidence**: `src/agentic_pipeline/controller.py`, `src/agentic_pipeline/native_adapter.py`, `tests/v2/test_controller.py`, `tests/v2/test_p5_native_adapter.py`, `scripts/verify-p2.py`, `scripts/verify-p5.py`.
- **Reversal**: export `journal_events` and replay into another store after parity checks.

## ADR-04 — Sequential milestone writers

One feature card, one canonical worktree (`os.path.realpath`), one exclusive writer lease (`idx_active_worktree_lease`). Fresh bounded sessions (`build_session_package`) advance verified milestones and preserve committed and dirty checkpoints on interruption (`recover_interrupted_worker`).
- **Evidence**: `src/agentic_pipeline/controller.py`, `tests/v2/test_controller.py`, `features/support/steps.ts`, `scripts/verify-p2.py`, `scripts/verify-p6.py`.
- **Reversal**: separate worktrees and explicit integration ownership only with tested policy.

## ADR-05 — Reuse release/CI adapters; retain live authority

Reuse existing exact-head CI and merge modules (`ci_verdict.py`, `ci_wait.py`, `mergeauth.py`, `mergereview.py`, `mergeprovenance.py`, `mergedecide.py`) while adding controller pre-QA admission (`request_final_qa`), release evaluation (`evaluate_release`), provider merge submission (`submit_release`), and target content/deletion readback (`verify_landing`). Native planner-final-approval remains authoritative; controller merge defaults to `shadow_mode=True` until owner-authorized cutover.
- **Evidence**: `src/agentic_pipeline/controller.py`, `tests/v2/test_p3_controller.py`, `scripts/verify-p3.py`, `scripts/verify-p6.py`.
- **Reversal**: rollout switch restores legacy route with zero history rewriting.

## ADR-06 — No low-risk QA bypass

Independent QA is required and cannot be bypassed by local deterministic checks. Budget is strictly bounded to one comprehensive review (`substantive_qa_reviews <= 1`), one repair round (`source_repair_rounds <= 1`), and original-reviewer targeted verification (`targeted_qa_verifications`), with administrative holds and CI waits tracked separately.
- **Evidence**: `src/agentic_pipeline/controller.py`, `tests/v2/test_p3_controller.py`, `scripts/verify-p3.py`, `scripts/verify-p6.py`.
- **Reversal**: requires explicit owner-approved eligibility and measured escaped-defect history.
- **Amendment, 23 December 2026 (approved by the owner; #763)**: after a new commit replaced an approved head, up to two further full reviews can be recorded per feature and contract; moving back to an older head counts like a new commit. The repair budget is not reset. A signed verdict of APPROVE or REQUEST_CHANGES is not accepted a second time for the same head; an INCONCLUSIVE one can be recorded again and approves nothing. There is no measured escaped-defect history; the owner was told so when approving.
- **Amendment, 23 December 2026 (approved by the owner: option A in the comment on #823)**: the pipeline may make up to two repairs per contract of a feature (`MAX_REPAIRS`); the sentence above on one repair round, and the statement of the first amendment that the repair budget is not reset, are read with this bound. A second repair starts only on recorded defects of the current head, from a failed targeted verification or from a further full review, and goes through every step again: repair lease, pushed commit, `record_repair`, verification, CI, targeted review by the original reviewer on the exact head. A third is refused (`repair_budget_exhausted`). Where verdicts are signed, a failed targeted verification signs its findings, no second signed verdict is taken for a head, and `record_repair` refuses a new head that already has one. The numbers of full reviews, CI fixes and retries are unchanged. The evidence is one live feature (#651, run 4); there is no measured escaped-defect history, and the owner was told so when approving.

## ADR-07 — Codex-only authorized routing

Observed default planner model `gpt-6.1-sol` and worker/QA model `gpt-6-luna` through `openai-codex` are enforced via `DEFAULT_CODEX_ALLOWLIST` and `evaluate_risk_rubric`. Unauthorized provider fallbacks fail closed with `SECURITY_INCIDENT`. CI waits and quota timing never trigger model escalation (`evaluate_escalation`).
- **Evidence**: `src/agentic_pipeline/controller.py`, `tests/v2/test_p4_controller.py`, `tests/v2/test_p6_program_audit.py`, `scripts/verify-p4.py`, `scripts/verify-p6.py`.
- **Reversal**: owner adjusts explicit allowlist or passes `--override-json`.

## ADR-08 — Private content-addressed evidence

Artifacts (Cucumber JSON, Playwright traces, screenshots, AX snapshots, JUnit XML) are stored under untracked `.apipe/artifacts/pipeline-v2/` with mode `0700`, indexed by SHA-256 digest and verified via `verify_artifacts`. `redact_sensitive_payload` scrubs secrets/tokens/emails and `evaluate_retention_policy` garbage-collects transient heartbeats while preserving immutable audit history.
- **Evidence**: `src/agentic_pipeline/acceptance_executor.py`, `src/agentic_pipeline/native_adapter.py`, `tests/v2/test_p5_native_adapter.py`, `scripts/verify-p5.py`, `scripts/verify-p6.py`.
- **Reversal**: export manifests/artifacts to approved storage without changing digest identities.

## ADR-09 — Protected policy

Feature branches cannot approve their own policy or test-oracle edits. `verify_frozen` compares candidate harness files against the controller's stored baseline digest and refuses verification (`frozen_oracle_modified`) unless an authorized `rebaseline` change event is recorded and prior evidence is invalidated (`detect_source_or_contract_mutation`).
- **Evidence**: `src/agentic_pipeline/acceptance_executor.py`, `src/agentic_pipeline/controller.py`, `tests/v2/test_controller.py`, `scripts/verify-p2.py`, `scripts/verify-p6.py`.
- **Reversal**: restore prior trusted version through `rebaseline`.

## ADR-10 — Legacy history is immutable

Shadow comparison (`run_shadow_comparison`), SQLite online backup (`rehearse_rollout`), and tested rollback (`execute_rollback`) operate on isolated disposable native boards without mutating active legacy cards, counters, or sentinel locks.
- **Evidence**: `src/agentic_pipeline/native_adapter.py`, `tests/v2/test_p5_native_adapter.py`, `features/support/steps.ts`, `scripts/verify-p5.py`, `scripts/verify-p6.py`.
- **Reversal**: execute `execute_rollback(rollback_dir, board)` and resume legacy dispatch.

## ADR-11 — Testing layers are enforceable capabilities

Eight dedicated candidate skills (`testing-foundations` plus unit, integration, browser-e2e, bdd-acceptance, accessibility, visual-regression, security) are validated by `resolve_strategy` and `admit_check`. Weaker boundaries (`unit` for `integration`, `mock-db` for `postgresql-rls`, `frontend-preview` for `real-served-browser`, `synthetic-session` for `live-oauth`) are rejected by `require_boundary` and `run_independent_milestone_verification`.
- **Evidence**: `src/agentic_pipeline/testing_contracts.py`, `tests/v2/test_testing_contracts.py`, `skills/testing-*/SKILL.md`, `scripts/verify-p1.py`, `scripts/verify-p6.py`.
- **Reversal**: contract changes require owner approval and `rebaseline`, never weakening by report shape.
