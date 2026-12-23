---
doc_id: pipeline-v2-p3-testing
kind: reference
title: "P3 candidate testing contract and reproduction — substantive QA accounting and exact-head release governor"
status: current
covers:
  - tests/v2/test_p3_controller.py
file_hashes:
  - 6fbef4994421 tests/v2/test_p3_controller.py
fingerprint: sha256:05322b42c7e0ce41fb1f3e02e3f841cb623aeb28e2c49c236cdd84d3f44d63d7
---

# P3 candidate testing contract and reproduction — substantive QA accounting and exact-head release governor

Status: P3 bootstrap milestone gate satisfied at candidate level; NOT whole-program delivery, PR publication, CI or independent QA. No live runtime or cross-profile installation was performed.

## Commands and scope

- `uv run pytest tests/v2 -q`: 61 passed (including 6 comprehensive P3 unit/integration tests in `tests/v2/test_p3_controller.py` covering CI waiting, substantive review/repair accounting, receipt verification, visual refusal, stale merge race, and landing verification).
- `uv run python scripts/verify-p3.py`: executes the v2 pytest suite with JUnit XML normalization, executes the 5 P3 Cucumber scenarios (`@ci`, `@qa`, `@visual`, `@release`) against the real `apipe controller` CLI and disposable Git repositories/SQLite journals, exercises independent milestone verification and journal replay, and classifies remaining P4-P6 scenarios honestly.
- `uv run apipe controller <subcommand>`: expanded CLI surface with `process-ci`, `record-review`, `record-repair`, `verify-targeted`, `evaluate-release`, `submit-release`, and `verify-landing`.

## Evidence-to-skill table (P3)

| Skills | Executable evidence / actual refusal |
|---|---|
| foundations, unit | `tests/v2/test_p3_controller.py`: nonconsuming CI wait accounting; substantive review debit (`substantive_qa_reviews`) and bounded repair debit (`source_repair_rounds`); original-reviewer targeted verification; self-review and stale-head review rejection; visual/a11y rejection blocking merge eligibility; stale-head merge race refusal; landing acknowledgement vs target readback verification |
| integration, security | `src/agentic_pipeline/controller.py`: authenticated independent reviewer validation (`reviewer_role`, non-author, non-worker); exact-head CI notification processing (`process_ci_notification`) without polling model invocation; provider merge outbox submission and landing verification (`verify_landing`) confirming expected content and intended deletions on target branch |
| bdd-acceptance, integration | 5 real Cucumber scenarios in `features/pipeline-v2/delivery.feature` bound in `features/support/steps.ts` against `uv run apipe controller`: pending CI is a nonconsuming wait and succeeding CI schedules QA (`@ci`); genuine stale DM defect debits exactly one review and one bounded repair, followed by original-reviewer targeted pass without erasing history (`@qa`); visual/a11y rejection blocks product approval and merge eligibility (`@visual`); stale reviewed head A cannot merge PR head B (`@release`); provider merge acknowledgement alone remains unlanded until target readback confirms landing SHA and deletions (`@release`) |

## Harness freeze and residual scope

- Frozen `features/pipeline-v2/delivery.feature` SHA-256 remains `16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62`.
- Full-suite dry-run discovery after P3 has 147 defined/skipped steps and 38 undefined steps belonging to P4-P6 scenarios (`@models`, `@operations`, `@browser` served vs preview).
