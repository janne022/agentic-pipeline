---
doc_id: pipeline-v2-execution-briefs
kind: reference
title: "Bounded worker execution briefs"
status: current
covers:
  - docs/pipeline-v2/completion-ledger.json
file_hashes:
  - 3ebabdcde24c docs/pipeline-v2/completion-ledger.json
fingerprint: sha256:9bab5a88960420c331ffe6d8f4f9195c6a8edb711124fef80e0cce2a443c19e0
---

# Bounded worker execution briefs

## Shared binding contract — every phase

Read `program.md`, `progress.md`, `inventory.md`, the full `rfc.md` (or uncompressed original) and `testing-extension.md`, then the current phase below. RFC 22 is the execution brief; RFC 18 plus extension is the final completion contract. `completion-ledger.json` preserves every obligation; no phase completion means the program shipped. No objective may disappear because a run ends.

Use existing `/home/<user>/work/pipeline-v2`, branch `feat/pipeline-v2-evidence-contracts`, repository `janne022/agentic-pipeline`. Starting prepared checkpoint is `7ec8e6822b`, with a small uncommitted public-document-digest scanner annotation to preserve. Verify actual current HEAD/status on entry: predecessor phases will advance the branch. Never create/switch competing branches, discard inherited work, reset counters or force a terminal transition. One writer, no merge. All phase cards belong to one bootstrap program, not independent feature deliveries. Native sequential phase tasks are temporary until the new engine can represent true milestones.

Only source/candidate changes; no live native edits, active product cards, installed profile skills/config/model overrides, permissions, deploys, production DBs or existing fixture resets. Native source is `/home/<user>/.hermes/hermes-agent`, not `/home/<user>/hermes`; use `hermes --print-runtime-command` for the public interpreter bridge. Preserve native local patches. Runtime changes must be separately tested, idempotent local patches, never a Hermes fork/upstream PR. Prepare protected-file changes only as a specifically reviewable candidate; do not activate them.

One implementation stream, one final comprehensive independent QA, one bounded repair and targeted verification. P1 independent acceptance-author work and deterministic negative controls are not permission for repeated broad review agents. Current Codex access is retained. No recurring LLM supervisors. Set 1800-second bounded runs and fresh sessions; source failures may escalate, time/CI/admin waits do not. If a milestone remains incomplete, checkpoint exact candidate/tests/resources/next command and continue its own scope, never fabricate success or ask for reauthorization of already requested work. Use native supported recovery/schedule semantics only after verifying actual signatures. Call terminal tools correctly; local-only phase completion is permitted ONLY when that phase's executable gate is genuinely satisfied.

TDD for new behavior: observe a meaningful RED assertion, implement, GREEN, affected regression. Independently check test quality with missing behavior/authorization mutations; import errors and undefined steps are not valid RED. No skipped/pending/undefined/zero-selected/nonasserting required scenarios. No mocks labeled PostgreSQL/RLS, no frontend preview labeled served E2E, no synthetic OAuth labeled live transport. Required unavailable evidence is NOT_MEASURED and blocks the corresponding gate.

Keep source modules cohesive and reuse current CI/release/fixture helpers before adding abstractions. Python controller + stdlib SQLite/strict typed validation is sufficient unless demonstrated otherwise. Cucumber.js canonical BDD + Playwright driver are named in authorized RFC; pin exact compatible versions, enforce pnpm cooldown 4320, record lock footprint and installed/latest distinction. Additional unrequested dependencies need owner review; do not silently add assertion/schema/ORM frameworks. Preserve frozen Python install and existing gates. Source testing skills must be read from candidate until a staged installation is approved; do not sync into other profiles.

Commit tested checkpoints on this branch. Update `progress.md` compactly and ledger only with actual evidence references. Preserve full report/log artifacts under ignored `.apipe/artifacts/pipeline-v2/`, content-addressed by final source/contract/harness/fixture/run where applicable, and attach phase evidence durably with native tools. Record commands, exits, counts, actual environment and head. A report hash/schema alone is not proof of a meaningful test. Do not describe all-section completion while any ledger obligation remains open.

## P1 — Executable acceptance and enforceable testing contracts

Act as the independent acceptance-author/harness owner for subsequent implementation phases. Parent planner has authored `features/pipeline-v2/delivery.feature`, SHA-256 `16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62`. Preserve scenario semantics; record approved changes if binding discovery reveals a genuine ambiguity. Bind full scenarios over subsequent phases rather than inventing fake passing step bodies. Undefined/pending future scenarios remain visibly incomplete, never P1 success evidence. P1 gate is its explicit harness/quality subset plus meaningful RED for future missing behavior, not the full feature green.

Deliver:
- A single actual Cucumber runner, version-pinned config/lock, per-scenario world/hooks and real assertion bindings. Preserve conventional pytest; do not wrap pytest outputs in fabricated Cucumber JSON.
- Strict schema-backed feature/requirement/coverage/milestone/test-strategy/evidence contracts with field-level errors (`code`, `field_path`, `expected_schema`, `provided_type`, `retryable`, `required_action`), fail on missing/unknown relevant fields and invalid IDs/hash formats. Reuse and harden `acceptance_reports.py`, currently 23 tests; it is normalization only and explicitly cannot certify assertions.
- A real disposable tiny served application with canonical route/backend, isolated owned PostgreSQL container or database ending `_test`/`_ci`, two tenants, least-privileged app role/RLS, independent readback and owned teardown. Do not touch existing port 55432 or shared app DBs. Allocate own loopback ports. Browser must hit actual served backend, assert real persistence/denial, capture real viewport/AX/trace/screenshot artifacts. Clearly label synthetic auth.
- Foundations skill plus dedicated unit, integration, browser-E2E, BDD-acceptance, accessibility, visual-regression and security skills. All eight prescribe applicability, repository tooling/fixture resolution, assertion strength, isolation/cleanup, negative paths, evidence, forbidden shortcuts and deterministic gates. Source manifest rows required; staged drift/install tests only, not other-profile writes.
- Planner strategy resolver selects and loads relevant skills by changed surfaces/risk/architecture/visible behavior. Machine-check strategy-to-layer/environment/case requirements. Workers must run assigned layers within each milestone. Independent executor validates real execution/artifacts, not a worker-supplied `verified: true`.
- Anti-tamper freeze across feature/steps/hooks/runner/config/fixtures; reviewed rebaseline/change events. Runtime assertion instrumentation plus negative controls where needed; explicitly do not claim static keyword checks prove nonvacuous tests.

P1 gate: actual Cucumber happy path and behavior-missing RED (all steps defined), real served browser/PostgreSQL persistence and two-tenant denial; zero/undefined/pending/skipped/no-op/missing-assertion/wrong-fixture/tag-exclusion/false-preview layer-substitution injections fail at intended gates. Real a11y/visual evidence must be classified rather than fabricated. Unit normalization tests remain green; repository regression results recorded. Deliver an evidence table mapping these tests to the new skills/strategy contracts. Freeze initial harness hashes for P2 onward.

## P2 — Durable controller and fresh milestone sessions

Depends on P1. Implement cohesive controller package and usable apipe CLI entry points, not a disconnected simulator alone. Use dedicated SQLite append-only journal + materialized state with DB constraints/transactions, expected revisions, idempotency payload binding, lease fencing/expiration, exclusive canonical worktree writers, milestone DAG validation/scheduling, run identities, evidence records and atomic outbox. Model text is never a transition authority.

Implement feature/milestone/QA/CI separation per RFC 7, exhaustive transition guards and typed failure categories. Full evidence tuple binds repo/full SHA/clean tree/contract/harness/fixture/runner/result/skill versions. Clean independently launched executor reproduces assigned required checks plus passing regressions. Worker completion asks verification; never feature done. Pinned session packages load only current milestone/source/decisions/defects/required skills and commands, with history archived rather than injected.

Checkpoint/runtime/crash recovery must preserve committed AND dirty work, fence stale workers, safely clean only owned resources and resume the same milestone in a fresh session. Zero exit without terminal call records protocol outcome, not acceptance. Implement compatibility requests for actual native complete/review/block calls without native DB SQL or fake terminal receipts. Native bridge can be shadow initially, but executable isolated native-board tests are required before P5.

P2 gate: real SQLite persistence/restart/concurrent-process tests, every legal/illegal transition, duplicate/conflicting idempotency payload, stale revision/lease, worktree aliases/double writer, worker timeout/crash/rc0/no receipt, partial feature continuation, source/contract mutation invalidation, outbox before/after crash. Cucumber lifecycle/recovery slices must execute against the real controller and a disposable repository; no canned controller responses. Independent verification cannot be forged by a worker evidence payload. Record residual missing full-feature scenarios honestly.

## P3 — QA accounting, CI and release governor

Depends on P2. Reuse existing apipe CI/GitHub/review/merge adapters and native scheduled-wait API. Add controller admission rather than parallel GitHub policy. No PR/missing milestones/incomplete acceptance/missing CI/stale SHA/invalid artifacts/known gap blocks final QA before model invocation. CI wait/backoff is deterministic and no-agent. Missing, pending, failed, cancelled and stale CI have different outcomes and no substantive QA debit.

Dedicated counters: substantive reviews, source repairs, targeted verification, admin retries, attempts and runtime continuations. A fetched independent substantive exact-head verdict alone charges the relevant budget. Structured metadata errors are retryable administrative events. Preserve old history; never reset a budget or manufacture a receipt. Separate source/test defects, inconclusive and admin holds. Genuine review leads one bounded repair and original-reviewer targeted verification; exhaustion has explicit escalation with no illegal dead end.

Release requires approved contract/full integrated suite/exact-head CI/authenticated independent QA/protected policy/PR snapshot. Fetch and verify actual review identity/run/SHA/content/URL; same author/model text heading is not proof. Final reread before expected-head merge, outbox reconciliation after uncertain provider calls, verified content/deletions on target and merge-result policy. Controller merge remains shadow/disabled pending explicit owner activation; preserve current planner-final-approval. Test fake provider seams honestly as integration simulations, then P5 real disposable boundaries.

P3 gate: executable historical participant-appearance partial/no-PR/no-theme replay refuses QA and schedules missing work; PR40 pending-CI/admin errors spend zero QA allowance and later allow one genuine review; genuine stale-DM/source defect -> bounded repair -> targeted pass; duplicate webhook/review event exactly once; stale-head/base race refuses merge; forged/self/mismatched receipt rejected; landing acknowledgement alone never completes. Update Cucumber bindings without weakening frozen scenarios.

## P4 — Authorized model routing and economic telemetry

Depends on P3 for sequential bootstrap ownership (logical architecture dependency P2). Implement explicit versioned risk rubric including high-risk auth/data/UX overrides, planner per-milestone requested tier/rationale, locally authorized Codex-only model/provider allowlist and actual resolution/usage audit. Resolve actual configured model availability and delegation override; do not edit profiles or invent pricing/quota facts. Manual feature/milestone override, hard budget/quota ceiling -> checkpoint/decision, no false done. Escalate substantive repeat/source/context failures only, never CI/admin/infra/rate-limit timing. Demotion only owner-controlled/measured; no model learning daemon.

Record per feature/model calls/tokens/known cost or NOT_MEASURED, wall time, retries, human interventions, first-pass verified milestones/QA, escaped defects and verified landed completion. Usable status output answers current head/contract/milestones/CI/QA/counters/lease/missing requirement/next safe action/cost. Dashboard can be CLI/JSON; no unnecessary UI framework.

P4 gate: deterministic routing tests/security red flags/allowlist/override/actual-vs-requested/delegation/quota/failure escalation; prolonged CI waits trigger neither models nor escalation; telemetry deduplicates retries and does not invent dollars. Real CLI exercises against disposable controller state; Codex-only scenario green.

## P5 — Native adapter, adversarial pilot, shadow and rollback

Depends on P4. Wire installed native contracts through supported public APIs with version/capability discovery; use runtime launcher argv, not mixed Python packages. No native DB direct writes. Isolated native board and repositories only. Exercise real native producer -> scheduler -> worker checkpoint -> executor -> reviewer admission lifecycle, including native handoff metadata and CI waiting. The new controller must be actually usable, not merely a library the current planner ignores. Prepare explicit opt-in activation/shadow entry point and compatibility patch if needed; no live adoption until approved.

Run the RFC 16.3 disposable product replay fixtures and complete fault matrix: partial delivery, pending CI, substantive DM regression/repair, weak bindings, scope change, stale merge race, timeout/crash, external hold, owned orphan cleanup, visual false-positive. Real compiled/served browser+PostgreSQL/RLS/tenancy/persistence/failure/cleanup evidence; no frontend preview or mock DB substitution. Controlled provider replays are labeled simulated, never live OAuth/GitHub evidence. Real GitHub publication/CI may be exercised on this program's PR without merging or altering permissions.

Rehearse shadow comparison, backup/restore, migration preserving old counters/history, opt-in rollout and rollback/disaster recovery on disposable state. Unknown listeners and sentinel data survive. Run concurrency/repeated fault chaos with measured recovery/event duplication/orphan/CI-model-call outcomes. Retention, privacy/redaction, flake/NOT_MEASURED policy and safe owned cleanup are exercised, not prose-only.

P5 gate: full required frozen Cucumber suite executes with no undefined/pending/skipped/nonasserting cases; all seven required layer receipts genuine and independent; every historical simulation fails/passes at correct controller boundary; native lifecycle and rollback real tests pass. Record any external evidence/activation approval still missing as explicit program gap, not a fabricated pass. Commit pilot code/evidence indexes, update ledger and operator runbooks.

## P6 — Program contract audit, publication and independent QA

Depends on P5. Reconcile every RFC 18 obligation and QE extension with stored reproduced evidence, plus RFC 17/22 gates, decisions and runbooks. Do not simply mark entries verified from predecessor summaries: rerun and inspect exact candidate code/artifact/report provenance. Require standards gates, full classified tests, all-feature BDD, deliberate test-quality faults and final source/contract/harness/fixture tuple. Resolve all acceptance failures within scope.

Publish exactly one program PR from the inherited branch to `janne022/agentic-pipeline` with requirements/acceptance checklists and actual execution receipts; use existing authorized credentials without displaying tokens. Verify remote ref and PR metadata readback. Preserve generated runner parity and existing workflows. Do not bypass required CI or edit protections. Exact-head CI waiting must not invoke QA prematurely. When candidate is genuinely reviewable request same-card `qa-judge` review with canonical metadata and artifacts, one comprehensive review then one bounded repair/targeted verification. QA must attack the acceptance checklist and weak-test resistance, run actual layered tests, and post its genuine exact-head verdict on the PR with readback. Do not merge as implementation worker.

Current native final planner approval and merge consumer remain authoritative until separately approved cutover. Delivery distinguishes candidate/published/reviewed/merged/installed. Do not mark program delivered unless Section 18 including verified landing and owner approval for any authorization changes is actually satisfied. If an explicit owner activation decision remains, report the exact diff/switch/evidence and recommendation once; do not claim cutover or create indefinite coordinator tasks.
