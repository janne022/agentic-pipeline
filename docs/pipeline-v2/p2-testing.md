---
doc_id: pipeline-v2-p2-testing
kind: reference
title: "P2 candidate testing contract and reproduction — durable controller, leases, and milestone recovery"
status: current
covers:
  - tests/v2/test_controller.py
file_hashes:
  - 47cb80e77f0a tests/v2/test_controller.py
fingerprint: sha256:73186393cefd22a180624caaf3004b44ee847c9649bd41c5e774c4d0782a2488
---

# P2 candidate testing contract and reproduction — durable controller, leases, and milestone recovery

Status: P2 bootstrap milestone gate satisfied at candidate level; NOT whole-program delivery, PR publication, CI or independent QA. No live runtime or cross-profile installation was performed.

## Commands and scope

- `uv run pytest tests/v2 -q`: 55 passed (including 9 comprehensive P2 controller unit/integration/concurrency/crash/CLI tests in `tests/v2/test_controller.py`).
- `uv run python scripts/verify-p2.py`: executes the v2 pytest suite with JUnit XML normalization, executes the 12 P2 Cucumber scenarios (`@lifecycle`, `@recovery and not @release`, `@leases`, `@contract`, `@evidence`, `@fixtures`) against the real `apipe controller` CLI and disposable Git repositories/SQLite journals, exercises independent milestone verification and journal replay, and classifies remaining P3-P6 scenarios honestly.
- `uv run apipe controller <subcommand>`: usable CLI surface for feature creation, contract approval, DAG scheduling, exclusive canonical-worktree leases, pinned session package generation, independent milestone verification, worker interruption recovery, pre-QA admission, mutation invalidation, and owned resource registration.

## Evidence-to-skill table (P2)

| Skills | Executable evidence / actual refusal |
|---|---|
| foundations, unit | `tests/v2/test_controller.py`: state machine transition matrices across FEATURE, MILESTONE, QA, and CI; DAG cycle and unknown-dependency refusals; field-level `ControllerError` recovery contracts (`code`, `category`, `field_path`, `expected_schema`, `provided_type`, `retryable`, `required_action`); native `request_review` and `targeted_verification` metadata validation |
| integration | Real SQLite WAL append-only `journal_events` + materialized state persistence across controller restarts; `verify_journal_replay`; optimistic `expected_revision` compare-and-swap; idempotency payload hash binding and conflict rejection (`idempotency_payload_conflict`); durable `outbox` intent persistence and readback-before-execute crash reconciliation |
| integration, security | Exclusive writer leases keyed on `os.path.realpath` canonical worktree paths; `ProcessPoolExecutor` concurrent multi-process contention and symlink/relative path alias refusal (`worktree_lease_busy`); TTL lease expiration and stale-worker fencing (`stale_or_fenced_lease`); `validate_safe_db_target` refusal of production or shared `55432` DB targets (`unsafe_database_target`) |
| bdd-acceptance, integration | 12 real Cucumber scenarios in `features/pipeline-v2/delivery.feature` bound in `features/support/steps.ts` against `uv run apipe controller`: partial public-page milestone refuses final QA (`MILESTONES_INCOMPLETE`, `NO_PR`), schedules `M2`, and spends 0 QA budget; interrupted workers (`zero exit without protocol`, `crash after commit`, `runtime deadline`) fence lease, preserve committed + dirty candidate files, clean only owned child processes/DB namespaces, and resume `M1` without declaring completion; worker oracle tampering fails `frozen_oracle_modified` and invalidates prior evidence; weaker boundary substitutions (`unit`, `mock-db`, `frontend-preview`, `synthetic-session`) fail `BOUNDARY_MISMATCH`; corrupt screenshot artifact fails `ARTIFACT_MISMATCH` |

## Harness freeze and residual scope

- Frozen `features/pipeline-v2/delivery.feature` SHA-256 remains `16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62`.
- Full-suite dry-run discovery after P2 has 120 defined/skipped steps and 65 undefined steps belonging to P3-P6 scenarios (`@ci`, `@qa`, `@browser` preview vs served route, `@visual`, `@release`, `@models`, `@operations`).
