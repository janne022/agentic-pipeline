---
doc_id: pipeline-v2-p5-testing
kind: reference
title: "P5 candidate testing contract and reproduction — native lifecycle, adversarial pilots and rehearsed rollback"
status: current
covers:
  - tests/v2/test_p5_native_adapter.py
file_hashes:
  - 3a8a834312a8 tests/v2/test_p5_native_adapter.py
fingerprint: sha256:89b31d9f457984ccc84c4b90017bb52f3a0ad9cd29677653ce17c56a948f41c0
---

# P5 candidate testing contract and reproduction — native lifecycle, adversarial pilots and rehearsed rollback

Status: P5 bootstrap milestone gate satisfied at candidate level; NOT whole-program delivery, PR publication, CI or independent QA. No live runtime or cross-profile installation was performed.

## Commands and scope

- `uv run pytest tests/v2 -q`: 77 passed (including 6 comprehensive P5 unit/integration tests in `tests/v2/test_p5_native_adapter.py` covering native environment probing, disposable board lifecycle, shadow mode comparison, rehearsed rollout and rollback, privacy/redaction/retention policies, and RFC 16.2 fault matrix simulation).
- `uv run python scripts/verify-p5.py`: executes the v2 pytest suite with JUnit XML normalization, executes the real Cucumber P5 scenario (`@operations`) against disposable native board and SQLite journal, exercises shadow comparison and disaster rollback, and verifies that the full Cucumber suite is completely defined (all 29 scenarios, zero undefined, zero pending).
- `contracts/pipeline-v2-p5.yaml`: enforceable testing contract for P5.
- `docs/pipeline-v2/operator-runbook.md`: runbook documenting native environment probing, shadow mode, rollout rehearsal, rollback, and privacy/retention policies.

## Evidence-to-skill table (P5)

| Skills | Executable evidence / actual refusal |
|---|---|
| foundations, unit | `tests/v2/test_p5_native_adapter.py`: probe native environment using `hermes --print-runtime-command`; privacy/redaction scrubbing tokens, keys, passwords, and PII; retention policy garbage collection of transient events; unmeasured metric recording with explicit `NOT_MEASURED` status (no fabricated dollars or passes) |
| integration, security | `src/agentic_pipeline/native_adapter.py`: disposable native Kanban board lifecycle (producer, scheduler, worker checkpoint, scheduled wait, review admission, and completion) using isolated native runtime interpreter without mixed site-packages or unauthorized SQL; shadow mode comparison verifying zero legacy mutations; durable backup snapshot and tested rollback restoring historical events, counters, and active-card sentinels |
| bdd-acceptance, integration | Real Cucumber scenario in `features/pipeline-v2/delivery.feature` bound in `features/support/steps.ts`: Shadow rollout and rollback preserve legacy work (`@operations`), proving historical counters, sentinels, and legacy dispatch paths survive rollback; full 29 scenarios and 127 steps fully defined with zero undefined/pending steps |

## Harness freeze and residual scope

- Frozen `features/pipeline-v2/delivery.feature` SHA-256 remains `16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62`. # g0:allow:secrets docs/pipeline-v2/execution-briefs.md public frozen feature digest
- Full-suite dry-run discovery after P5 has 185 defined steps and 0 undefined/pending steps across all 29 scenarios.
- Whole-program completion, single PR publication, exact-head CI and final independent QA review belong to P6 (`t_ff4c1144`).
