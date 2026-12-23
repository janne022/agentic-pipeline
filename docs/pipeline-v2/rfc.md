---
doc_id: pipeline-v2-rfc
kind: reference
title: "Hermes Engineering Pipeline 2.0"
status: current
covers:
  - docs/pipeline-v2/rfc.original.md.gz
file_hashes:
  - 2437d025c03b docs/pipeline-v2/rfc.original.md.gz
fingerprint: sha256:409d8a644dbc33801d14f76c8c79881f283885ce5c883d7a99f735d98d482027
---

# Hermes Engineering Pipeline 2.0
## Executable Acceptance, Milestone Workers, Adaptive Models, and Evidence-Gated Delivery

Repository note: the untouched supplied document is archived in `rfc.original.md.gz`. This readable copy adds only this note, front matter, JSONC highlighting for an annotated example, and six explicit secret-scanner annotations on public enum strings. Requirements and identifiers are unchanged; the pipeline's security gate is not weakened.

**Status:** Proposed architecture and implementation mandate for the GPT-6.1 Sol planner  
**Prepared:** 16 October 2026  
**Audience:** Planner/orchestrator implementer, Hermes pipeline maintainer, QA reviewer, and repository owners  
**Intent:** A serious redesign, not a cosmetic adjustment or a quick Gherkin experiment  
**Scope:** The user's custom Hermes + Kanban software-delivery workflow; not a request to change current project cards or production systems immediately

> **Design thesis.** The pipeline should never confuse *work performed* with *requirements satisfied*, *a tool transition* with *a technical verdict*, or *a green test runner* with *a good product*. A worker may stop, crash, time out, or produce partial code without ending the feature. Acceptance evidence belongs to a deterministic controller; judgment belongs at explicit, bounded review boundaries; the model is an implementation resource, not the authority that declares its own success.

## Navigation

- **Sections 1–3:** observed failures, architectural objectives and responsibility boundaries.
- **Sections 4–6:** executable Gherkin, requirement coverage and milestone worker sessions.
- **Sections 7–9:** transactional state machine, model routing and evidence provenance.
- **Sections 10–12:** real browser/DB testing, product quality, independent QA and guarded merge.
- **Sections 13–16:** repository integration, native Hermes migration, security and adversarial tests.
- **Sections 17–22:** implementation program, Definition of Done, metrics, runbooks and Sol execution brief.
- **Appendices A–D:** example transition guards, BDD checklist, case notes and technical references.

---

# Executive decision

Rebuild the Hermes development pipeline around **executable Gherkin scenarios** as its first-class product acceptance contract, **small durable milestones** executed in **fresh bounded worker sessions**, **risk- and complexity-aware model routing**, and a **transactional, evidence-gated controller** that owns state transitions and release/merge checks. Maintain one cohesive feature card and normally one feature branch/PR, but stop treating one worker invocation or one conversation as equivalent to the feature lifecycle.

The implementation must be ambitious and rigorous. It must test the pipeline itself, including the failure modes below. It should not be simplified into “write some `.feature` files and run Cucumber.” Real success means a model cannot deliver an unfinished feature as complete, a pending CI run cannot exhaust the QA budget, a worker crash cannot orphan delivery state, Gherkin step definitions cannot silently become no-op proof, and a merge cannot occur against a different commit from the one that was verified.

**Target steady-state flow:**

```text
Request / product intent
  -> Sol: normalize requirements, risk, scenario coverage, milestones, model policy
  -> approve/freeze versioned feature contract
  -> independent acceptance-harness construction + RED validation
  -> controller schedules ready milestone on appropriate model
  -> fresh worker run (same owned worktree; bounded scope)
  -> durable checkpoint or tested milestone completion
  -> independent milestone verification, evidence provenance and commit pin
  -> next milestone, optionally model escalation on substantive failures
  -> all-feature integrated acceptance + typecheck/build/security/visual gates
  -> exact-head PR + CI green
  -> independent QA of source, test adequacy, product quality and residual risk
  -> deterministic release controller confirms exact verified head and merges
  -> verified landing + evidence archive + measured feedback for routing
```

**Principle:** Sol plans and resolves ambiguity; models implement; executors verify; independent QA judges where judgment is required; the controller transitions and merges. Routine delivery should **not** require Sol to babysit a green CI run or perform a ceremonial final merge. This does **not** mean Gherkin alone is sufficient to authorize every merge.

# 1. Source-grounded diagnosis

This section distinguishes evidence in the provided card excerpts from our architectural inference. It is not a claim to have examined the complete ChasHack repository, Hermes source code, or current CI configuration.

## 1.1 Case A — Participant appearance: premature partial handoff

The participant-appearance card required, among other things, a genuine served public event page, a one-page signup, reusable appearance editor controls, a guild-scoped saved-theme library and API, legacy-safe rendering, strict cosmetic version preservation, responsive browser evidence, tests, checked plan evidence, a PR, exact-head CI, and independent QA. The user had already settled key product decisions: event details alongside the form on desktop, one scrolling form, and HTTPS image URLs rather than uploads.

The reported candidate head `43a39eee999b89d53372671b66eae9703b9e7276` changed four files with 74 insertions and 21 deletions. QA found no PR, no theme-library/API/appearance-editor work in the changed paths or implementation search, and missing browser/checklist evidence. The worker's own handoff acknowledged missing deliverables. These are concrete signs of an **unfinished implementation presented for review**; they are not, by themselves, an audit of every repository file.

**Failure class:** feature scope larger than a single bounded execution; output completion conflated with feature completion; no deterministic admission gate preventing known-incomplete handoff; insufficient continuity across runtime limits; possible model difficulty maintaining coverage of a dense contract.

**Desired counterfactual:** a worker that finishes only the public route records a verified milestone or checkpoint, not `review_requested` for the whole card. The saved themes, appearance controls and real-served journeys remain open requirements. Controller schedules further work on the same feature without requiring Sol to restate the entire ticket.

## 1.2 Case B — DM buttons: QA accounting polluted by procedural events

In the reported PR #40 sequence, an initial QA transition was `changes_requested` solely because the exact-head GitHub check was **pending**. A subsequent worker exited with return code zero but no required terminal Kanban call. Another continuation encountered verification-metadata validation that reportedly rejected fields it had supplied. Only after recovery did a substantive QA source review identify real defects: stale/unauthorized DM controls remained active and regression coverage omitted several paths, including decline/join-request decisions, rejected/departed actors, cross-guild/event and app-role/RLS cases. A repair later passed CI, but the review-transition budget was reported exhausted by earlier nontechnical transitions.

**Failure class:** procedural wait treated as source-review rejection; review quota tied to status count rather than meaningful QA events; incomplete tool-schema error reporting; crash/terminal protocol brittleness; blocked closure after legitimate repair.

**Desired counterfactual:** `CI_PENDING` remains a nonconsuming wait state. The first *substantive* QA verdict consumes review attempt 1. Its bounded repair gets targeted re-verification without resetting history. Invalid metadata produces a precise schema error and a retry of the **same** transition; it cannot debit a technical-review budget. An implementation run that ends without a tool call becomes a resumable run outcome, not a silently lost feature.

## 1.3 Case C — A successful delivery that still exposed overhead

The supplied participant-team card example ultimately described a delivered PR with a genuine QA review and 28 served DOM/AX browser assertions, but its history included long-lived resumed runs, an owned test server holding a port, CI timing/accounting recovery, and extensive instructions to avoid recreating already verified work. This demonstrates that the existing pipeline can produce serious evidence; it also demonstrates that **artifact and lifecycle continuity** are too expensive when carried mainly in long textual instructions.

## 1.4 The observed cost pattern

The user's Hermes usage screenshot reportedly showed 1,048 API calls and roughly 241 million cumulative prompt/completion tokens in a long session, with seven compressions. These metrics do **not** establish a precise dollar cost or the exact caching split without checking the runtime's accounting semantics. They do support the concern that repeated planning, repair, status inspection and long-context reuse are major operational loads.

**Working hypothesis to measure, not assume:** reliability-adjusted cost (including repair, QA retries and human interventions) matters more than raw price per million tokens. A cheaper worker that leaves two major acceptance areas unfinished can cost more than a stronger worker that completes them.

# 2. Non-negotiable system objectives

1. **Executable product acceptance.** Feature-level Given/When/Then scenarios execute against real relevant system boundaries; pending/undefined/skipped cases cannot count as passing.
2. **Complete coverage and credible oracles.** Every mandatory requirement is represented in an executable behavior, a dedicated non-BDD gate, or a documented judgment gate; assertions must verify real outcomes, not the existence of superficial elements.
3. **No premature delivery.** A partial milestone can complete without completing the feature. Only the controller can advance feature lifecycle states after checking evidence.
4. **Small, resumable execution.** Fresh worker sessions carry current milestone context and durable artifacts rather than the full historical chat; limits and crashes create checkpoints.
5. **QA integrity.** Pending CI, infrastructure issues, tool validation and worker crashes do not consume substantive review allowance. Reviews remain independent and traceable.
6. **Safe release.** Every required check and review is tied to the exact commit actually merged; race conditions, stale evidence and unrelated branch changes are rejected.
7. **Model flexibility.** Planner assigns a model tier by measurable implementation risk; controller applies escalation on genuine failures; user can retain current Codex access until a later cost/quality evaluation.
8. **Security and isolation.** Disposable test DBs, tenant boundaries, auth scopes, protected configuration and secrets handling remain first-class gates; no dangerous environmental shortcuts.
9. **Product quality.** Accessible, readable, maintainable and coherent output matters even when behavioral scenarios pass; visual/design and code-quality checks have explicit ownership.
10. **Auditability without prose bloat.** A finite evidence record explains exactly what ran, where, on which SHA, with which result, and who approved it.

## 2.1 Explicit non-goals

- Replacing all unit tests with Gherkin; BDD is for observable acceptance and integration contracts, not every helper.
- Automatically approving every visual, UX, accessibility or security decision from green feature files alone.
- Giving one worker uncontrolled authority to alter its acceptance scenarios and tests until they pass.
- Spawning competing implementation writers in the same worktree.
- Bypassing repository branch protections, authentication rules, protected workflow files, or human approvals where legally/organizationally required.
- Automatically changing current model subscriptions or claiming a candidate model is stronger without controlled local evidence.
- Rewriting ongoing, already-delivered feature contracts without an explicit migration and owner consent.

# 3. Architectural components and ownership

| Component | Authority and responsibility | Must NOT do |
|---|---|---|
| **Sol planner** | Normalize user intent, preserve settled decisions, decompose requirements, author/freeze acceptance scenarios and milestones, assign risk/model tier; resolve genuine ambiguities | Mark tests passed based on prose; babysit routine CI or self-certify merge evidence |
| **Acceptance-author worker** | Build executable step definitions, fixtures and independent initial RED evidence against planner-approved scenarios | Quietly weaken/rename planner scenarios; implement product code merely to make the acceptance harness pass |
| **Implementation worker** | Implement one bounded milestone; run focused tests; produce checkpoint and requested evidence | Change frozen acceptance semantics, assert its own final approval, bypass gates or merge |
| **Deterministic test executor** | Run Cucumber, browser, API/DB, build, CI status readers, report artifacts and hashes | Trust worker-written claims without running tools; promote pending/skipped to pass |
| **Workflow controller** | Own state, lease, scheduling, retry/escalation, quotas, commit pins, preflight, review transitions and merge orchestration | Interpret product intent creatively or silently alter requirements |
| **Independent QA** | Review implementation adequacy, test oracle quality, UX/security/code risk, actual screenshots, and uncovered scenarios; issue an authentic bound verdict | Rewrite the source under review, claim synthetic sessions prove live OAuth, consume review credit for pending CI |
| **Release controller** | Re-read exact-head repository/CI/QA/branch-protection status and perform permitted merge; verify landing | Merge an unreviewed or superseded SHA, bypass required checks or self-approve missing QA |
| **User/operator** | Approve scope changes, resolve policy exceptions, inspect high-risk releases, override models or pause pipeline | Have to repeatedly write missing implementation instructions that the system could derive mechanically |

The first implementation may combine executor, controller and release controller in one service, but preserve their **logical authority boundaries** in code and audit events. Model-generated text is not an authorization token.

# 4. Executable Gherkin: product contract and test architecture

## 4.1 Framework selection

**Recommended starting point: Cucumber.js (`@cucumber/cucumber`) as the feature runner, TypeScript step definitions, existing Node/Vitest unit tests, and real browser/PostgreSQL drivers.** Cucumber.js supports `.feature` files, hooks, configuration, tag filtering, reporting and strict pending-step behavior. Its configuration also supports parallel execution, but parallelism must be enabled only after fixtures are isolated. See the official [Cucumber configuration](https://github.com/cucumber/cucumber-js/blob/main/docs/configuration.md) and [parallel guidance](https://github.com/cucumber/cucumber-js/blob/main/docs/parallel.md); pin and verify against the exact installed release, as main-branch docs may describe unreleased changes.

For browser journeys, **evaluate Playwright as the browser driver** because its locator assertions, tracing, screenshots and accessibility-tree snapshots offer clearer UI evidence. Existing native CDP fixtures can instead be wrapped in Cucumber initially; avoid replacing working synthetic-session harnesses merely for tool fashion. Playwright documents [ARIA snapshot testing](https://playwright.dev/docs/aria-snapshots) as one form of structural accessibility assertion, not a complete accessibility audit.

**Alternative:** `playwright-bdd` can be evaluated if the team prefers Playwright Test as the single orchestration runner. Do not simultaneously own the same feature suite with Cucumber and a Playwright BDD adapter without a clear reason: duplicated tags, hooks, reporting and fixtures create maintenance work. This is an architecture choice for a short prototype, not a license for two competing acceptance sources.

Preserve conventional fast tests. Organize testing into: domain/unit; API/DB/RLS integration; contract and security; real-served browser BDD; accessibility/visual checks; CI/lifecycle tests. Gherkin should orchestrate appropriate acceptance-level boundaries while unit tests give granular diagnosis.

## 4.2 Feature file rules

- One feature file per cohesive user capability or contract boundary; not one giant ticket dump.
- Scenarios state observable behavior and business rules, not source file names or implementation details.
- Use examples and parameter tables for important variants; do not explode combinatorics without risk justification.
- Scenarios include **failure and refusal behavior**, not only the happy path: unauthorized user, absent tenant, stale state, failed save, retry, image failure, concurrency and empty states where relevant.
- Mark tags by *purpose and runtime class*: `@api`, `@db`, `@browser`, `@security`, `@a11y`, `@visual-evidence`, `@slow`, `@regression`; avoid model/worker names as tags.
- Scenarios are planner-owned and versioned. No implementation-worker modification to their Given/When/Then semantics without reviewable change control.
- `Pending`, `undefined`, skipped, quarantined or filtered-out mandatory scenarios must make feature acceptance **incomplete**. A green shell exit alone is not the definition of completion.
- A test execution must reveal scenario count, selected tags, excluded cases, result categories and feature-contract hash. A no-tests-selected run must fail.

## 4.3 Example acceptance specification

Illustrative scenarios for the supplied participant-appearance feature (not verified against the current ChasHack repository):

```gherkin
@participant @browser
Feature: Public event and participant signup
  Participants can understand an event and register through
  one accessible scrolling form on the actual public route.

  Background:
    Given an isolated test tenant has a published event
    And that event has a valid signup form

  @desktop @smoke
  Scenario: Public page renders useful event details without custom media
    Given the event has default appearance settings
    When a visitor opens the real served public event URL at 1440 pixels
    Then the event title, schedule, description and signup action are visible
    And the page uses the participant appearance rather than admin console chrome
    And the signup action reaches the actual served signup route

  @mobile @a11y
  Scenario: Mobile signup is one readable page
    Given the event has eight required and optional questions
    When an eligible member opens signup at 390 pixels
    Then all questions are reachable within one scrolling form
    And no arbitrary six-question pagination is present
    And the document has no horizontal overflow
    And each required field has an accessible label and error connection

  @recovery @db
  Scenario: A failed save retains the member's typed answers
    Given an eligible member filled in two signup answers
    When the first registration save fails with a retryable server error
    Then the typed answers remain visible and unchanged
    And a recoverable error is announced
    When the member retries and the save succeeds
    Then the persisted registration contains those answers

  @security @db
  Scenario: Event appearance does not change submitted answers
    Given a registered participant has submitted private answers
    When the organizer applies a saved theme to the event
    Then the public event appearance updates
    But the registration answers and matching data stay unchanged

  @themes @security @db
  Scenario: A saved theme is snapshotted per event
    Given an organizer saved and applied a theme to an event
    When the organizer edits or deletes the saved theme
    Then the already-applied event keeps its original appearance
    And a different tenant cannot read or change that theme

  @browser @failure
  Scenario: A broken image URL does not destroy the signup layout
    Given the event appearance contains an HTTPS image URL that fails to load
    When a visitor opens the served event and signup pages
    Then the pages remain readable and usable
    And the image fallback preserves contrast and page geometry
```

Gherkin is the readable acceptance surface; **step definitions must implement real assertions against observable state**. “Then the registration persists” must query the isolated database or API with independently scoped test credentials, not simply check that a toast appeared.

## 4.4 Step definition governance and trust boundaries

The worker implementing feature code often also implements test bindings. That creates a conflict of interest. Avoid treating a green suite as independent proof if the same agent can weaken the oracle.

Recommended two-stage process:

1. Planner produces and freezes the approved `.feature` contract.
2. Acceptance-author creates hooks, fixtures, step bindings and RED evidence, independently from the production implementation when feasible.
3. Controller records the feature hash, step source hashes and baseline execution details. Expected newly introduced scenarios fail on missing behavior; existing scenarios remain green. “Undefined step” is a harness implementation failure, **not** an acceptable RED baseline.
4. Implementation worker may extend support utilities or request changes, but cannot silently edit approved acceptance scenarios, baseline assertions or test configuration to make its implementation pass.
5. Independent QA checks assertion strength, behavior coverage and the test diff. Test updates from the worker require explicit review and re-baselining, not automatic trust.
6. Controller reruns the acceptance suite in a clean, independently launched environment using the same immutable contract version.

For high-risk stories, consider a truly separate test-author model/session and ownership boundary. For low-risk stories, a deterministic oracle review and strong test-change gate may be sufficient. This is **risk-based independence**, not reflexively doubling every model call.

## 4.5 Avoid false-green BDD

Test these anti-patterns explicitly:

- `Then` step performs no assertion or always returns success.
- Step inspects mocks while requirement demands a live served backend.
- Test checks DOM text but not persistence, tenant isolation or membership.
- Test runs a Vite-only preview for a route shadowed by an Express/Node server route.
- Step swallows errors, retries all failures automatically, or treats skip/pending as pass.
- Screenshot is captured but never reviewed for the claimed visual property.
- Model edits the Gherkin to match its partial implementation.
- Test fixture bypasses production authorization logic without clearly indicating a synthetic session.
- Acceptance suite silently excludes security or mobile scenarios by tag filtering.
- Test asserts intended API handler exists even though the public URL serves another handler.

Implement **test anti-tamper checks** (contract diff review, changed-step detection, test selection checks, mutation or negative-control tests where feasible). A deliberately broken reference implementation should fail corresponding scenarios. Test quality is a deliverable, not an afterthought.

# 5. Requirement coverage, specification change and completeness

Gherkin should be the default executable representation of behavioral acceptance, but some acceptance obligations are different in nature: design quality, code readability, architecture boundaries, secrets, CI provenance, legal/security policy, and release constraints. Represent those explicitly rather than hiding them in awkward pseudo-Gherkin.

Introduce a **requirement coverage ledger** derived by the planner from the user's original request. This is more than a manual scenario-to-test spreadsheet: it is a machine-validated coverage declaration referencing concrete executable feature scenarios and other gates.

```yaml
# Illustrative contract schema; implement and validate a real schema.
contract_version: 3
feature_id: participant-appearance
requirements:
  - id: REQ-PUB-001
    description: Real served public landing and signup use one coherent frame
    assurance:
      - kind: gherkin
        selector: "@public-serving"
      - kind: visual_review
        artifact: "public-desktop-and-mobile"
  - id: REQ-THEME-004
    description: Saved themes remain tenant scoped and snapshotted
    assurance:
      - kind: gherkin
        selector: "@theme-snapshot @security"
  - id: REQ-CODE-002
    description: Giant signup route is split into maintainable components
    assurance:
      - kind: code_review
        rule: "route-composition-boundary"
```

A ledger entry isn't proof. The controller proves that referenced checks were selected/executed/passed and that required review decisions are present. QA assesses whether the ledger and scenarios truly cover the original intention. Each requirement must have **at least one appropriate assurance method**; truly nonautomatable requirements must have an accountable reviewer and evidence.

**Freeze policy:** user-approved product intent and Gherkin must not be rewritten during a repair simply to fit the implementation. Changes require a `contract_change` event with reason, diff, affected scenarios, whether prior evidence is invalidated, and owner approval according to risk. Changing an acceptance requirement after review requires re-running impacted checks. Administrative repairs do not need contract changes.

# 6. Milestone-based execution and bounded sessions

## 6.1 Primary recommendation

Use **one feature card, one owned branch/worktree, normally one PR, multiple sequential milestone sessions**. Milestone boundaries are not artificial feature boundaries; they are execution units with testable intermediate states. Keep one implementation writer at a time in a worktree by default.

Each milestone must have:

- A coherent product or infrastructure capability and explicit prerequisites.
- The subset of feature scenarios/gates it is responsible for making green.
- File/API ownership and known seams; no ambiguous cross-card ownership.
- A definition of “milestone complete” distinct from “feature ready for QA.”
- Expected evidence artifacts, resource ceiling, escalation rules and handoff record.
- A deterministic restart/recovery procedure.

**Do not require the whole feature suite to be green after milestone 1.** Instead, verify the assigned slice and ensure previously passing regression gates remain green. Full acceptance is mandatory at integration/release.

## 6.2 Example decomposition: participant appearance

| Milestone | Principal result | Assigned verification | Default tier suggestion |
|---|---|---|---|
| **M0 — Contract / harness** | Frozen Gherkin, fixtures, real-served route hooks; RED baseline | Undefined-step check, negative controls, seed isolation | Strong test author |
| **M1 — Appearance contract and renderer** | Validated DTO, legacy defaults, image fallback, cosmetic preservation | API, DB and renderer scenarios; compatibility regression | Standard/strong |
| **M2 — Served public page / signup** | Actual served landing and accessible one-page form; retained answers | Desktop/mobile BDD, save failure, AX/keyboard, screenshots | Strong frontend |
| **M3 — Named themes and editor** | Guild-scoped theme CRUD, snapshot semantics, create/edit/template controls and preview | Two-tenant DB/API and real browser editor flows | Strong cross-layer |
| **M4 — Integrated acceptance** | All scenarios green; regression/build/smoke, visual and source QA, PR/CI | Complete suite, original criteria, final QA and release policy | Controller + QA |

The dependency graph may allow preparatory work in parallel when truly isolated, but do not let multiple agents write concurrently to the same worktree. If future parallelism is valuable, use separate **milestone branches/worktrees**, explicit integration ownership, merge conflict checks and re-verification after combining. Parallelism is an advanced opt-in, not the default.

## 6.3 Session contract

Every fresh worker session receives a compact **current-state package**, not the unbounded chat transcript:

```text
Feature: participant-appearance  |  contract hash: <sha256>
Milestone: M2 public/signup  |  status: IN_PROGRESS
Owned branch/worktree: <verified local path and branch>
Base SHA / current HEAD: <verified values>
Required scenarios: <resolved selection + counts>
Relevant architecture decisions: <links and short immutable excerpts>
Files/seams: <bounded target surface>
Previously verified milestones: M0, M1 at <commit/evidence IDs>
Open substantive defects: <IDs, minimal current facts>
Commands/environment: <exact approved test fixtures, no secrets>
Completion rule: checkpoint, milestone_done, genuinely_blocked;
                 NEVER feature_done from worker text
```

The controller assembles this package from durable state and reads current source before dispatch. An older summary cannot override current repository/CI evidence. Keep diagnostic transcripts archived and retrievable on demand, not injected into every prompt.

## 6.4 The 1,800-second boundary

Treat a run's time cap as an execution boundary, not a delivery verdict. On deadline or token budget:

1. Worker commits/reports safe partial work if appropriate, lists exact tests run, open requirements and current failure.
2. Controller persists `CHECKPOINTED` with head SHA, changed paths, fixture status and next task.
3. Controller releases the lease and spawns a fresh worker session on the **same milestone**.
4. If a run dies with no terminal call, controller detects process termination, validates the lease/commit/evidence, records `RUN_EXITED_WITHOUT_TERMINAL`, cleans only owned resources, and schedules deterministic recovery. It must not infer feature completion from `rc=0`.
5. Repeat until the milestone is truly verified or a defined external blocker/risk ceiling is reached. Repeated source failure can escalate model tier; runtime timeout alone should not automatically count as bad model performance.

A checkpoint may be incomplete by design. It must **never** be confused with the independently verified `MILESTONE_VERIFIED` event.

# 7. Controller and state-machine design

## 7.1 Explicit state separation

Do **not** keep relying on ambiguous status strings that conflate tool transport, verification and QA. Suggested hierarchical state machine:

```text
FEATURE:
  DRAFT -> CONTRACT_APPROVED -> READY -> ACTIVE -> INTEGRATION_READY
  -> CI_WAIT -> QA_READY -> QA_APPROVED -> MERGE_READY -> MERGING
  -> LANDED_VERIFIED
        |                 |                |
        +-> PAUSED       +-> QA_DEFECTS   +-> MERGE_RETRY
        +-> BLOCKED_EXTERNAL / CANCELLED / SUPERSEDED

MILESTONE:
  QUEUED -> LEASED -> RUNNING -> CHECKPOINTED -> RUNNING
                        |         |
                        +-> VERIFYING -> VERIFIED
                        +-> FAILED_RETRYABLE -> QUEUED
                        +-> BLOCKED_EXTERNAL

QA:
  NOT_REQUESTED -> ELIGIBLE -> UNDER_REVIEW
  -> APPROVED | DEFECTS_FOUND | INCONCLUSIVE
  DEFECTS_FOUND -> REPAIRING -> TARGETED_REVIEW -> APPROVED | DEFECTS_FOUND

CI (orthogonal): NOT_STARTED | PENDING | SUCCESS | FAILED | CANCELLED | STALE
```

`CI_PENDING` and `QA_INCONCLUSIVE` are not `QA_DEFECTS_FOUND`. `REVIEW_REQUEST_VALIDATION_FAILED` is a *tool event*, not a QA verdict. A human/worker saying “done” is a request for verification, not a transition itself.

## 7.2 Hard state invariants

Implement these as code assertions plus database constraints/transaction checks, not just instructions:

- No `MILESTONE_VERIFIED` without completed, selected, passing required milestone checks against a pinned source/contract version.
- No `INTEGRATION_READY` while required milestones are missing or relevant regressions are red.
- No `QA_READY` if a PR is missing, any required exact-head CI check is pending/failed/stale, or evidence is incomplete. The QA may inspect early voluntarily, but that inspection is not the bounded **final technical review**.
- No `QA_APPROVED` from the worker's own review, an unverified comment, mismatched SHA, or a structurally invalid receipt.
- No `MERGE_READY` unless all required acceptance/gates and QA approval apply to the same full head SHA and approved contract version.
- No `LANDED_VERIFIED` until repository state confirms the expected feature content is on the target branch; an API “merge requested” response is insufficient.
- No source or contract mutation after final review without invalidating relevant approvals/checks and returning to verification.
- No worker may merge, change protected workflow policy, access production fixtures or claim independent QA for its own code.
- No review budget increment unless an authenticated, independent, substantive review verdict is recorded for an eligible exact SHA.

## 7.3 Durable event journal

Use an append-only event log and materialized current state. Events carry at minimum:

```jsonc
{
  "event_id": "uuid",
  "feature_id": "feat-001",
  "milestone_id": "M2",
  "event_type": "MILESTONE_CHECKPOINTED", // g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
  "occurred_at": "ISO-8601",
  "actor_role": "worker",
  "run_id": "native-run-...",
  "lease_id": "uuid",
  "expected_revision": 17,
  "source_head_sha": "40-char-git-sha",
  "contract_hash": "sha256:...",
  "evidence_ids": ["artifact-..."],
  "idempotency_key": "unique-transition-key",
  "details": {"remaining_scenarios": ["scenario-id"]}
}
```

This is an **illustrative schema**, not a statement about Hermes's existing native tool fields. The implementer must inspect actual Hermes/Kanban APIs and design an adapter, not assume these exact keys are supported.

Use optimistic concurrency (`expected_revision`), lease expiration, idempotency keys and atomic transition + evidence recording. Duplicate webhook delivery, retry after a timeout, or a stale worker must not advance the card twice or override a newer commit. Persist terminal receipts before acknowledging tool success. Test crash points before and after every external API call.

## 7.4 Structured error taxonomy

| Category | Example | Consumes QA source-review budget? | Automatic behavior |
|---|---|---|---|
| `CI_WAIT` | verify pending | **No** | Wait/poll with backoff; re-read SHA |
| `CI_FAILURE` | test job fails | No QA debit | Return to implementation/infra diagnosis |
| `SOURCE_DEFECT` | stale controls not retired | **Yes**, when independently reviewed | One bounded repair, targeted review |
| `ACCEPTANCE_GAP` | saved themes not implemented | **Yes**, if genuine reviewed defect | Continue missing milestone or repair |
| `TOOL_SCHEMA_ERROR` | metadata rejected | No | Validate locally; show exact field/path error |
| `RUN_PROTOCOL_ERROR` | worker exits without terminal call | No | Recover/checkpoint/resume |
| `INFRA_WAIT` | owned fixture port collision | No | Prove ownership, cleanup owned process only |
| `EXTERNAL_BLOCKER` | unavailable permission/service | No | State exact prerequisite, pause without invention |
| `CONTRACT_CHANGE` | user changes scope | New contract version, not a hidden QA reset | Invalidate impacted evidence; approval |
| `SECURITY_INCIDENT` | secret leak or prod DB target | Separate emergency lane | Stop writes, alert owner, preserve evidence |

A tool rejection must surface a machine-readable `code`, `field_path`, `expected_schema`, `provided_type`, `retryable` and `required_action`, with secret-safe diagnostics. This is the direct fix for the reported “fields supplied but missing” rejection. Avoid opaque error strings that force Sol to guess validator behavior.

## 7.5 Review accounting

Maintain independent counters for:

- `substantive_qa_reviews` — authenticated independent source/product verdicts.
- `source_repair_rounds` — bounded implementation changes following a genuine review.
- `targeted_qa_verifications` — follow-up proof of repaired defects.
- `administrative_retries` — CI waits, schema retries, receipt corrections and transient transport.
- `worker_attempts` and `runtime_continuations` — execution accounting.

Do not increment the first three because a PR check is pending or a transition was rejected. Preserve entire history; never reset or fabricate attempts to bypass a cap. A repair policy may require operator escalation after genuine repeated source defects, but it cannot trap a feature because unrelated administrative events depleted its repair allowance.

# 8. Model routing and escalation policy

The user's immediate preference is to **keep using current Codex access for now** and evaluate alternatives when the month ends. This proposal does not assume Claude, GLM, Mistral or any future model is connected or priced a certain way. Model capability labels must be **resolved from locally available, authorized models** at runtime, with account quota awareness.

## 8.1 Route by milestone, not individual tool call

The planner assigns a tier to each milestone using an explicit rubric. The controller resolves a real model for that tier subject to current budget, availability, provider restrictions and user overrides. Record the *requested tier*, *actual model*, *rationale* and *cost/usage evidence*. Avoid silent substitutions.

| Dimension | 0–1: lower risk | 2: moderate | 3: high risk |
|---|---|---|---|
| Scope | Isolated edit | Several files/one subsystem | Cross-system or new vertical slice |
| Ambiguity | Precisely specified | Some design choices | Novel UX or unresolved domain contract |
| State/data | Pure/local state | DB/API changes | Tenant isolation, auth, RLS, migration, concurrency |
| Integration | Unit-level | API + UI | Real-served multi-service flow |
| Reversibility | Trivial revert | Normal PR rollback | Data integrity or irreversible effects |
| Evidence complexity | Unit tests | Integration tests | Browser/AX/visual/security multi-locale |

Illustrative tiering: low total/risk -> economy; moderate -> standard; any severe security/data/complex-UX category -> strong. Do not use a bare sum alone to override high-risk red flags. An intentionally simple story involving authorization may deserve strong tier despite its small diff.

## 8.2 Model selection record

```yaml
milestone_id: M3
routing_policy_version: 1
risk:
  cross_system: 3
  security_isolation: 3
  ui_complexity: 2
  evidence_complexity: 3
requested_tier: strong
resolved_model: <authorized-codex-model-id-at-dispatch>
reason: "Guild-scoped persistent themes plus browser editor and RLS checks"
retry_policy:
  same_defect_limit: 2
  escalate_on_substantive_repeat: true
```

Actual tier/model mapping should live in a user-controlled configuration and be validated at dispatch. The planner recommends; the controller enforces budgets and policies. Sol should not be required to personally pick a model again after each minor failed test.

## 8.3 Escalation and demotion

- **Escalate** on repeated substantive acceptance defects, repeated premature completion, demonstrable context inability, or cross-layer debugging requiring architecture reasoning.
- **Do not escalate** on pending CI, transient rate limit, owned test server port conflict, malformed tool metadata or an unrelated external outage.
- After an escalation, give a fresh session a concise evidence package and the *unresolved defect*, not the entire historical transcript.
- Allow manual user override for one milestone or a whole feature; log the override.
- Evaluate demotion for reliably simple, repeated tasks only after data supports it.
- Limit waste with per-milestone token/call/time ceilings, but ceilings trigger **checkpoint/decision**, never fraudulent completion.

## 8.4 Reliability-adjusted model evaluation

Collect: first-pass milestone verification rate; first-pass feature QA approval; escaped defects; substantive repair rounds; total API calls/tokens by model; wall-clock latency; executor CPU/minutes; human interventions; cost to **verified merged acceptance**, not just to a green local unit test. Segment by task risk and size to avoid drawing conclusions from a few easy tickets. Do A/B comparisons only on meaningfully comparable tasks; where possible, use a replay sandbox for identical acceptance contracts.

Model choice should be a measured policy the pipeline can learn from, not a permanent subjective ranking.

# 9. Evidence architecture: a green result must mean something

The pipeline requires **evidence provenance**, not a paragraph stating that a command passed. Distinguish evidence **generated by a worker** from evidence **independently reproduced by the executor**. A worker-authored claim is informative, but the controller gates on executor and CI receipts.

## 9.1 Evidence envelope

Each verification record should contain at least:

```yaml
schema_version: 1
feature_id: participant-appearance
milestone_id: M2
contract_version: 3
contract_sha256: <digest>
source:
  repository: <canonical-repository-identifier>
  branch: feat/participant-appearance
  head_sha: <full-git-sha>
  dirty: false
execution:
  executor_id: local-acceptance-runner
  run_id: <uuid>
  started_at: <timestamp>
  finished_at: <timestamp>
  command_argv: ["pnpm", "test:acceptance", "--", "--tags", "@signup"]
  environment_class: isolated_postgres_real_served_browser
  fixture_namespace: <allocated-unique-schema>
  exit_code: 0
results:
  discovered: 9
  selected: 9
  passed: 9
  failed: 0
  undefined: 0
  pending: 0
  skipped: 0
  flaky_retries: 0
artifacts:
  cucumber_json_sha256: <digest>
  trace_sha256: <digest>
  screenshot_manifest_sha256: <digest>
provenance:
  actor: deterministic-executor
  verified: true
```

`command_argv`, canonical environment class, test count, artifact paths and SHA fields are **illustrative contract fields**. Implement actual schema validation, normalized paths, redaction of secrets and an append-only artifact index. Never let models invent an evidence ID and have the controller trust it without looking up the actual stored report.

## 9.2 Binding to the exact source and test versions

Evidence is valid only for a defined tuple, conceptually:

`(repository, full HEAD SHA, contract hash, test harness hash, fixture profile, runner config, result identity)`.

Source changes after passing tests invalidate impacted evidence. At final release, the **entire required verification set must apply to the final head**, not a mixture of different heads. Model sessions may have useful historical evidence on prior SHAs, but historical evidence cannot silently certify the final candidate.

Allow milestone progress to accumulate across intermediate commits, but always run the integrated required suite on the final candidate before QA/merge. Check generated artifacts for provenance; check SHA readback against actual Git; re-read CI and PR metadata immediately before merge.

## 9.3 CI status is not source QA

State machine requirements:

- `queued`, `waiting`, `in_progress` or provider `pending` -> `CI_PENDING`, wait with bounded backoff; **no QA review requested** and no QA budget debit.
- Required check `failure` -> `CI_FAILED`, capture job URL and failing step, classify cause, return to owned implementation or infra recovery.
- Required check `cancelled` -> `CI_CANCELLED`, determine superseded SHA or cancellation reason; do not treat as code failure.
- Required checks success **for exact current full SHA** -> `CI_SUCCESS`, eligible for final QA if all other preflight gates pass.
- No check found -> `CI_NOT_PUBLISHED`, not success. Detect missing PR, disabled workflow and wrong trigger explicitly.
- New push while checks are running -> old checks become **stale** relative to current head. Never merge because a predecessor head passed.

Use event/webhook completion when practical, with periodic readback as a recovery mechanism. Polling must be idempotent, rate-limit-aware, and should not create repeated LLM invocations.

## 9.4 Report completeness and anti-gaming checks

The executor must fail closed when:

- The command returned zero but zero scenarios were selected.
- Mandatory tags/features were filtered out or skipped.
- The report has undefined, pending, ambiguous or failed steps.
- The runner or assertion library was mocked in a nonapproved way.
- A test artifact named by the manifest is absent, corrupted or from another SHA.
- The browser fixture did not prove it contacted the **actual served application** and approved test backend.
- Only stale local evidence is available while current-head CI is missing.
- Required accessibility/visual artifact coverage has no corresponding measured result or reviewer.
- The acceptance contract or step implementation changed without expected review.

Static checks cannot prove semantic coverage. This is why periodic *negative controls* are required: deliberately break one representative invariant in a disposable test branch and verify the associated Gherkin scenario fails. Prefer targeted mutation tests for critical state or authorization rules. Never run destructive negative controls against live or shared production resources.

# 10. Reliable browser, database, and accessibility testing

## 10.1 Real served paths are part of the requirement

The participant card exposed a critical test-oracle trap: a React route may exist while the actual server responds with hard-coded HTML and shadows that route. Therefore the browser acceptance harness must launch the **compiled app and actual API/server path** in an isolated environment, hit the canonical public URL, and verify known served route markers, response type and intended UI behavior.

Do not certify production behavior using a standalone Vite preview when the server route or auth middleware differs. For the supplied ChasHack context, the existing `organizer-browser.mjs` / `participant-browser.mjs` patterns, synthetic sessions and native CDP are relevant reusable assets. A migration to Playwright should preserve their meaning and test-grade session fixtures. Synthetic OAuth proves application behavior under a simulated authorized session; it does **not** prove live Discord OAuth or delivery over real Discord transport.

## 10.2 Database and fixture discipline

For the referenced ChasHack examples, the approved disposable test endpoint was `postgresql://postgres@127.0.0.1:55432/chashack_test`. Treat this as **historical example configuration** until the real environment is verified at implementation time; do not hard-code the connection string into a general-purpose pipeline or infer it is safe in other repos.

A robust fixture manager should:

1. Validate the DB allowlist (`*_test` / approved isolated equivalent), active database name, service identity and fixture namespace before any write or destructive operation.
2. Allocate unique per-run schema/tenant fixtures; reject attempts to reset the entire shared database.
3. Seed two tenants where RLS, membership or private data matters.
4. Use realistic cross-boundary calls to prove auth and public/private DTO separation; avoid direct fixture shortcuts in the assertion phase.
5. Capture deterministic IDs and timestamps, or controlled clocks, where reproducibility matters.
6. Roll back or clean **only resources allocated by that run**, including port-owned child processes.
7. Produce an explicit fixture and environment receipt without revealing sensitive values.
8. Guard against running test commands against production or a default inherited `DATABASE_URL`.

Test startup and teardown under forced crashes as well as normal completion. An owned orphaned server should be detected via process identity/cwd/start record and cleaned narrowly; an unknown listener must not be killed to make tests green.

## 10.3 Visual and accessibility assurance

Gherkin can assert concrete layout and interaction properties:

- Desktop 1440 and mobile 390 actual viewport and `innerWidth`/geometry proof.
- No horizontal overflow, clipping, broken images causing unusable controls, inaccessible error focus or unreachable fields.
- Language variants (`en`, `sv`), keyboard-only paths, screen-reader-relevant names/roles, reduced-motion behavior and loading/saving/success/error states.
- DOM/AX structure, focus movement and persistent value behavior after a failed save.
- Snapshot comparisons for intentionally stable UI surfaces, with carefully reviewed baseline changes.

These are valuable, but **screenshots cannot alone establish usability or design quality**, and automated accessibility tools do not cover all WCAG requirements. For high-impact UI (such as a user-rejected signup redesign), require genuine independent visual/UX review of actual rendered desktop and mobile journeys, not a claim that a screenshot folder exists.

A good visual reviewer should judge hierarchy, information clarity, spacing/rhythm, typography, contrast, motion, loading/error states, brand continuity and whether the page feels coherent in the real application. It should also verify the pre-existing product decisions (one scrolling form, event details alongside on desktop, HTTPS URL media) rather than inventing a new concept. **Nontrivial aesthetic judgment is the reason a bounded QA gate remains useful even with complete Gherkin.**

Treat baseline updates as a privileged change: compare before/after, describe intentional visual changes, and reject blind acceptance of every new screenshot after a failure.

## 10.4 Failure injection and concurrency

Acceptance suites need deterministic fault injection for:

- First save fails, retry succeeds, entered values persist.
- Membership revoked between page load and submit.
- A stale control races with a successful action; request is no longer actionable.
- Two actors concurrently attempt the last team slot.
- Image URL returns 404, hangs or fails decoding; no server-side fetch of arbitrary URLs.
- Tenant A tries to see or mutate tenant B's saved theme.
- Same webhook/event or test-controller message delivered twice.
- Process exits between source commit, evidence upload and state transition.

Mark genuine nondeterministic network/external dependencies as such and isolate them. Avoid blanket retries that conceal flaky tests. Retrying a scenario may help diagnose a transient failure, but a required flaky scenario should not automatically be counted as solidly green without an explicit quarantine policy.

# 11. Code quality, security, and non-behavioral requirements

Not every important property should be forced into a Gherkin step. The pipeline should run and gate these separate assurance classes:

**Architecture/code health:** maintainable modules, routes that are genuinely thin, clear ownership of state, no massive duplication or speculative new framework, no inaccessible giant components, no needless global CSS drift. Require source review for areas that cannot be reliably checked mechanically; include static size/complexity signals as advisory triggers, not universal magic limits.

**Type/build/integration:** frozen install, typecheck, production build, existing unit/integration/smoke suite and package/security checks as appropriate. Never let an acceptance-only run replace repository standard gates.

**Security:** tenant isolation, protected APIs, RLS, membership and private-answer contracts, escaping/metadata hygiene, sanitized logs, no arbitrary server-side remote image fetching, no arbitrary HTML/CSS injection, safe event-link construction, no secret exposure, least-privileged test accounts. Security-sensitive code requires strong model tier and independent review even when Gherkin passes.

**Behavioral integrity:** preserving published form versions, answers, matching data and cosmetic-vs-structural distinction, idempotent callbacks, concurrency safety, and backward compatibility. Represent with executable DB/integration tests and Gherkin where meaningful.

**Operational constraints:** do not change protected workflow instructions, production database, deploy targets, user accounts or runtime/profile/model settings merely to pass a feature. Contract changes and policy exceptions require separate explicit authorization.

An automated gate can inspect many of these, but a mature system explicitly records what it **could not test**. “Axe unavailable” becomes `NOT_MEASURED` with an appropriate review decision, never a fabricated pass.

# 12. Independent QA and the new release model

## 12.1 Remove ceremonial Sol merge; keep meaningful final review

The proposed final release owner is a **deterministic controller**, not Sol. After integrated acceptance, current-head CI and independent QA approval, the controller performs the authorized, branch-protection-compliant merge and verifies landing. Sol should be invoked only for true exceptions: ambiguous requirements, failed architecture choices, contentious review outcomes, policy changes or repeated substantive defects that require re-planning.

The important nuance: **Gherkin should not be the only release oracle for complex features**. The planner might omit a requirement; a test implementation may be weak; UX can fail despite behavioral correctness; new security or data-integrity risks can be introduced outside the written scenarios. Preserve independent QA as a policy gate for at least high-risk and UI-heavy features. After proven maturity, allow a narrowly defined low-risk class to auto-merge with all deterministic checks but no model QA, subject to owner approval and tracked escaped-defect data.

## 12.2 Review only when the candidate is reviewable

Pre-QA admission must verify:

- Approved versioned contract exists; all mandatory scenarios and non-BDD gates accounted for.
- All milestones are independently verified; integrated suite on final head is green.
- PR exists, has correct target/metadata, and its current full SHA matches local candidate.
- Required CI checks for that exact SHA are all `SUCCESS`, with no pending, missing or stale required check.
- Required screenshots/traces/AX/browser fixtures are genuine and available.
- Security/resource/environment guards are satisfied.
- No unresolved known acceptance gap is hidden in a handoff summary.
- QA reviewer is independent of implementation and hasn't already exhausted a *legitimate* source-review policy.

This single gate would have blocked the participant appearance handoff **before** wasting a QA call on an obviously incomplete PR.

## 12.3 QA verdict categories

Use distinct outcomes:

- `APPROVE`: reviewed exact candidate; required source, test, product and risk evidence satisfactory.
- `SOURCE_CHANGES_REQUESTED`: authenticated, actionable defects with affected requirement(s), code evidence and severity.
- `TEST_DEFECT`: tests are missing, vacuous, misleading or unverifiable; worker/test author must repair the oracle.
- `INCONCLUSIVE`: reviewer lacks an external prerequisite or evidence; no source-repair debit.
- `ADMINISTRATIVE_HOLD`: CI pending, missing PR, stale SHA, tool error; do not perform or count substantive QA yet.

Persist actual reviewer identity, native run ID, full reviewed SHA, receipt/comment ID, exact URL and verified readback of the content. A heading such as `## QA review — APPROVE` is a *format requirement*, not independent proof. The controller must fetch the posted comment/review from the provider and validate identity, SHA and content. A worker cannot forge the reviewer role by writing that heading.

## 12.4 Bounded repair and targeted reverification

A legitimate source defect leads to a bounded repair cycle on the **same card/contract**:

1. QA identifies precisely failed scenario(s), violated non-BDD requirement(s), paths, and minimal reproducer.
2. Controller classifies the issue and chooses same or escalated model tier.
3. Fresh worker session repairs only the implicated scope, while preserving unrelated functionality.
4. Executor runs targeted original tests, affected regressions and any necessary integrated checks.
5. PR updates; exact-head required CI completes successfully.
6. The **same independent QA reviewer when appropriate** verifies repairs and interaction with original findings; no redundant broad review tournament.
7. If still materially defective after allowed cycles, escalate to operator/architectural re-plan with preserved history; do not forge approval or silently reset counters.

If a second source defect is found in a materially new area, policy must provide a sane escalation path rather than declaring an impossible state. Bounded does not mean “there is no legal transition left.”

## 12.5 Merge race safety

The controller should perform a final read-only revalidation immediately before merge:

```text
assert PR OPEN and expected base branch
assert PR current HEAD == reviewed full SHA == CI verified full SHA
assert contract hash unchanged and all required artifacts valid
assert branch protection and approvals satisfied
assert no conflicted/dirty/superseded integration state
request provider-authorized merge with expected head guard if supported
verify PR MERGED and commit/content landed on expected target branch
record landing SHA + merge method + original reviewed head
```

If rebase/merge changes the commit object or introduces materially different integrated content, rerun policy-required verification against the exact **merge candidate** or use a protected merge-queue mechanism that tests the merge result. Do not claim that tests of an old feature branch prove a different integration tree. Respect native planner/host workflow constraints during migration; do not give an autonomous worker bypass authority just because the new design eventually permits controller-driven merge.

# 13. Suggested repository layout and configuration

The exact path and package naming must be adjusted after inspecting the real repository. This is a **logical example**, not an instruction to overwrite existing project structure blindly.

```text
.pipeline/
  policy.yaml                   # model tiers, risk thresholds, review/merge policy
  schemas/                      # contracts, evidence, events, transition inputs
  controller/                   # leases, state machine, idempotent handlers
  adapters/                     # Hermes/Kanban, GitHub/CI, test runner, DB/browser
  release/                      # immutable preflight + final merge guard
  fixtures/                     # isolation, seeded sessions, resource cleanup
  tests/                        # controller fault-injection and lifecycle tests

features/
  participant/
    public-event.feature
    signup.feature
    appearance-theme.feature
  support/
    world.ts                    # per-scenario state and fixtures
    hooks.ts
    steps/                      # tested, reviewable step bindings

contracts/
  participant-appearance.yaml   # normalized mandatory requirement ledger
  milestones/
    participant-appearance.yaml

artifacts/                       # preferably external/ignored, indexed by digest
  <feature>/<head>/<run>/
    cucumber.json
    traces/
    screenshots/
    verification-receipt.json
```

Be conscious that Cucumber feature files are long-lived product contracts and may belong next to the corresponding app/package rather than under a monorepo root. The controller must support per-package configuration and avoid global name collisions.

## 13.1 Project policy example

```yaml
version: 1
acceptance:
  framework: cucumber-js
  fail_on_undefined: true
  fail_on_pending: true
  fail_on_skipped_required: true
  fail_on_empty_selection: true
  require_clean_execution: true
  negative_control_required_for: [security, data-integrity]

milestones:
  session_mode: fresh-per-milestone
  max_parallel_writers_per_worktree: 1
  runtime_seconds: 1800
  resume_on_timeout: true
  require_independent_verification: true

review:
  require_independent_qa_for: [ui, security, data-integrity, high-risk]
  substantive_reviews_before_escalation: 2
  pending_ci_consumes_review_budget: false
  schema_errors_consume_review_budget: false
  worker_protocol_errors_consume_review_budget: false

release:
  current_head_required: true
  require_branch_protection: true
  permit_controller_merge: true
  verify_landing: true

models:
  resolution: local-allowlist
  planner_tier: strong
  escalation_on_repeat_source_failure: true
  escalate_on_ci_pending: false
```

Validate configuration with a strict schema and a meaningful dry-run. A repository may override policy **only within centrally allowed boundaries**; a feature branch cannot edit its own gate settings and thereby approve itself. Changing policy should be handled by a separate protected workflow with independent approval.

# 14. Native Hermes/Kanban integration plan

Before writing an orchestration replacement, Sol must **read the actual native contracts**. The conversation contains native-looking calls and status names, but does not provide complete method schemas. Do not guess fields, tool names, or permissions. Implement an adapter after examining the installed APIs, CLI, schema validators, event logs and lifecycle implementations.

## 14.1 Adapter inventory

Inventory and document:

- How features/cards, child runs, worktrees, branch ownership, status transitions, comments and review requests are represented.
- Whether a worker can currently checkpoint versus `kanban_complete`, `kanban_block` and `kanban_request_review` and what their terminal semantics are.
- What `max1800s` means (hard kill, cooperative cancellation, continuation, tool-call context) and how a controller learns about it.
- How model override, profile, tool permissions and quota/cost data are passed to a worker.
- Whether review verdicts and budgets are derived from native status transitions or dedicated review records.
- Where current PR metadata, QA receipts, exact-head checks and CI waiting are validated.
- Which workflow files are protected, and how owner approval is required to change them.
- Whether the hosting environment can run a durable controller/worker queue and authorized merge adapter.

Produce a current-to-target mapping. Preserve active cards and historical run records; do not mutate counters or rewrite history merely to make the new engine fit.

## 14.2 Compatibility shim

During rollout, native tool calls should become **requests to controller transitions**. Example conceptual mapping:

- Worker `kanban_complete` during a milestone -> `REQUEST_MILESTONE_VERIFICATION`, not feature complete.
- Worker `kanban_request_review` -> controller first checks `QA_READY`, otherwise returns structured hold (`CI_PENDING`, `MISSING_SCENARIOS`, `NO_PR`, etc.) without creating a QA event.
- Worker `kanban_block` -> `BLOCKED_EXTERNAL` only if an actual external prerequisite is demonstrated; incomplete work under runtime budget becomes checkpoint/retry, not block.
- QA `changes_requested` -> classify substantive defect versus administrative hold; only substantive verdicts consume the review budget.
- Planner final `kanban_complete(deliver=true)` -> initially preserved as backward-compatible gate; only retire/replace it after the deterministic release controller is independently proven and enabled by owner.

This mapping is **conceptual** and must be tested against actual native method signatures. Do not fake successful terminal calls to satisfy a protocol; implement the right transition API or an approved shim that can represent “resume later.”

## 14.3 Atomic boundary and lease rules

Every worker run owns a lease for exactly one milestone, branch/worktree and allowed surface. The controller rejects stale lease writes, simultaneous same-worktree writers and duplicate terminal actions. Use atomic state updates plus an outbox/job mechanism when publishing to GitHub or other external providers, because DB commit and remote API calls are not one transaction. Retry idempotently after uncertain network results, read remote state, and reconcile without duplicating PR comments or merges.

On a model crash or tool timeout, the lease expires; recovery verifies worktree/git status and artifacts, then either restarts the milestone or raises a narrowly classified issue. Never discard uncommitted candidate changes casually. Never wipe a protected worktree to “start clean.”

# 15. Threat model and adversarial behavior

This pipeline executes tools and code, reads potentially untrusted repository content, and may eventually merge software. Treat it as a privileged system.

## 15.1 Threats to defend against

| Threat | Failure mode | Mitigation |
|---|---|---|
| Worker optimizes for green test | Weakens acceptance or step assertions | Planner-owned contract, step diff gate, independent QA, negative controls |
| Prompt injection in repo/test output | Model follows unauthorized instructions | Separate untrusted code/output from policy; tool allowlists; immutable task policy |
| Malicious PR changes pipeline config | Worker disables checks | Protected policy repository/path; compare to trusted base |
| Leaked secrets in traces/reports | Test logs expose session/database credentials | Redaction at source and artifact ingestion; least-privileged fixtures |
| Cross-tenant fixture collision | Tests read/write other tenant or shared DB | Explicit allowlist, unique schemas, RLS tests, teardown ownership |
| Stale CI or review receipt | Wrong SHA merged | Exact-head guard, fetched provider receipts, merge queue/verify landing |
| Forged independent approval | Worker writes matching approval format | Authenticated reviewer identity, provider readback, role separation |
| Duplicate events or retry storms | Budget corruption/double merge | Idempotency keys, leases, monotonic revisions, rate limits |
| Model quota/rate limit | Endless retry/partial delivery | Budget-aware scheduler, checkpoint, model fallback under policy |
| External API/Discord false evidence | Synthetic harness labeled “live” | Environment classification and explicit evidence scope |
| Agent edits forbidden worktree | Contamination and integration breakage | Per-lease path ownership, allowlists, access controls and pre-commit checks |

## 15.2 Safety invariants for integration

- No production data or deploy action is introduced merely because it appears in a scenario.
- No blanket process killing, database reset or credential rotation as a test convenience.
- No arbitrary network fetch from user-controlled media fields on the server.
- No user-visible merge or PR actions without configured authorization and policy verification.
- No silent bypass of branch-protection, QA receipt identity or blocked dependency rules.
- No “everything passed” claim when a gate is not measured, optional or unavailable.

# 16. Pipeline test strategy: test the system that tests the product

This redesign deserves its own **deterministic, adversarial integration test suite**. Do not declare success based solely on one new feature card eventually merging. The pipeline must survive the exact classes of failures already observed, without a model inventing excuses or a human manually resetting counters.

## 16.1 State-machine and adapter unit tests

Test every transition from every relevant state, including invalid transitions. For each invariant, supply a negative test. At minimum:

- Feature cannot advance when milestone acceptance is incomplete.
- Worker `rc=0` without a terminal tool call records recoverable protocol error, not completion.
- Pending CI never causes `changes_requested` or a QA budget increment.
- CI completion on stale head is not sufficient.
- Missing PR yields structured `NO_PR` hold.
- Schema error lists exact missing/wrong field and is retryable when appropriate.
- Duplicate terminal request and repeated webhook are idempotent.
- Concurrent worker lease attempt on one worktree is rejected.
- Stale worker cannot overwrite later milestone state.
- Repair after genuine source QA remains legally representable despite earlier administrative holds.
- Source edit after QA approval invalidates relevant approval/evidence.
- Merge command cannot run without exact-head required checks, independent QA if policy requires it, and branch protection.
- Controller verifies landing rather than stopping at remote merge-request acknowledgement.

## 16.2 Fault-injection matrix

| Injection | Expected controller behavior |
|---|---|
| CI remains pending for 30 minutes | Wait/backoff without QA attempt or model spin |
| CI succeeds just after worker timeout | Readback picks it up; one eligibility transition |
| PR head changes between CI and merge | Block; re-run/re-review as policy requires |
| QA tool returns malformed metadata error | Precise validation failure; preserve budget and candidate |
| Worker crashes after commit but before terminal receipt | Recover SHA/worktree; resume verification without losing work |
| Worker stops after public-page subset | Record incomplete M2; theme milestones remain pending |
| Cucumber suite selects zero tests | Fail closed even with exit code zero |
| Step definition is a no-op | Negative-control/test-quality gate catches it |
| Contract file is edited by implementation worker | Reject or require approved contract change/rebaseline |
| Browser only tested Vite while server shadows route | Served-route assertion fails |
| Test suite silently skips a tenant-negative case | Required scenario coverage gate fails |
| Same review comment webhook delivered twice | One review record and one budget effect |
| Source repair remains outstanding after quota cap | Escalate without fake approval or dead-end transition |
| Shared test port occupied by unknown process | Do not kill; classify external/environment issue |
| Test DB points to production-like target | Hard stop before write |
| Screenshot artifact hash mismatches report | Fail provenance gate |

## 16.3 End-to-end replay fixtures

Build a set of small disposable repositories/services that simulate:

1. **Partial UI delivery:** public route improved but no theme storage/editor. Worker requests final QA. Expect deterministic refusal and continued scheduling.
2. **CI-only timing case:** QA would have run while CI pending. Expect no source QA attempt; after CI success, exactly one real review.
3. **Substantive DM regression:** stale controls left actionable and missing multi-tenant tests. Expect a real QA defect, bounded repair and successful targeted re-review.
4. **Bad step definition:** scenario always passes despite missing persistent behavior. Expect negative-control/test review rejection.
5. **Scope change:** user edits a requirement after milestone verification. Expect new contract version and precise invalidation of affected evidence.
6. **Stale merge race:** green CI on head A, branch updates to B. Expect merge refusal until B is verified.
7. **Run timeout/crash:** worker hits 1,800 seconds and leaves valid partial code. Expect checkpoint, same-milestone fresh session and no QA attempt.
8. **External hold:** rate limit or missing external provider; expect pause/retry policy rather than fabricated source changes.
9. **Resource cleanup:** browser/server leaves owned child process after interruption; expect cleanup of only its own process and intact shared fixtures.
10. **Visual false-positive:** DOM checks pass while page remains visually unacceptable; high-risk UX review blocks approval.

## 16.4 Performance, reliability and recovery testing

Use repeated controller dry-runs and fault injections, not expensive full LLM coding sessions, to prove orchestration behavior. Require proof that leases recover, events are idempotent, CI waits do not call models repeatedly, and no protected resources are mutated in a dry run. Measure time-to-recovery, event duplication, orphan processes, stale status rates and merge race outcomes.

Then run real end-to-end trials on **representative disposable product cards**. Do not test by modifying an active blocked DM worktree or production project at risk. Use a pilot branch or dedicated fixture environment; independently inspect outcomes.

# 17. Implementation program and acceptance gates

The user is open to a substantial rewrite. Treat this as a staged engineering program with meaningful architecture and fault-injection testing, **not** a rushed MVP. Staging controls risk and provides checkpoints; it does not authorize skipping any major objective.

## Phase 0 — Discovery, invariants and architecture record

**Deliverables:** inventory of native Hermes/Kanban APIs and currently protected flows; existing CI/QA event schema map; state machine diagram and transition table; authoritative requirement ledger; threat model; test infrastructure inventory; architecture decision records for runner, evidence and persistence.

**Gate:** owners can explain exactly how the two user-reported failures currently arise and can identify every new transition needed to prevent them. No production behavior changes yet.

## Phase 1 — Executable BDD foundation

**Deliverables:** install/pin Cucumber.js or selected single BDD runner; TypeScript steps, hooks, fixture world; report parser; strict test selection; isolated PostgreSQL/browser integration; feature-file template and quality rules; RED-baseline procedure; acceptance contract schemas; representative real-served scenarios.

**Gate:** genuine scenario failures distinguish missing behavior from undefined steps; reports contain selected/pass/fail/skipped counts and SHA/contract hash; negative-control mutations fail; tests run in the approved isolated backend fixture; existing suites remain intact.

## Phase 2 — Durable orchestration and milestone sessions

**Deliverables:** event journal/state machine, schema validators, leases, optimistic revisions, idempotency, milestone graph, session package builder, checkpoint/resume protocol, clean environment ownership, verifier adapter and simulator.

**Gate:** worker exit/crash/time limit cannot complete the feature; same-worktree double writers rejected; partial implementation produces continued milestone work; deterministic test suite proves transitions under faults.

## Phase 3 — QA accounting, CI and release governor

**Deliverables:** exact-head CI watcher; PR admission gate; meaningful QA verdict schema; separate review/source repair/admin counters; authenticated receipt readback; targeted repair flow; merge guard/landing verification; outbox reconciliation; protected-branch policy checks.

**Gate:** replay the PR #40 CI-only/review-budget failure without deadlock; replay the participant-appearance no-PR/no-theme case without premature QA; stale-head merges fail; genuine QA remains independent and bounded.

## Phase 4 — Risk-aware model routing and cost controls

**Deliverables:** routing rubric/configuration, authorized model resolver, requested-vs-actual model audit, task-risk estimation, escalation/demotion logic, quota/time/token ceiling handling, model performance telemetry and manual override.

**Gate:** routing is explainable and deterministic; no provider switch without authorization; infrastructure waits do not trigger costly model escalation; user can keep Codex-only configuration and later test another worker model on comparable cards.

## Phase 5 — Integrated pilot, shadow comparison and cutover

**Deliverables:** production-like but disposable pilot cards, side-by-side replay against current workflow, incident/runbook, operator dashboards, migration/backfill plan, shadow-mode guardrails and controlled rollout switch.

**Gate:** pilot demonstrates fewer premature QA requests, no false QA-budget consumption, end-to-end acceptance with genuine browser/DB evidence, review/merge SHA consistency, acceptable resource usage and no new regressions in security or developer experience. Do not replace old pipeline until the rollback path has itself been tested.

## Phase 6 — Hardening and continuous evaluation

**Deliverables:** concurrency and failure chaos suite, report and trace retention policy, flake management, post-merge escaped-defect tracking, benchmark dataset for model routing, documentation for user overrides and requirement amendments.

**Gate:** the controller handles prolonged CI waits, duplicate events, partial worker runs and source changes under real-world repeated conditions. A maintainer can recover any feature without rewriting opaque statuses or inventing QA receipts.

# 18. Program-level Definition of Done

The redesign is **not done** merely because Cucumber runs or a test feature merges. All requirements below must be met and evidenced:

## Architecture and lifecycle

- [ ] Written, reviewed transition model with enforceable invariants and an append-only event/evidence audit trail.
- [ ] One feature card/branch supports multiple durable verified milestones and bounded fresh worker sessions.
- [ ] Worker timeout/crash/clean exit without protocol termination safely resumes same milestone and preserves candidate work.
- [ ] No simultaneous same-worktree writers; stale leases and duplicate events are harmless.
- [ ] Source, QA, CI, tool failures and external blocks have distinct representations and accounting.

## Acceptance testing

- [ ] Real executable Gherkin suite with strict `undefined/pending/skipped/zero-selected` handling.
- [ ] Independent, reviewable step definitions with reliable RED baseline or negative controls.
- [ ] Real served browser and DB integration evidence, including tenancy, failures and persistence; synthetic sessions clearly labeled.
- [ ] Complete requirement coverage ledger accounting for BDD and non-BDD gates.
- [ ] Tests cannot be made green by silently weakening planner-owned acceptance without an approved contract change.

## Delivery and security

- [ ] Exact-head PR/CI admission and merge checks; stale SHA rejected; landing verified.
- [ ] Genuine independent QA and authenticated readback for required risk classes.
- [ ] Pending CI, tool-schema error and infra wait do not consume source QA/repair budgets.
- [ ] Visual/accessibility/code-quality/security obligations have explicit gates or accountable reviewers.
- [ ] Protected files, test DB isolation, process cleanup and branch permissions enforced by code.

## Model and operations

- [ ] Planner-selected milestone model tiers with recorded rationale, allowed-model resolution and user overrides.
- [ ] Escalation based on substantive failure, not mere waiting or quota timing.
- [ ] Per-feature and per-model measures of cost, calls, retries, human intervention and verified completion quality.
- [ ] Shadow-mode/pilot, rollback and disaster recovery tested.
- [ ] Documentation and runbooks adequate for operator maintenance without oral lore.

## Reproduction of historical failures

- [ ] Participant-appearance partial/no-PR/theme-missing simulation is blocked before final QA and automatically continues correct milestones.
- [ ] PR #40 pending-CI simulation does not debit QA and eventually enables the real review.
- [ ] Genuine source defects trigger one bounded repair and targeted re-verification without accounting deadlock.
- [ ] Fake-green BDD test and stale-head merge are both detected.

**A checkbox requires stored, reproduced evidence.** No unconditional “all complete” generated summary is acceptable.

# 19. Success metrics, targets and observability

Initial targets should be baselined from actual runs before imposing numeric SLOs. Suggested metrics and proposed directional thresholds:

| Metric | Definition | Proposed evaluation |
|---|---|---|
| **Premature QA request rate** | QA requests blocked for missing required feature/CI evidence | Target approximately zero after preflight enforcement |
| **False QA budget charges** | Administrative events counted as substantive review/repair | Strict target zero |
| **First-pass feature QA acceptance** | Genuine final reviews approved without source repair | Track upward trend, stratified by risk |
| **Milestone verified-per-run** | Milestones independently verified / worker invocations | Improve without encouraging milestone gaming |
| **Cost per landed accepted feature** | Model + executor + CI costs divided by verified delivered capabilities | Primary economic outcome |
| **Human interventions per feature** | Operator action needed beyond initial requirements/approvals | Reduce, especially for CI timing and schema errors |
| **Escaped defects** | Real issues found after landing, by severity and requirement class | Do not trade lower cost for more escapes |
| **BDD false-green detection** | Negative controls/mutation tests that correctly fail | Target high detection in sampled critical rules |
| **Context reuse overhead** | Prompt tokens/calls per milestone and per post-review repair | Compare baseline vs fresh-session architecture |
| **Recovery latency** | Worker/CI/controller interruption until resumed valid state | Bound and monitor |
| **Flake rate** | Unstable scenario outcomes without source change | Distinguish infrastructure from product regressions |

Build dashboards to answer: “What is preventing this feature from merging **right now**?” and “Which requirement/verification is still missing?” Display precise current head, contract version, milestone statuses, CI state, QA verdict, review counts, current owner/lease, next safe action, and cost-to-date. Avoid statuses like “blocked” without machine-readable cause.

# 20. Operational runbooks and exception policy

## Worker declares completion early

Controller compares actual milestone acceptance against frozen contract; missing cases -> `MILESTONE_INCOMPLETE` with exact missing list. Same milestone continues or is escalated. No final QA invocation; no need for Sol to rewrite 2,000 words.

## CI pending at exact head

Record run URL/SHA and await completion with bounded polling. No worker repair, no QA budget charge. If timeout exceeded, classify external/infra issue and retry/read back according to policy. “Pending” is never `changes_requested`.

## CI passed but PR HEAD moved

Mark old receipts stale. Re-run required checks against new full head. Any applicable QA approval is invalidated until new head is reviewed or policy permits narrowly scoped re-verification.

## QA finds missing behaviors or weak tests

Separate `SOURCE_DEFECT` from `TEST_DEFECT`. Fix the affected milestone and oracle; preserve contract; rerun targeted plus impacted suites; use independent targeted QA when policy requires it. Do not erase prior review history.

## Tool rejects a terminal/review call

Return structured validation errors. Controller stores rejected transition as administrative event and lets the actor resubmit corrected metadata. Do not count as a review or source repair. Escalate only if the tool is genuinely incompatible with the declared schema.

## Worker exits unexpectedly

Expire/fence lease; inspect owned process/worktree/HEAD; preserve any candidate changes and evidence; clean only owned fixtures; produce fresh session package from source of truth. `rc=0` without a required call is still a protocol error, **not** proof of source failure or feature completion.

## Visual quality rejected despite BDD green

Treat as genuine product/design acceptance defect. Capture annotated screenshots and concrete principles, amend explicit visual-review criteria if the original contract was under-specified, and use focused repair. Do not weaken visual QA simply to achieve a deterministic merge.

## Repeated substantive source failures

Escalate model tier or bring Sol back for architectural diagnosis. If bounded repair policy is exhausted, enter `NEEDS_POLICY_DECISION` with transparent evidence. The feature stays unmerged but is not stranded in an irrecoverable state. Operator can authorize a documented additional cycle or new contract version.

# 21. Decisions to resolve during implementation

These are genuine engineering decisions; Sol should investigate and record a recommendation using the current environment. They are **not** an invitation to reopen the user's already-settled product choices.

1. **Runner:** Cucumber.js with current native CDP fixture or Cucumber.js + Playwright driver? Prototype representative signup and DB scenarios with both if necessary; select one canonical runner for BDD, preserve Vitest for unit tests.
2. **Acceptance-author independence:** separate agent/session versus protected test-boundary ownership with independent QA for each risk tier.
3. **Persistence:** reuse Hermes/Kanban native store or add a dedicated controller journal; ensure transactional updates and audit retention.
4. **Milestone integration:** strictly sequential same-worktree initially versus isolated parallel branches for selected tasks; document conflict policy.
5. **Exact-head integration:** direct verified head plus branch protection, provider merge queue or tested merge-result SHA; satisfy repository-specific CI semantics.
6. **Low-risk QA bypass:** disabled by default; define measurable, owner-approved eligibility criteria before considering it.
7. **Model availability/quota:** discover current authorized Codex models and concrete provider usage semantics; preserve user budget; no speculative model pricing in policy.
8. **Evidence retention and privacy:** where traces/screenshots/review comments are stored, who may view them, redaction, lifecycle and storage limits.
9. **Policy ownership:** protected central config and explicit exception approval so feature branches cannot disable their own gates.
10. **Legacy migration:** how active cards and already-counted reviews map into the new state machine without rewriting or fabricating history.

Document each as an architecture decision record with considered alternatives, a concrete choice, rationale, test evidence and a reversal procedure.

# 22. Direct execution brief for GPT-6.1 Sol

> **Role:** You are the technical planner/architect for a serious Hermes development pipeline redesign. Treat this RFC as design intent and acceptance guidance, not as proof of current source-code structure. Inspect and verify the installed Hermes tools, Kanban lifecycle, runner, CI integration, review validator and repository constraints before coding. Preserve current protected rules and active feature work until an authorized migration is ready.
>
> **Objective:** Deliver a fault-tolerant, auditable, efficient pipeline where planner-approved executable Gherkin is the product acceptance contract, fresh sessions implement durable milestones, model tiers are assigned according to risk, and verified evidence—not worker prose—controls QA and merge eligibility.
>
> **Do not ship a shallow approximation.** You must include schema-backed state transitions, full lifecycle accounting, protected test-oracle ownership, real served/browser/DB fixtures, exact-head provenance, adversarial failure testing, independent QA where needed, merge race safety, controlled rollout and rollback. The historical participant-appearance and PR #40 failures are required regression simulations.
>
> **Initial action:** Produce a source-grounded architecture inventory and a gap analysis mapping existing Hermes/Kanban constructs to this proposal. Identify protected workflow boundaries and required owner approvals. Then create an executable implementation plan with coherent milestones, acceptance tests, risk-aware worker assignments, migration strategy and explicit evidence for each gate. Do not alter production data, active feature cards, protected instructions or merge permissions without authorization.
>
> **Implementation ownership:** Use one controller owner and bounded milestone workers; use independent acceptance-author and QA ownership as risk dictates. Freeze contract semantics and apply change control to revisions. Controller—not model assertion—records verification and advances states. Stop and seek a specific owner decision for genuine policy ambiguity, not for CI waiting or self-inflicted schema errors.
>
> **Required demonstrations:** (1) Incomplete public-page work cannot claim whole feature acceptance; (2) CI-pending review never consumes review budget; (3) worker exit without terminal call resumes; (4) legitimate source QA findings can be repaired/reverified without accounting deadlock; (5) fake-green/undefined/skipped Gherkin steps cannot pass; (6) real served route vs isolated preview distinction is tested; (7) stale SHA cannot merge; (8) visual inadequacy can block a BDD-green high-risk UI; (9) model routing works with Codex-only initially; (10) all evidence is genuine, current and reproducible.
>
> **Definition of delivery:** The program-level Definition of Done in Section 18 is satisfied with executed evidence; end-to-end pilot and fault injection pass; migration and rollback are rehearsed; owner has approved any policy/merge-authorization changes. Do not claim success merely because library installation, generated `.feature` files or a happy-path demo works.

---

# Appendix A — Compact transition guard pseudocode

The following is illustrative design logic; adapt to actual tool signatures and a tested schema:

```ts
function canRequestFinalQA(feature: FeatureState, head: string): Decision {
  if (!feature.contract.approved) return deny('CONTRACT_NOT_APPROVED');
  if (!feature.milestones.every(m => m.status === 'VERIFIED'))
    return deny('MILESTONES_INCOMPLETE');
  if (!feature.acceptance.matches(head, feature.contract.hash))
    return deny('ACCEPTANCE_STALE_OR_INCOMPLETE'); // g0:allow:secrets docs/pipeline-v2/program.md public rejection enum, not a credential
  if (!feature.pr || feature.pr.headSha !== head)
    return deny('PR_MISSING_OR_HEAD_MISMATCH'); // g0:allow:secrets docs/pipeline-v2/program.md public rejection enum, not a credential
  if (!feature.ci.requiredChecksEverySuccessAt(head))
    return hold('CI_PENDING_FAILED_OR_MISSING'); // g0:allow:secrets docs/pipeline-v2/program.md public rejection enum, not a credential
  if (!feature.evidence.requiredArtifactsValidAt(head))
    return deny('EVIDENCE_INCOMPLETE');
  return allow();
}

function applyReviewEvent(state: State, event: ReviewEvent): State {
  if (event.kind === 'CI_PENDING' || event.kind === 'ADMIN_HOLD')
    return { ...state, hold: event.kind }; // no review-budget debit
  if (!event.authenticatedIndependentReviewer)
    throw new PermissionError('REVIEWER_NOT_INDEPENDENT');
  if (event.reviewedHead !== state.currentHead)
    throw new StaleEvidenceError('REVIEWED_HEAD_MISMATCH'); // g0:allow:secrets docs/pipeline-v2/program.md public rejection enum, not a credential
  if (event.kind === 'SOURCE_CHANGES_REQUESTED') // g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    return incrementSubstantiveReviewAndOpenRepair(state, event);
  if (event.kind === 'APPROVE')
    return recordApproval(state, event);
  return recordInconclusiveWithoutBudgetDebit(state, event);
}
```

The real implementation must handle TOCTOU races, transactionality, complete provider check suites, authenticated reviewer identity, artifact integrity, branch protection and merge-queue semantics. This excerpt is **not** production-ready code.

# Appendix B — Acceptance scenario authoring checklist

Before freezing a feature contract, its planner/reviewer answers:

- Who is the actor and what permissions, membership and tenant context must be true?
- What user-visible or persisted state change proves success?
- What are the minimum denied, stale, failed and retry paths?
- Which state must remain **unchanged** (privacy, version, existing answers, matching, unrelated tenants)?
- Is the test boundary real enough to exercise the served product rather than a disconnected component?
- What UI states must exist (loading, empty, error, success) and what accessibility properties matter?
- Are mobile/desktop and supported languages relevant? If so, how is viewport and locale verified?
- Does any requirement call for independent visual/code/security judgment that Gherkin cannot objectively settle?
- What fixtures create state safely and which assertions use separate privileges?
- Would a deliberate omission/bug make the scenario fail? What negative control proves this?
- Which part belongs to a milestone; what evidence closes that milestone?
- Can the scenario be maintained as the implementation evolves without becoming a brittle step-by-step script?

# Appendix C — Annotated evidence cases from supplied conversation

**Participant-appearance example:** card demanded real served public UI, reusable themes/editor, two-tenant and cosmetic-preservation semantics, screenshots, plan evidence, PR and CI. QA on head `43a39eee999b89d53372671b66eae9703b9e7276` found only partial route work; no PR, no theme library and missing acceptance evidence. **Remedy:** immutable product scenarios + milestones + preflight before QA + stronger worker routing on cross-layer milestone.

**DM-dispatch example:** first QA transition treated pending CI as changes requested; worker later hit terminal-protocol and metadata-validator issues; authentic QA eventually found stale controls and under-tested branches; subsequent repair encountered exhausted review budget. **Remedy:** orthogonal CI state, separate administrative vs substantive review ledger, structured errors, resumable runs and legal bounded repair transition.

**Participant/team example in attached text:** PR #41 reportedly reached delivered/reviewed state with browser/CI evidence but required significant continuity and accounting recovery. **Remedy:** preserve its strong genuine end-to-end testing and independent QA, while reducing repeated textual state management and eliminating procedural deadlocks.

These examples motivate design; verify all source-specific facts against actual repository and native run data before making code-level claims.

# Appendix D — References and verification caveats

**Official technical references to consult during implementation:**

- [Cucumber.js configuration and test reporting](https://github.com/cucumber/cucumber-js/blob/main/docs/configuration.md)
- [Cucumber.js parallel execution and fixture coordination](https://github.com/cucumber/cucumber-js/blob/main/docs/parallel.md)
- [Cucumber.js JavaScript API concepts](https://github.com/cucumber/cucumber-js/blob/main/docs/javascript_api.md)
- [Playwright ARIA snapshot testing](https://playwright.dev/docs/aria-snapshots)
- [Playwright testing documentation](https://playwright.dev/docs/intro)

The above documentation URLs were consulted or identified on 16 October 2026; verify APIs against the exact installed package versions, because main-branch docs change. Product-card evidence comes from the conversation and supplied text, not independent repository inspection. Framework selection, state schemas, model policies and release gates in this RFC are **proposals** to implement and validate, not statements of existing Hermes capabilities.

---

**Final design standard:** A feature is only “done” when the approved behavior is implemented, the executable contract proves what it can prove, independent checks cover what it cannot, every required artifact belongs to the current verified source, and the release mechanism proves what actually landed. Anything less is a checkpoint—not delivery.
