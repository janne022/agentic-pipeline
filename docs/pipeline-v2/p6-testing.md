---
doc_id: pipeline-v2-p6-testing
kind: reference
title: "P6 program contract audit, chaos hardening and full-suite reproduction"
status: current
covers:
  - tests/v2/test_p6_program_audit.py
file_hashes:
  - acc72b6f44d6 tests/v2/test_p6_program_audit.py
fingerprint: sha256:f8cdf44e26eb902f7c8726238e0c3a66187af9ba22563efceedb7e07a5e620c9
---

# P6 program contract audit, chaos hardening and full-suite reproduction

Status: P1–P6 candidate implementation and full-program verification gates SATISFIED at candidate level (`scripts/verify-p1.py` through `scripts/verify-p6.py` all exit 0). Single program PR published to `janne022/agentic-pipeline` for exact-head CI and independent `qa-judge` review. Live runtime cutover and merge permissions remain untouched.

## Commands and reproduced results

- `uv run pytest tests/v2 -q`: 81 passed, exit 0 (including P1 schema/report/executor tests, P2 SQLite controller/lease/DAG/recovery tests, P3 CI-wait/QA-accounting/release-governor tests, P4 risk-rubric/Codex-allowlist/telemetry tests, P5 native-adapter/shadow/rollback/fault-matrix tests, and P6 chaos-recovery/flake/escaped-defect/routing-benchmark/contract-audit tests).
- `uv run pytest tests/skills/test_skill_sync.py tests/skills/test_sync_skills_ref.py tests/skills/test_skill_shadow_prune.py -q`: 36 passed, 2 skipped, exit 0.
- `uv run python scripts/verify-p1.py`: exit 0 (14 independent Cucumber subprocess executions, real served Playwright + network-none PostgreSQL RLS two-tenant fixture, negative controls, boundary substitutions, staged skill install/drift/repair).
- `uv run python scripts/verify-p2.py`: exit 0 (12 P2 Cucumber scenarios passed against real `apipe controller` CLI and disposable Git/SQLite fixtures).
- `uv run python scripts/verify-p3.py`: exit 0 (5 P3 Cucumber scenarios passed against real `apipe controller` CLI and disposable Git/SQLite fixtures).
- `uv run python scripts/verify-p4.py`: exit 0 (P4 `@models` Cucumber scenario passed against real `apipe controller` CLI and disposable Git/SQLite fixtures).
- `uv run python scripts/verify-p5.py`: exit 0 (all 9 P5 Cucumber scenarios `@bdd or (@browser and @e2e) or @operations` executed and passed against real controller, browser/PostgreSQL fixture, and disposable native board; shadow comparison and SQLite backup/rollback verified).
- `uv run python scripts/verify-p6.py`: exit 0 (81 v2 pytest cases verified via JUnit XML; all 29 frozen Cucumber scenarios and 127 steps across `delivery.feature` and `harness.feature` executed and passed in a single canonical run with 0 failed, 0 skipped, 0 pending, 0 undefined; 3-iteration chaos/recovery suite passed with 0 false QA charges, 0 CI-wait model invocations, 0 duplicate side effects, 0 orphan processes; 12/12 RFC 16.2/16.3 fault matrix simulations executed and passed; 4/4 routing benchmark cases passed; staged skill sync/drift/repair passed).
- `uv run apipe check --diff-source origin/main g0-laziness secrets db-guard pr-checklist supply-chain decision-citation`: exit 0.

## P6 inspection & hardening repairs applied to predecessor work

During P6 source audit (per rule: "Inspect actual candidate rather than mark entries verified from summaries"), four predecessor weaknesses in P5 were identified and repaired test-first:

1. **SQLite WAL backup/restore in `rehearse_rollout` / `execute_rollback` (`src/agentic_pipeline/native_adapter.py`)**: P5 used raw `shutil.copy2` without SQLite's online backup API or clearing `-wal`/`-shm` on restore, which caused `sqlite3.OperationalError: disk I/O error` when the board was mutated between snapshot and rollback. Repaired using `src_conn.backup(dst_conn)`, `-wal`/`-shm` cleanup on restore, and `PRAGMA integrity_check`, with a mutation test in `test_p5_native_adapter.py`.
2. **Real controller replay in `run_shadow_comparison` and `run_fault_matrix_simulation` (`src/agentic_pipeline/native_adapter.py`)**: Replaced P5's no-op loop and static fault-matrix dictionary with genuine controller journal replay (`shadow-<task_id>`) and real execution of all 12 RFC 16.2/16.3 fault scenarios against `Controller`, `require_negative_control`, `validate_safe_db_target`, and `require_boundary`.
3. **Real step bindings for `@bdd`, `@browser`, and `@operations` (`features/support/steps.ts`)**: Replaced P5's placeholder flags with real invocations of `acceptance_reports.cucumber_results`, `acceptance_executor.require_negative_control`, and `python -m agentic_pipeline.native_adapter --shadow-rollback-dir`, and enabled Playwright tracing on the negative-control and preview browser contexts so `After` hook trace archiving succeeds across all 29 scenarios.
4. **Preview/mock environment refusal in `run_independent_milestone_verification` (`src/agentic_pipeline/controller.py`)**: Enforced `environment_mismatch` refusal when `verify-milestone` is called with `frontend-preview` or `mock-db`.

## Delivery state and explicit owner activation recommendation

- **Current state**: Candidate verified locally; single program PR published to `janne022/agentic-pipeline` on branch `feat/pipeline-v2-evidence-contracts`.
- **Remaining external/authority transitions**:
  1. Exact-head required GitHub Actions CI green on the published PR head.
  2. One comprehensive independent QA review by `qa-judge` on the exact PR head (plus at most one bounded repair and targeted verification if defects are cited).
  3. Native planner final approval and merge/landing verification (`merge-on-done.py` / planner delivery gate).
  4. **Explicit owner cutover decision**: Live `/home/<user>/agentic-pipeline-runtime` and `~/.hermes/profiles` were intentionally not mutated. After PR merge and landing verification, the operator may activate the new testing skills across profiles by running `bash scripts/sync-skills.sh` and opt into controller-governed dispatch/release by switching `shadow_mode=False` after reviewing the pilot/rollback receipts in `.apipe/artifacts/pipeline-v2/`.
