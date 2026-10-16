# Architecture decisions — Pipeline 2.0 candidate

Status: implementation decisions for this authorized candidate; no live cutover or merge-permission change is implied. Each decision remains OPEN until its tests are stored in the completion ledger. Native source discovery is recorded separately in inventory.md.

## ADR-01 — One BDD runner

Choose Cucumber.js as the canonical Gherkin orchestrator, with Playwright as browser driver only (not a second BDD runner). Preserve pytest and existing fast tests in this Python toolkit; preserve consuming repositories' Vitest/native-CDP suites. The RFC explicitly authorizes evaluation/adoption of these runners; record exact package versions, installed/latest distinctions, lockfile footprint and cooldown before candidate adoption. Additional dependencies beyond the named runner/driver require owner review. No hand-written Gherkin parser or fake report generator may stand in for executing a mature BDD runner. Reversal: change adapter after replay parity, not scenario semantics.

## ADR-02 — Independent oracle boundary

Planner freezes feature contract and requirement ledger. Acceptance author establishes executable RED (assertion failure, not undefined step/import/fixture failure). Protect scenario, step, hook, runner and fixture hashes. Implementation workers request reviewed changes; never edit a failing oracle silently. Required negative controls prove representative missing behavior and broken authorization fail. Final QA independently attacks assertion adequacy. Reversal: ownership can be tightened; no unreviewed weakening.

## ADR-03 — Dedicated transactional controller journal

Use Python stdlib SQLite for the controller event journal/materialized state, with atomic transitions, revision compare-and-swap, uniqueness constraints, leases and outbox. Native Kanban remains the card/run store through an adapter; do not write native tables directly. Existing native states do not express the full RFC lifecycle. Two databases plus GitHub cannot share a transaction: use durable intent, idempotency/readback and crash reconciliation. Test every uncertain side-effect boundary. Reversal: export events and replay into another store after parity checks.

## ADR-04 — Sequential milestone writers

One feature card, one worktree/branch, one writer. Fresh bounded sessions advance small verified milestones and preserve checkpoints. Parallel writing is disabled initially; independent read-only acceptance/QA work is allowed. For bootstrapping this engine, native phase tasks may temporarily model the implementation program's milestones with explicit dependencies and local checkpoint completion only. They do not declare the program delivered or reset review history. Reversal: separate worktrees and explicit integration ownership only with tested policy.

## ADR-05 — Reuse release/CI adapters; retain live authority

Reuse `ci_verdict.py`, `ci_wait.py`, `mergeauth.py`, `mergereview.py`, `mergeprovenance.py`, `mergedecide.py` and CLI merge-exec instead of introducing a competing GitHub client. Add controller evidence admission before existing gates. Native planner-final-approval remains on; controller merge is shadow/deny-by-default until independently proven and owner-authorized. Test exact candidate/base snapshots and merge-result semantics, provider head guard, fetched receipt identity and content landing including deletions. Reversal: rollout switch restores old route; no history rewriting.

## ADR-06 — No low-risk QA bypass

Disabled by default. The owner requested independent QA for security/UI/high-risk work. Deterministic checks do not waive judgment. Budget one comprehensive review, one repair and targeted verification, with administrative counters separate. Reversal requires explicit owner-approved eligibility and measured escaped-defect history.

## ADR-07 — Codex-only authorized routing

Observed default planner model `gpt-6.1-sol`; implementation and QA `gpt-6-luna`; default and worker delegation override `gpt-6-luna`, all through `openai-codex`. These are observed configured models, not proof of unlimited quota. New controller resolves tiers through a user-controlled allowlist; log actual requested/resolved model and provider. Strong implementation may pin the currently authorized Sol model for high-risk controller/security work. Do not change profiles/subscriptions, assume prices, or silently fall back. Reversal: owner adjusts explicit allowlist.

## ADR-08 — Private content-addressed evidence

Store report/trace/screenshot artifacts outside tracked source, indexed by digest and exact provenance tuple. Redact at source and ingestion; fixture credentials/sessions never enter prompts or published receipts. Define bounded retention with protected audit manifests and safe run-scoped garbage collection. An artifact path is not proof until bytes and digest are read back. Reversal: export manifests/artifacts to approved storage without changing identities.

## ADR-09 — Protected policy

Feature branches cannot approve their own policy/test-oracle edits. Resolve trusted policy independently of candidate checkout; require approved change events with diff, approver, old/new hash and evidence invalidation. Protected workflows/instructions and merge permissions require separate explicit owner authorization. Reversal: restore prior trusted version through the same change process.

## ADR-10 — Legacy history is immutable

Pilot only disposable boards/repositories/services. Shadow compares decisions without mutating active cards, old counters or old approvals. Migration maps historical events with their original meaning; it never backfills fictitious approvals or resets spent budgets. Rehearse backup/restore/rollback and recovery before switching. Reversal: disable controller dispatch and resume old adapter with preserved native state.

## ADR-11 — Testing layers are enforceable capabilities

Seven dedicated skills share foundations. Planner selects a per-milestone test strategy by surfaces, architecture, security and visible behavior. Executor runs approved commands with independently observed fixture capabilities. Evidence carries actual layer and environment; unit cannot satisfy integration, mocks cannot prove PostgreSQL/RLS, preview cannot prove served E2E, synthetic OAuth cannot prove live service. Skill/hash/version, selected checks and negative controls are machine-enforced admission inputs. Reversal: contract changes require owner approval and re-baselining, never weakening by report shape.
