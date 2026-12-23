---
doc_id: pipeline-v2-p4-testing
kind: reference
title: "P4 candidate testing contract and reproduction — risk-aware Codex routing and verified-outcome telemetry"
status: current
covers:
  - tests/v2/test_p4_controller.py
file_hashes:
  - 9ded8e3c5adf tests/v2/test_p4_controller.py
fingerprint: sha256:294c1408920ca36d09ec60295efe3a272e3da241e390bd73371b477b1d65d245
---

# P4 candidate testing contract and reproduction — risk-aware Codex routing and verified-outcome telemetry

Status: P4 bootstrap milestone gate satisfied at candidate level; NOT whole-program delivery, PR publication, CI or independent QA. No live runtime or cross-profile installation was performed.

## Commands and scope

- `uv run pytest tests/v2 -q`: 71 passed (including 10 comprehensive P4 unit/integration tests in `tests/v2/test_p4_controller.py` covering risk rubric red flags, deterministic resolver and Codex-only allowlist, user overrides, read-only observed config, quota/time/token ceilings yielding checkpoint/decision, refusal of escalation on CI wait / timing, substantive defect repeat escalation, telemetry deduplication without fabricated dollars, and status CLI naming source, contract, milestones, CI, QA, counters, lease, missing requirements, next safe action, and cost).
- `uv run python scripts/verify-p4.py`: executes the v2 pytest suite with JUnit XML normalization, executes the real Cucumber P4 scenario (`@models`) against the real `apipe controller` CLI and disposable Git repositories/SQLite journals, exercises independent milestone verification and journal replay, and classifies remaining P5-P6 scenarios honestly.
- `uv run apipe controller <subcommand>`: expanded CLI surface with `route-milestone`, `record-telemetry`, `telemetry`, `evaluate-escalation`, `check-ceilings`, and enhanced `status`.

## Evidence-to-skill table (P4)

| Skills | Executable evidence / actual refusal |
|---|---|
| foundations, unit | `tests/v2/test_p4_controller.py`: risk rubric high-risk overrides to strong tier; locally authorized Codex-only allowlist and refusal of unauthorized provider fallback; user override precedence and audit recording; read-only inspection of observed model/delegation configuration; quota/time/token ceilings yielding checkpoint/decision never completion; non-substantive triggers (CI wait, quota timing, rate limit) refused for failure escalation; substantive defect repeat triggering tier escalation; telemetry event deduplication and `NOT_MEASURED` cost retention (no fabricated dollars); status CLI naming source, contract, milestones, CI, QA, counters, lease, missing requirements, next safe action, and cost |
| integration, security | `src/agentic_pipeline/controller.py`: authorized Codex-only provider/model allowlist validation; refusal of unauthorized provider fallbacks with `SECURITY_INCIDENT` error; audit logging of model selection in SQLite journal; telemetry aggregation per feature and per model; quota ceiling enforcement |
| bdd-acceptance, integration | Real Cucumber scenario in `features/pipeline-v2/delivery.feature` bound in `features/support/steps.ts` against `uv run apipe controller`: Codex-only routing is explicit and risk-aware (`@models`), selecting strong tier with recorded rationale and actual model, verifying CI waits and quota timing do not trigger failure escalation, and proving unauthorized provider fallback is refused |

## Harness freeze and residual scope

- Frozen `features/pipeline-v2/delivery.feature` SHA-256 remains `16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62`. # g0:allow:secrets docs/pipeline-v2/execution-briefs.md public frozen feature digest
- Full-suite dry-run discovery after P4 has 152 defined/skipped steps and 33 undefined steps belonging to P5-P6 scenarios (`@operations`, `@bdd @negative-control`, `@browser` served vs preview).
