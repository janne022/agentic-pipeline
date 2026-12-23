---
doc_id: pipeline-v2-program
kind: reference
title: "Pipeline 2.0 implementation program"
status: current
covers:
  - docs/pipeline-v2/completion-ledger.json
  - docs/pipeline-v2/rfc.original.md.gz
file_hashes:
  - 3ebabdcde24c docs/pipeline-v2/completion-ledger.json
  - 2437d025c03b docs/pipeline-v2/rfc.original.md.gz
fingerprint: sha256:4cdbd8ed71817368419dd9a46df0c40949ed7c60d5a59fe5b867a2cc8ab47a1f
---

# Pipeline 2.0 implementation program

## Authority and durable navigation

- `rfc.original.md.gz`: byte-for-byte original user-supplied RFC in a deterministic gzip archive. `rfc.md` is its readable copy with six inline scanner annotations for public enum literals, not credentials; no requirement or identifier is changed. Section 22 is the execution brief. Section 18 is the complete program-level completion contract.
- `testing-extension.md`: mandatory additional quality-engineering requirements, equally binding.
- `completion-ledger.json`: every Section 18 checkbox, verbatim, plus extension requirements. A status without reproduced evidence never closes a requirement.
- `inventory.md`: source-grounded current-to-target architecture; distinguish installed code, candidate, and authorized rollout.
- `decisions.md`: RFC Section 21 decisions, alternatives, reversal paths and evidence.
- `progress.md`: compact current checkpoint; history belongs in commits and stored test artifacts, not repeated prompts.

This program is NOT complete until every Section 18 obligation and the extension has reproduced evidence, independent review, pilot and rollback. Implementation milestones are checkpoints, not separate shipped features. Keep one feature branch and normally one PR. Do not narrow this request into a parser or demonstration.

## Ownership and safety

One implementation owner, sequential milestone sessions on `feat/pipeline-v2-evidence-contracts`; one writer for this worktree. Planner owns contract semantics. An independent acceptance author/reviewer owns the oracle boundary. One comprehensive independent review, one bounded repair, then targeted verification; administrative waits do not spend source-review budget. Escalate remaining security/acceptance failures, never waive them.

Candidate worktree: `/home/<user>/work/pipeline-v2`, base `dcfbde146754fd143b06b01af105846e53fa9103`, repository `janne022/agentic-pipeline`. Live pipeline `/home/<user>/agentic-pipeline-runtime` must not be edited. No production DB, active product card, existing review history, profile settings, installed skills, branch permission or merge authorization changes. Native runtime work, if necessary, is a tested idempotent local patch, never a Hermes fork/upstream PR. Prepare integration in shadow mode; retain existing final planner authorization until owner-approved cutover.

## Executable milestones

| ID | Dependencies | Result and test strategy | Routing |
|---|---|---|---|
| P0 | none | Inventory actual native tools/lifecycle, protected paths, architecture, threat model and all requirement mappings. Baseline existing gates. No live behavior changes. | Sol, high risk |
| P1 | P0 | Single canonical BDD runner and real served/isolated PostgreSQL tracer journey; strict report parser, oracle freeze/RED/negative controls; shared testing-foundations and seven dedicated skills. Unit parser/schema and adversarial layer-substitution tests run here. | Strong Codex, independent oracle author |
| P2 | P1 | Transactional journal + materialized state, optimistic revisions, leases, idempotency/outbox, milestone DAG/session packages, checkpoint/crash recovery. SQLite integration/concurrency/crash tests run here, not deferred to QA. | Strong Codex |
| P3 | P2 | Reuse existing exact-head CI/merge adapters; QA admission, independent fetched receipts, separate counters, repair/targeted review, merge/landing reconciliation. Historical partial-delivery and pending-CI regressions, stale-head races, provider fault tests. | Strong Codex |
| P4 | P2 | Deterministic risk tiers, authorized Codex-only resolution, explicit overrides/quotas, substantive escalation, telemetry. Unit+integration tests prove waits never invoke models. | Codex, strong for dispatch authority |
| P5 | P3,P4 | Real disposable native-board and product pilot, browser+DB+tenancy/persistence+fault evidence, shadow comparison, migration and tested rollback. No active-card rewrites. | Strong Codex, independent review |
| P6 | P5 | Chaos/recovery repeat runs, privacy/retention/flake/runbooks and program evidence audit. Exact-head PR CI and genuine QA; controlled cutover only with owner approval. | Controller + independent QA |

For each milestone: load testing-foundations and relevant layer skills; derive a milestone-specific machine-readable strategy listing changed surfaces, risk, commands, fixtures, selected checks, negative cases and required evidence. Workers write and run their milestone tests. The controller independently reproduces required evidence. No layer may substitute for another.

## Resume protocol

Read this file, `progress.md`, current ledger, current Git head/status and only the current milestone's source/evidence. Verify ownership before writing. Preserve candidate changes on timeout; persist a checkpoint naming head, tests, open criteria, owned resources and next command. A clean worker exit without terminal protocol is recovery, never feature completion. Fresh session receives compact source-of-truth package; do not copy full run history.

## Delivery gate

Run all repository standard gates (`uv run pytest -q`, `uv run apipe check --base origin/main` with required PR checklist when publishing) plus the new classified suites. Distinguish original baseline failures from regressions. Exact current-head CI, authenticated independent QA, protected merge policy, verified landing, pilot/rollback receipts and every completion-ledger obligation are required. Unavailable live external integration is NOT_MEASURED, never synthetic live evidence.
