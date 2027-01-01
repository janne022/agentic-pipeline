---
doc_id: system-srs
kind: reference
title: agentic-pipeline system requirements specification
status: current
covers:
  - src/agentic_pipeline/testing_contracts.py
  - src/agentic_pipeline/portable_ci.py
  - src/agentic_pipeline/landing.py
file_hashes:
  - 96d7c43f53e2 src/agentic_pipeline/landing.py
  - e6212c4dc7c8 src/agentic_pipeline/portable_ci.py
  - 858871306bd0 src/agentic_pipeline/testing_contracts.py
fingerprint: sha256:242ee0dd1322ec21bdd2f28a874eb55b422282f568c0e7f4bfac47366b0e0f72
---

# agentic-pipeline system requirements specification

| Field | Value |
| --- | --- |
| Document | SRS-001 |
| Version | 1.0 |
| Date | 2026-11-15 |
| Status | Current specification of the repository system; the portable-foundation stack (#139) is merged to main as of this date |
| Owner | janne022 |
| Companion | [Software test description](std.md) |
| Scope | The agentic-pipeline toolkit in this repository |

## 1. Purpose and scope

This SRS specifies the behaviour of agentic-pipeline: the `apipe` CLI and gate engine, the repository evidence tools, the portable pipeline controller, acceptance and evidence contracts, harness adapters, the local board, CI/review/merge/landing evidence, and the governance mechanisms that keep documentation and decisions honest.

It is a system specification, not a specification for products built with the pipeline. It records requirements that are implemented, partially implemented, refused by design, or proposed. Proposed requirements are linked to their tracking issues and MUST NOT be described as delivered.

The system's purpose is to convert a business requirement into a persistent, auditable chain:

```text
business requirement -> requirement ID -> invariant -> acceptance test
-> implementation -> controller-recorded verification evidence
```

The controller, not an agent's prose, owns lifecycle state. Harness adapters submit claims; evidence gates decide whether a claim advances the pipeline.

## 2. Normative language and status labels

`MUST` and `MUST NOT` are testable requirements. `SHOULD` is a recommendation whose omission must be justified. `MAY` is optional.

| Status | Meaning |
| --- | --- |
| Implemented | Code and deterministic tests exist on the current branch. |
| Partial | A path exists, but a named limitation prevents the full guarantee. |
| Proposed | Not implemented; tracked by an issue. |
| Refused | Deliberately unsupported because the guarantee cannot be enforced; the system must fail closed. |

A requirement whose evidence cannot be read is a hold, never a pass.

## 3. System context and actors

| Actor | Responsibility |
| --- | --- |
| Human owner/operator | Approves product direction and policy exceptions; owns release and merge authority. |
| Planner | Turns intent into requirements, risk, architecture and milestones. Portable role (#146). |
| Researcher | Gathers domain, standards and threat evidence. Portable role (#146). |
| Specification verifier | Independently challenges the plan for contradictions and gaps. Portable role (#146, #148). |
| Implementation worker | Implements an owned milestone and requests verification; cannot certify itself. |
| QA judge or independent reviewer | Reviews the exact candidate head and records a verdict. |
| Controller | Owns features, milestones, leases, evidence, CI/QA state, release and landing records. |
| Harness provider | Executes native agent sessions (Codex, OpenCode, Claude Code, native Hermes). |
| CI provider | Supplies required-check evidence for an exact PR head. |
| Repository | Holds source, contracts, tests, skills and decisions. |
| Pipeline guard plugin | Enforces local completion, workspace, database, skill and evidence rules on Hermes tool calls; fails closed. |
| Skill author | Maintains process and testing skills and their profile mapping. |
| MCP client | Reads graph and decision records through `apipe-mcp`; it cannot write. |
| Program auditor | Replays the completion ledger and the `verify-p1` to `verify-p6` scripts. |

### 3.1 System context

```text
 human owner ---- approvals ----> +-------------------+
 planner/workers --> harness ----> |  pipeline         |
 verifier/QA ------> receipts ---> |  controller       | --> SQLite journal
                                   |  (authority)      | --> evidence records
 CI provider ------> exact-head --> |                   | --> release/landing
 repository <------ gates/tests --- +-------------------+
        |                                   |
        +---- apipe CLI / board / graph -----+
```

### 3.2 Trust boundaries

- Agent text, process exit codes and successful tool calls are claims, not proof.
- A role configuration is tool exposure, not authentication or an OS sandbox.
- A reviewer or specification verifier must be a distinct owner bound to a controller assignment and native session. The OpenCode adapter refuses reviewer receipts when it cannot establish provenance; the controller's review entry points still accept caller-supplied identities and are not an authenticated boundary.
- CI evidence must come from a read-only provider read bound to the exact repository, PR, head and base. A caller-supplied `SUCCESS` is not evidence.
- The local board is a loopback-only editing surface over controller state; it is not a lifecycle authority.

## 4. Architecture overview

| Component | Location | Responsibility |
| --- | --- | --- |
| CLI | `src/agentic_pipeline/cli.py` | Dispatches `apipe` commands, including `opencode`, `refactor`, `board` and `controller`. |
| Manifest and gate plan | `manifest.py` | Validates `pipeline.yaml`, orders the guard ladder, plans CI. |
| Gate runner | `runner.py`, `diffsource.py` | Executes planned gates, reads an explicit diff, writes artefacts, maps exit codes. |
| Generic gates | `g0.py`, `secrets.py`, `dbguard.py`, `prchecklist.py`, `supplychain.py`, `docclaims.py`, `decisions.py`, `contractorphans.py` | Repository and change hygiene. |
| Toolchain generation | `init.py`, `citemplate.py`, `conventions.py` | Manifest proposal, pinned multi-stack CI, declared-vs-detected defaults. |
| Advisory analysis | `probe.py`, `advise/`, `impact.py`, `uxreport.py`, `depsscan.py`, `catalog/` | Pre-work facts, migration evidence, blast radius, flow-cost counts, dependency decisions. |
| Repository evidence | `repo_graph/`, `graph_view.py`, `decisions.py` | Graph store, projections, decision records. |
| Code refactoring | `refactor_rename.py` | Scope-aware symbol rename with dry-run default and post-apply verification. |
| MCP server | `mcp_server.py` | Read-only graph and decision tools over stdio JSON-RPC. |
| Controller | `controller.py` | SQLite journal, state machines, leases, verification, CI/QA/release/landing. |
| Acceptance contracts | `testing_contracts.py` | Feature, strategy and evidence schemas; coverage and boundary checks. |
| Acceptance executor | `acceptance_executor.py`, `acceptance_reports.py` | Independent command execution, frozen harness checks, report parsing. |
| Acceptance suite | `features/`, `features/support/steps.ts` | Cucumber scenarios, real PostgreSQL fixture, real browser journeys. |
| Harness inventory | `harness_inventory.py` | Version-only discovery; no delegation inference. |
| OpenCode adapter | `opencode_adapter.py` | Role-scoped native sessions, observation, receipts, refusal paths. |
| Native Hermes adapter | `native_adapter.py` | Disposable native board lifecycle, shadow comparison, rollback, privacy and fault matrix. |
| Portable CI | `portable_ci.py` | Stable read-only CI observation for an expected PR snapshot. |
| CI/merge evidence | `ci_verdict.py`, `ci_wait.py`, `mergeauth.py`, `mergedecide.py`, `mergereview.py`, `mergeprovenance.py`, `mergerepo.py`, `landing.py` | Required-check, review, merge-decision, provenance and landing evidence. |
| Local board | `local_board.py`, `local_board.html` | Loopback card creation, metadata and dependency editing, and three transition requests. |
| Pipeline guard | `plugins/pipeline-guard/__init__.py` | Pure-local Hermes tool-call enforcement with fail-closed rules. |
| Agent skills | `skills/`, `.apipe/skills-to-profiles.tsv`, `scripts/sync-skills.sh` | Process and testing contracts, profile installation and drift detection. |
| Program governance | `docs/pipeline-v2/completion-ledger.json`, `contracts/`, `scripts/verify-p*.py` | Program obligations, milestone contracts and reproduced evidence. |
| Maintenance scripts | `scripts/doc-stale.py`, `scripts/comment-budget.py`, `scripts/stuck-card-monitor.py`, `scripts/ci-wait-tick.py` | Documentation freshness, comment budget, read-only board diagnostics, CI wait ticking. |
| Documentation governance | `docclaims.py`, `docs/` | Citation/table checks and fingerprinted docs. |

### 4.1 Feature inventory

Every user-visible capability in this repository is listed here so that no feature is silently outside the specification. A capability marked **Partial** is implemented with a named limitation; a capability marked **Implemented** has deterministic tests on this branch unless its row says otherwise.

| Capability | Surface | Status | Requirement |
| --- | --- | --- | --- |
| Manifest validation and gate planning | `apipe check` | Implemented | FR-CLI-001, FR-CLI-002, FR-CLI-004 |
| Generic hygiene gates | `apipe check` | Implemented | FR-CLI-003 |
| Declared gates and contract drift/orphans | `apipe check` | Implemented | FR-CLI-004 |
| Explicit diff source | `apipe check --diff/--base/--diff-source` | Implemented | FR-CLI-008 |
| Gate artefact and exit codes | `apipe check` | Implemented | FR-CLI-005 |
| Manifest proposal and gate vendoring | `apipe init` | Implemented | FR-CLI-007, FR-GEN-001 |
| Generated CI workflow | `apipe ci-template` | Implemented | FR-CLI-006, FR-GEN-002, FR-GEN-003 |
| Declared-vs-detected toolchain report | `apipe conventions` | Partial: Windows paths | FR-ADV-001 |
| Flow-cost and clutter report | `apipe ux-report` | Implemented | FR-ADV-002 |
| Pre-work fact scan | `apipe probe facts` | Implemented | FR-ADV-003 |
| Migration/architecture evidence bundle | `apipe advise` | Implemented | FR-ADV-004 |
| Blast-radius closure | `apipe impact` | Implemented | FR-EVD-003 |
| Dependency decision evidence | `apipe deps scan` | Implemented | FR-EVD-005 |
| Decision records | `apipe decisions list/get/set/index/check` | Implemented | FR-EVD-002 |
| Repository graph build/query | `apipe graph build/query` | Implemented | FR-EVD-001 |
| Graph projections | `apipe graph view` | Implemented | FR-INT-001 |
| Scope-aware rename | `apipe refactor rename` | Implemented | FR-INT-002 |
| Read-only MCP tools | `apipe-mcp` | Implemented | FR-INT-003 |
| Durable feature/milestone controller | `apipe controller` | Partial: several authority and revision guarantees remain open | FR-CTL-001 to FR-CTL-020 |
| QA, CI, release and landing governance | `apipe controller` | Partial: review identity and landing target lack independent authority | FR-CTL-010 to FR-CTL-016 |
| Risk routing, quotas and telemetry | `apipe controller` | Partial: routing authorization depends on the caller | FR-CTL-017 to FR-CTL-019 |
| Acceptance contracts and executor | `apipe controller verify-milestone` | Implemented | FR-ACC-001 to FR-ACC-010 |
| Cucumber/Playwright/PostgreSQL acceptance suite | `pnpm acceptance` | Implemented | FR-ACC-011, FR-ACC-012 |
| Harness version inventory | `apipe harnesses` | Implemented | FR-HAR-001 |
| OpenCode role-scoped adapter | `apipe opencode` | Implemented for `1.18.10` | FR-HAR-002 to FR-HAR-014 |
| Codex and Claude adapters and probes | `codex_adapter.py`, `claude_adapter.py`, scripts | Partial: see `apipe capabilities` | FR-HAR-013 |
| Native Hermes adapter, shadow and rollback | `native_adapter.py`, verify scripts | Implemented pilot; no production activation | FR-NAT-001 to FR-NAT-005 |
| Program completion ledger and contracts | `docs/pipeline-v2/`, `contracts/`, verify scripts | Implemented | FR-NAT-006, FR-NAT-007 |
| Chaos, flake, escaped-defect and routing audits | `native_adapter.py`, P6 tests | Implemented | FR-NAT-008 |
| Local board | `apipe board` | Implemented | FR-BRD-001 to FR-BRD-006 |
| Exact-head CI verdict and wait | `apipe ci-verdict`, `apipe ci-wait` | Implemented | FR-CI-001 to FR-CI-005 |
| Merge decision and execution | `apipe merge-decision`, `apipe merge-exec` | Implemented | FR-CI-006, FR-CI-007 |
| Landing verification | `apipe controller verify-landing` | Partial: target is caller-selected | FR-CI-008 |
| Pipeline guard plugin | Hermes plugin hooks | Partial: Windows drive-letter escape | FR-GRD-001 to FR-GRD-004 |
| Process and testing skills | `skills/` | Implemented | FR-SKL-001 to FR-SKL-004 |
| Skill profile sync and drift detection | `scripts/sync-skills.sh` | Partial: POSIX shell | FR-SKL-003 |
| Frontend UX rules and skill | `g0.py`, `skills/frontend-ux` | Implemented | FR-SKL-005 |
| Comment budget | `scripts/comment-budget.py` | Partial: not in ladder or CI | FR-MNT-001 |
| Stuck-card monitor | `scripts/stuck-card-monitor.py` | Implemented | FR-MNT-002 |
| Documentation freshness | `scripts/doc-stale.py` | Implemented | FR-GOV-002, FR-GOV-003 |
| Citation and table claims | `docclaims.py` | Implemented | FR-GOV-004 |
| Skill/profile write guard | `pipeline-guard`, audit script | Implemented | FR-GOV-005 |
| Developer-only helpers | `tools/`, mutation/probe scripts | Implemented, not a supported interface | FR-MNT-003 |

## 5. Functional requirements

### 5.1 CLI, manifest and gate engine

| ID | Requirement | Status |
| --- | --- | --- |
| FR-CLI-001 | `apipe` MUST load and validate a repository manifest and reject invalid configuration with exit code 2. | Implemented |
| FR-CLI-002 | The gate ladder MUST execute in the declared order and stop at the first failure unless `--all` is requested. | Implemented |
| FR-CLI-003 | Generic gates MUST cover laziness/test deletion, secrets, disposable database targets, PR checklist, supply chain and decision citation. | Implemented |
| FR-CLI-004 | Declared gates (lint, typecheck, unit, build, contract drift, contract orphans, E2E) MUST run only when the manifest declares them. | Implemented |
| FR-CLI-005 | A check run MUST return 0 for pass, 1 for violation and 2 for configuration error, and MUST write a structured artefact. | Implemented |
| FR-CLI-006 | `apipe ci-template` MUST emit a CI workflow that runs the same planned gates and pins its tools. | Implemented |
| FR-CLI-007 | `apipe init` MUST propose a manifest and vendor the gate runner without overwriting an existing manifest. | Implemented |
| FR-CLI-008 | Diff-based gates MUST resolve an explicit diff source or a configured base, without an implicit `HEAD~1` fallback. | Implemented |
| FR-CLI-009 | The CLI MUST expose graph, decisions, dependencies, conventions, impact, advise, harness inventory and board commands. | Implemented |
| FR-CLI-010 | Local generic checks MUST NOT require caller-supplied pass/fail claims or network credentials. | Implemented |
| FR-CLI-011 | Configuration and gate output SHOULD be available as stable JSON for automation. | Implemented |
| FR-CLI-012 | Contract drift MUST fail when regeneration changes the committed output, and contract orphans MUST fail when a changed contract has no consumer. | Implemented |

### 5.2 Repository evidence

| ID | Requirement | Status |
| --- | --- | --- |
| FR-EVD-001 | The graph MUST build from committed history and MUST fail loudly when a history query needs missing history. | Implemented |
| FR-EVD-002 | Decision records MUST validate, index and cite their governing feature paths. | Implemented |
| FR-EVD-003 | Impact output MUST be advisory and MUST name unresolved reads rather than silently dropping them. | Implemented |
| FR-EVD-004 | Advisory architecture and TypeScript signals MUST run locally without network access. | Implemented |
| FR-EVD-005 | Dependency and catalog checks MUST distinguish measured facts from unknown values. | Implemented |
| FR-EVD-006 | Documentation staleness MUST be determined by covered-file fingerprints, not modification time. | Implemented |

### 5.3 Controller and lifecycle

| ID | Requirement | Status |
| --- | --- | --- |
| FR-CTL-001 | The controller MUST persist feature, milestone, lease, evidence, event, wait and telemetry state in SQLite. | Implemented |
| FR-CTL-002 | Feature creation and every transition MUST use optimistic revisions and payload-bound idempotency keys. | Partial: several review, CI, release and landing entry points allow the caller to omit the expected revision. |
| FR-CTL-003 | Contract approval MUST validate requirement coverage, case assignment and an acyclic milestone DAG. | Implemented |
| FR-CTL-004 | Feature, milestone, QA and CI states MUST be separate machines with exhaustive transition guards. | Implemented |
| FR-CTL-005 | A canonical worktree MUST require an exclusive, fenced, expiring lease; path aliases and concurrent processes MUST contend on the same lease. | Implemented |
| FR-CTL-006 | Scheduling MUST select the earliest ready milestone and respect dependencies. | Implemented |
| FR-CTL-007 | A worker completion MUST request verification and MUST NOT mark a milestone verified. | Implemented |
| FR-CTL-008 | Independent verification MUST execute the required command and bind evidence to contract, head, environment and cases. | Implemented |
| FR-CTL-009 | Interrupted-worker recovery MUST preserve committed and dirty work, review history and spent budgets, and clean only owned resources. | Implemented |
| FR-CTL-010 | CI notifications MUST be nonconsuming; pending, failed, cancelled and stale-head results MUST NOT admit QA. | Implemented |
| FR-CTL-011 | Final-QA admission MUST require complete milestones, a PR identity, exact-head CI and valid artifacts. | Implemented (Linux): a CI SUCCESS needs a launcher-credentialed `ci_verdict` receipt for the exact head (#132). |
| FR-CTL-012 | Review recording MUST reject self-review and worker review and MUST enforce a bounded substantive review budget. | Partial: name comparisons and budget accounting exist, but reviewer and author identities are caller-supplied. |
| FR-CTL-013 | Repair and targeted verification MUST preserve the original reviewer and cited defects. | Partial: targeted verification compares two caller-supplied reviewer names rather than authenticating the recorded reviewer. |
| FR-CTL-014 | Release evaluation MUST require matching contract version, head, CI, QA approval and PR snapshot. | Implemented |
| FR-CTL-015 | Release submission MUST re-evaluate eligibility inside the transaction and MUST remain shadow/disabled by default. | Implemented (#277): refused with `release_disabled` unless `release.enabled` is true, then merged through `merge-exec`; a caller-supplied provider is never called. `apipe run` calls it only with `release.auto_merge` (#829). |
| FR-CTL-016 | Landing MUST be verified against the intended target tree; a provider merge acknowledgement alone MUST NOT mark landing verified. | Partial: readback checks the caller-selected branch, which is not bound to an independently configured target. |
| FR-CTL-017 | Routing MUST apply the risk rubric, a locally authorized provider allowlist, quota ceilings and substantive-failure escalation. | Partial: the routing API accepts its allowlist from the caller, so it does not independently authorize provider or model choices. |
| FR-CTL-018 | Status MUST report state, contract, milestones, CI, QA, counters, lease, missing requirements, next safe action and cost. | Implemented |
| FR-CTL-019 | Errors MUST carry a category, retryability and a recovery action. | Implemented |
| FR-CTL-020 | The controller MUST NOT automatically migrate or mutate a live Hermes board. | Implemented |

### 5.4 Acceptance contracts and evidence

| ID | Requirement | Status |
| --- | --- | --- |
| FR-ACC-001 | A feature contract MUST declare id, version, contract hash, requirements, coverage and milestones. | Implemented |
| FR-ACC-002 | Every requirement MUST be covered and assigned exactly once; covered cases MUST equal milestone cases. | Implemented |
| FR-ACC-003 | Strategy resolution MUST derive required layers from surfaces, risk, architecture and visible behaviour. | Implemented |
| FR-ACC-004 | Evidence MUST declare layer, environment, command, case IDs, exit code, artifacts, skill hash and boundary fields. | Implemented |
| FR-ACC-005 | Frozen feature, skill, contract and pipeline files MUST be hash-verified before acceptance. | Implemented |
| FR-ACC-006 | A harness change MUST require an approved rebaseline with a reason and MUST invalidate prior evidence. | Partial: the approver is a caller-supplied string, not an authenticated identity. |
| FR-ACC-007 | Verification MUST execute the real command and MUST reject caller-supplied report or verified flags. | Implemented |
| FR-ACC-008 | A missing behaviour MUST produce a recognised RED failure, not an undefined, pending or import error. | Implemented |
| FR-ACC-009 | Artifact paths MUST be confined to the repository and MUST match their declared hashes. | Implemented |
| FR-ACC-010 | A weaker layer or environment MUST NOT substitute for a required layer or environment. | Implemented |

### 5.5 Harness adapters

| ID | Requirement | Status |
| --- | --- | --- |
| FR-HAR-001 | Harness inventory MUST report installed versions without starting a session or inferring delegation. | Implemented |
| FR-HAR-002 | The OpenCode adapter MUST refuse any version other than the tested `1.18.10` before creating a session. | Implemented |
| FR-HAR-003 | The adapter MUST configure an implementer role with worktree edit/bash and a read-only reviewer role, and MUST refuse unknown roles. | Implemented |
| FR-HAR-004 | Start MUST create a native session in the requested project directory and MUST reject a mismatched directory. | Implemented |
| FR-HAR-005 | Observation MUST read native status, messages and tool state and MUST NOT treat assistant text as evidence. | Implemented |
| FR-HAR-006 | Cancel and recover MUST report the native result and MUST NOT claim automatic replay or preserved work. | Implemented |
| FR-HAR-007 | A receipt MUST bind feature, milestone, role, run, lease, session and head, and MUST carry a digest. | Implemented |
| FR-HAR-008 | A worker receipt MUST only request controller verification and MUST report the claim as untrusted. | Implemented |
| FR-HAR-009 | Reviewer receipts MUST be refused while reviewer provenance is unauthenticated. | Refused: `unsupported_reviewer_provenance`. |
| FR-HAR-010 | Self-review and reuse of the implementer session MUST be rejected. | Implemented |
| FR-HAR-011 | Event normalization MUST fail closed on malformed lines or foreign session identity. | Implemented |
| FR-HAR-012 | Capabilities MUST separate implemented, actually verified and unsupported operations. | Implemented |
| FR-HAR-013 | Codex and Claude status MUST be reported as partial or unverified until a real disposable lifecycle passes. | Implemented reporting: `apipe capabilities` reads the table in `portable-lifecycle-contract.md`. |
| FR-HAR-014 | Role-scoped sessions MUST remain claims for controller validation, not authenticated completion. | Implemented |

### 5.6 Planning and specification

Tracked by issues #145 through #152, all closed. A closed issue does not make a requirement complete: each status says what the code does.

| ID | Requirement | Status |
| --- | --- | --- |
| FR-PLAN-001 | Every harness MUST initialize the canonical roles planner, researcher, spec-verifier, backend-worker, frontend-worker and qa-judge from one manifest. | Implemented (#146): `apipe agent init`. |
| FR-PLAN-002 | Role permissions MUST be least privilege; workers MUST NOT delegate, and verifier/reviewer roles MUST be read-only. | Partial: the role manifest declares tools and no delegation; `qa-judge` keeps a shell and no sandbox enforces read-only. |
| FR-PLAN-003 | Model selection MUST be configurable by stage, role and harness with recorded actual model and no silent fallback. | Partial: stage/role/harness routing with no fallback (#145); the actual model is not observed (`actual_model_observed` is false). |
| FR-PLAN-004 | The feature contract MUST carry first-class risk, architecture decisions and domain invariants with verification methods. | Implemented (#147). |
| FR-PLAN-005 | Every invariant MUST map to at least one requirement and acceptance case, and every high-risk surface MUST have an invariant. | Implemented (#147). |
| FR-PLAN-006 | An independent specification verifier MUST check contradictions, missing failure scenarios, authorization rules and security-standard coverage. | Implemented as a recorded verdict gate; the checks are the verifier's judgment (#148). |
| FR-PLAN-007 | Security requirements MUST map to a pinned OWASP ASVS 5.0 catalog without implying certification. | Implemented (#148). |
| FR-PLAN-008 | Implementation MUST be blocked until human product/visual approval and specification verification are recorded. | Implemented: dispatch needs an ACCEPTED spec verdict for schema version 2 contracts (#148), and product-direction approval for flagged UI work (#152). |
| FR-PLAN-009 | An implementer MUST NOT modify protected tests, invariants or security thresholds; it MAY file a correction request. | Partial: protected set and correction requests (#149); equivalent-but-weaker assertions are not detected. |
| FR-PLAN-010 | Contract changes MUST require independent approval, evidence invalidation and re-verification. | Partial: rebaseline invalidates evidence; the rebaseline approver is a caller-supplied string (`approvals.require_signature` covers only test corrections and review verdicts). |
| FR-PLAN-011 | The system MUST expose a requirement-to-invariant-to-test-to-evidence ledger and report orphans and stale links. | Implemented (#150): `apipe trace`. |
| FR-PLAN-012 | Failures MUST produce a bounded handoff with the failed invariant/case, output, files and prior attempts. | Implemented (#151). |
| FR-PLAN-013 | Failure classification MUST distinguish product, oracle, infrastructure, flake and specification ambiguity. | Implemented (#151). |
| FR-PLAN-014 | Escalation to a stronger model MUST require a repeated substantive failure, not CI timing or quota noise. | Implemented (#151). |

### 5.7 Local board

| ID | Requirement | Status |
| --- | --- | --- |
| FR-BRD-001 | The board MUST bind to loopback only and MUST create a new database atomically, never overwrite one. | Implemented |
| FR-BRD-002 | Requests MUST present the expected Host header; write requests MUST also present the same-origin header, a per-run token and JSON content. | Implemented |
| FR-BRD-003 | Request bodies MUST be bounded and MUST contain exactly the allowed fields. | Implemented |
| FR-BRD-004 | The board MUST only create draft features and edit card title or description; lifecycle transitions remain controller-owned. | Partial: the board also edits dependencies and requests checkpoint, block and verification; the controller decides (`board.md`). |
| FR-BRD-005 | The board projection MUST exclude lease identifiers and other state not needed for display. | Implemented |
| FR-BRD-006 | Displayed CI and review values MUST be labelled recorded state, not verified evidence. | Implemented |

### 5.8 CI, review, merge and landing evidence

| ID | Requirement | Status |
| --- | --- | --- |
| FR-CI-001 | CI verdicts MUST be read live for the exact repository, PR, head and base and MUST NOT be cached or caller-supplied. | Implemented |
| FR-CI-002 | Portable observation MUST verify the PR snapshot and required-check policy before and after the read. | Implemented |
| FR-CI-003 | A closed, changed, malformed or unreadable PR or an empty required-check policy MUST fail closed as stale, unavailable or pending. | Implemented |
| FR-CI-004 | A CI wait MUST be explicit, persisted, ownership-bound and nonconsuming while pending. | Implemented; live activation remains opt-in. |
| FR-CI-005 | Duplicate or replayed wait ticks MUST produce at most one handoff. | Implemented |
| FR-CI-006 | Merge evidence reads MUST be live and MUST name blocked outcomes instead of guessing. | Implemented |
| FR-CI-007 | A merge decision MUST require exact-head required checks, a non-author review naming the head, a clean PR snapshot, every planned gate green for that head and the required PR body sections. The diff gates, and every gate without a CI job, MUST run locally against the real diff. A command gate with its own job in the generated workflow is judged by that job (GitHub Actions, `pull_request`, same repository, exact head, newest run and attempt, `success`) and is not run again; a diff that changes what CI runs MUST run every gate locally. No second, independent run of the test suite happens before a merge (#838). | Implemented |
| FR-CI-008 | Landing verification MUST confirm expected content and deletions on the intended target branch. | Partial: readback checks the requested branch, but the controller has no independently configured target. |
| FR-CI-009 | Release and merge submission MUST remain shadow/disabled until an explicit owner-authorized cutover. | Implemented (#277): `release.enabled` in the manifest is the cutover switch and `release.auto_merge` lets `apipe run` use it (#829, owner decision of 23 December 2026); `merge-exec` needs `--confirm`. |
| FR-CI-010 | No worker or board value may authorize review, merge or release. | Partial: controller review and CI inputs are caller-supplied and do not establish independent authority. |
| FR-CI-011 | Merge execution MUST be idempotent, record provenance, and refuse a verdict whose reviewed head moved. | Implemented |
| FR-CI-012 | Merge freshness and repair rules MUST refuse a stale or unrepaired candidate. | Implemented |

### 5.9 Governance and documentation

| ID | Requirement | Status |
| --- | --- | --- |
| FR-GOV-001 | Architecture and policy decisions MUST be recorded as decision records with key, status, scope and evidence. | Implemented |
| FR-GOV-002 | Reference, feature and decision documents MUST declare covered files and a content fingerprint. | Implemented; records (decisions, release notes, phase test and progress records) are exempt when they declare no `covers:`. |
| FR-GOV-003 | Documentation checks MUST flag stale, broken, unpinned and template docs. | Implemented |
| FR-GOV-004 | Markdown citations and table structure MUST be checked where the manifest enables the claims gate. | Implemented |
| FR-GOV-005 | Writes to installed profile skills or plugins MUST be refused in favour of the manifest and sync mechanism. | Implemented |
| FR-GOV-006 | Existing Hermes history, gates and merge authority MUST be preserved; no automatic migration is permitted. | Implemented |

### 5.10 Toolchain, stacks and CI generation

| ID | Requirement | Status |
| --- | --- | --- |
| FR-GEN-001 | `init` MUST propose commands only from a real repository marker and MUST state an assumption when a marker is absent; it MUST NOT overwrite an existing manifest. | Implemented |
| FR-GEN-002 | `ci-template` MUST emit one job per planned gate, pin actions and tools, and emit setup steps only for declared stacks. | Implemented |
| FR-GEN-003 | A .NET setup step MUST use the declared target framework or `global.json`, highest declared version winning, and MUST NOT guess a version when no marker exists. | Implemented |
| FR-GEN-004 | A configured self-hosted runner MUST apply only to the manifest that declares it; invalid labels MUST fail closed and MUST NOT change other generated workflows. | Implemented |
| FR-GEN-005 | A supply-chain check that cannot cover the repository's only lockfile ecosystem MUST report a WARNING naming the gap and MUST NOT imply coverage. | Implemented |
| FR-GEN-006 | `conventions` MUST report declared defaults against detected artifacts, label undeclared and conflicting states, and MUST NOT change a gate, gate plan or exit code. | Implemented |

### 5.11 Advisory analysis and pre-work facts

| ID | Requirement | Status |
| --- | --- | --- |
| FR-ADV-001 | `conventions` MUST report an undeclared convention as undeclared and a declared/detected disagreement as a conflict between two named facts, never auto-resolving it. | Partial: Windows path normalisation differs in local tests; POSIX verified. |
| FR-ADV-002 | `ux-report` MUST emit named counts with the selector that produced each count, MUST NOT emit a composite score, and MUST NOT be a gate or change an exit code. | Implemented |
| FR-ADV-003 | `probe facts` MUST report measurements with evidence and MUST NOT emit a recommendation, verdict or imperative. | Implemented |
| FR-ADV-004 | `advise` MUST be a read-only evidence bundle; network registry lookups MUST be opt-in through `--refresh` and offline is the default. | Implemented |
| FR-ADV-005 | Advisory commands MUST NOT mutate repository state, gate plan, CI required checks or exit codes by being present. | Implemented |

### 5.12 Code intelligence, refactoring and MCP

| ID | Requirement | Status |
| --- | --- | --- |
| FR-INT-001 | `graph view` MUST project one graph snapshot into system-tree, service-interior, contracts and provenance views, and MUST label syntactic or unresolved evidence as such. | Implemented |
| FR-INT-002 | `refactor rename` MUST default to dry run, edit only concrete-syntax identifier nodes, refuse ambiguous or contract-bound renames, verify post-apply counts, respect snapshot freshness and use exit 0/1/2. | Implemented |
| FR-INT-003 | `apipe-mcp` MUST expose graph and decision reads over stdio JSON-RPC, MUST be read-only, and MUST map each tool to an existing `apipe` operation. | Implemented |
| FR-INT-004 | A read-only MCP or graph view MUST NOT offer a write, rename or decision mutation tool. | Implemented |

### 5.13 Agent skills and process contracts

| ID | Requirement | Status |
| --- | --- | --- |
| FR-SKL-001 | The repository MUST ship the pipeline process skills and the seven testing-layer skills, sharing one testing-foundations contract. | Implemented |
| FR-SKL-002 | Each testing skill MUST state applicability, repository tooling and fixtures, assertion patterns, isolation and cleanup, negative paths, evidence, prohibited shortcuts and completion gates. | Implemented |
| FR-SKL-003 | Skill installation MUST be declared per skill, depth and profile; an undeclared skill directory MUST fail sync, and drift MUST be detectable and repairable. | Partial: POSIX shell implementation; Windows requires bash/WSL. |
| FR-SKL-004 | Profile skills and plugins MUST be changed through the repository and sync mechanism, not by hand-editing an installed profile. | Implemented |
| FR-SKL-005 | The frontend-ux skill's tier boundaries and severity MUST match the `g0` engine, and its PR checklist lines MUST be verbatim. | Implemented |
| FR-SKL-006 | Skill contracts MUST be validated for frontmatter, size, resolvable references, rule coverage and tier/engine agreement. | Implemented |

### 5.14 Native Hermes adapter and program governance

| ID | Requirement | Status |
| --- | --- | --- |
| FR-NAT-001 | The native adapter MUST use supported public runtime APIs and an isolated interpreter; it MUST NOT mix site packages or write unauthorized SQL. | Implemented |
| FR-NAT-002 | A disposable native board lifecycle MUST run without mutating the live board, and shadow comparison MUST verify zero legacy mutation. | Implemented |
| FR-NAT-003 | Rollback MUST be rehearsed and MUST restore historical events, counters and active-card sentinels after post-snapshot mutation. | Implemented |
| FR-NAT-004 | Sensitive payloads MUST be redacted, retention MUST be policy-driven, and an unmeasured metric MUST remain `NOT_MEASURED` rather than fabricated. | Implemented |
| FR-NAT-005 | Production activation and cutover MUST remain owner-authorized; the candidate MUST stay in shadow/pilot mode until that authorization is recorded. | Implemented as disabled-by-default |
| FR-NAT-006 | The completion ledger MUST preserve every RFC section 18 obligation and the quality extension; a VERIFIED entry MUST have evidence, and an unavailable live integration MUST be `NOT_MEASURED`. | Implemented |
| FR-NAT-007 | Milestone contracts P1 to P6 and their verification scripts MUST reproduce the candidate evidence; exact-head CI and independent QA remain delivery requirements. | Implemented |
| FR-NAT-008 | Chaos/recovery repeats, flake classification, escaped-defect tracking and a deterministic routing benchmark MUST be executable and must not convert a flake or timing event into success. | Implemented |
| FR-NAT-009 | Native compatibility requests MUST preserve native card/run fences and MUST NOT force-complete or bypass controller verification. | Implemented |

### 5.15 Pipeline guard plugin

| ID | Requirement | Status |
| --- | --- | --- |
| FR-GRD-001 | The plugin MUST import only the Python standard library, make no network or subprocess calls, and read only the optional repository manifest. | Implemented |
| FR-GRD-002 | The plugin MUST block completion without required evidence (G-B2), workspace escape (G-B3), stated-evidence mismatch (G-B4), default-branch writes (G-A), unsafe database targets (G-C) and profile skill/plugin writes (G-D). | Partial: POSIX path escape is blocked; a Windows drive-letter escape was allowed in the local run. |
| FR-GRD-003 | Plugin refusal messages MUST carry a rule tag, an internal error MUST block, and the documented `PIPELINE_GUARD_DISABLE=1` kill switch MUST bypass the rules. | Implemented |
| FR-GRD-004 | Documented ceilings, such as `git worktree add` or `git remote add` to an outside path, MUST be stated as uncaught rather than implied covered. | Implemented |

### 5.16 Maintenance scripts

| ID | Requirement | Status |
| --- | --- | --- |
| FR-MNT-001 | The comment-budget script MUST judge only added lines in diff mode, distinguish explanatory notes from narrative prose, and reject bloat on a changed hunk. | Partial: script and tests exist; it is not in the gate ladder or generated CI. |
| FR-MNT-002 | The stuck-card monitor MUST report UNBOUND, OVERDUE and SPINNING cards, MUST be read-only, and MUST exit non-zero when any card matches. | Implemented |
| FR-MNT-003 | Developer-only helpers under `tools/` and mutation/probe scripts MUST NOT be represented as supported runtime interfaces. | Implemented |

### 5.17 Acceptance suite requirements

| ID | Requirement | Status |
| --- | --- | --- |
| FR-ACC-011 | One pinned Cucumber runner MUST execute the frozen scenarios against a real disposable PostgreSQL fixture and a real served browser, not a mock-only substitute. | Implemented |
| FR-ACC-012 | The acceptance suite MUST report selected scenario and step counts, and any undefined, pending, skipped or hook-failed required step MUST fail the gate. | Implemented |

## 6. External interfaces

### 6.1 Command line

The primary interface is `apipe` with `check`, `init`, `ci-template`, `board`, `harnesses`, `graph` (`build`, `query`, `view`), `decisions` (`list`, `get`, `set`, `index`, `check`), `deps scan`, `conventions`, `ux-report`, `impact`, `advise`, `probe facts`, `ci-verdict`, `ci-wait`, `merge-decision`, `merge-exec`, `controller`, `trace`, `run`, `run-trace`, `architecture`, `opencode`, and `refactor rename` subcommands. Machine-readable commands SHOULD emit JSON.

`refactor`, `opencode`, `run-trace`, `agent`, `ext`, `flow`, `install` and `update` are dispatched before the top-level parser and therefore do not appear in `apipe --help`; their own help is authoritative. This is a presentation gap, not a capability gap.

### 6.2 Local HTTP board

- Bind address: `127.0.0.1`.
- Read endpoints: `/`, `/widget`, `/api/widget`, `/api/cards`, `/api/cards/<feature>`, `/api/cards/<feature>/history`.
- Write endpoints: `POST /api/cards`, `POST /api/cards/<feature>`, `POST /api/cards/<feature>/dependencies`, `POST /api/cards/<feature>/actions/checkpoint|block|request-verification`.
- Required write headers: matching `Host`, matching `Origin`, `X-Board-Token`.
- Errors are JSON with a stable code and recovery text.

### 6.3 Harness interfaces

- OpenCode: `opencode serve` HTTP endpoints for session creation, prompting, status, messages and abort; `opencode run --format json` for event probes.
- Codex: `codex_adapter.py`; verified capabilities are listed in `portable-lifecycle-contract.md`.
- Claude Code: `claude_adapter.py` drives headless `claude -p` (`portable-lifecycle-contract.md`).
- Adapter receipts are claims and MUST be validated by the controller.

### 6.4 Provider and filesystem interfaces

- GitHub reads occur through `gh` or the provider API with a read-only credential.
- The controller database, `.apipe/artifacts/`, graph snapshots, decision indexes and evidence are filesystem state.
- The system MUST NOT write to a live Hermes board or production database as part of adapter, gate or probe work.

### 6.5 MCP interface

- Transport: newline-delimited JSON-RPC 2.0 over stdio, implemented with the standard library.
- Entry point: `apipe-mcp`.
- Operations: read-only graph and decision tools; `initialize`, `tools/list`, `tools/call`, `ping` and notifications.
- There is no write, rename, decision-set or lifecycle tool in this interface.

### 6.6 Hermes plugin interface

- Entry: `plugins/pipeline-guard/__init__.py`.
- Inputs: Hermes tool-call context, synthetic completion evidence and the optional repository manifest.
- Outputs: allow/block decisions with a rule tag; internal errors block.
- The plugin performs no network or subprocess calls and does not own lifecycle state.

### 6.7 Skill and program interfaces

- Skills are directories under `skills/` with a declared install depth and profile list in `.apipe/skills-to-profiles.tsv`.
- Program obligations are JSON entries in `docs/pipeline-v2/completion-ledger.json`; P1 to P6 contracts live under `contracts/`.
- Verification entry points are `scripts/verify-p1.py` to `scripts/verify-p6.py` plus the Cucumber runner.

## 7. Data requirements

| Entity | Key fields | Rule |
| --- | --- | --- |
| Feature | feature_id, state, revision, contract version/hash, head, CI/QA state | Revision fencing is required on core transitions; some entry points permit an omitted expected revision. |
| Contract | version, requirements, coverage, milestones, hash | Approved before scheduling. |
| Requirement | id, description, assurance references | Unique; covered and assigned. |
| Milestone | id, dependencies, requirements, case IDs, surfaces, risk, architecture | Acyclic; evidence-bound. |
| Lease | lease_id, run_id, worker_id, generation, expiry | Exclusive and fenced. |
| Run/session | run_id, session_id, role, head, generation | Correlated to one assignment. |
| Evidence | evidence_id, layer, environment, command, cases, exit code, artifacts, hashes | Independent, measured, immutable. |
| Event | event_id, type, actor, revision, head, contract hash, details | Append-only journal. |
| Wait | task, PR, reviewer, generation, due time | Duplicate-safe handoff. |
| Review | reviewer, role, head, verdict, defects | Caller-provided names are compared; identity is not authenticated. |
| Release/landing | head, target, merge result, content/deletion readback | Readback checks the requested target; intended target and prior review/CI authority remain unproven. |
| Telemetry | feature, milestone, tier, model, tokens, dedup key, cost | No fabricated cost. |
| Graph snapshot | snapshot id, revision, nodes, edges, provenance | Built from committed history; staleness explicit. |
| Decision record | key, status, scope, evidence | Validated and indexed; citations resolve. |
| Skill mapping | skill, install depth, profiles | An undeclared skill directory fails sync. |
| Program requirement | id, source, status, evidence | VERIFIED requires at least one evidence entry. |
| Plugin decision | rule tag, action, reason | Fail closed; no silent allow on error. |
| Comment-budget finding | path, line, rule, measured count | Only added lines in diff mode. |

Identifiers MUST be stable and MUST NOT be reused after a rename. Evidence MUST be invalidated, not silently retained, when the contract or head changes.

## 8. Non-functional requirements

| ID | Requirement | Status |
| --- | --- | --- |
| NFR-SEC-001 | The system MUST fail closed when identity, ownership, CI or evidence cannot be read or verified. | Partial: review identities are caller-supplied unless `approvals.require_signature` covers them; adapter reviewer receipts are refused. |
| NFR-SEC-002 | Agent roles MUST receive the least tool exposure needed for their responsibility. | Partial: canonical roles declare tool lists (#146); no sandbox limits a role that has a shell. |
| NFR-SEC-003 | Diagnostics and logs MUST NOT expose credentials or session content. | Implemented |
| NFR-SEC-004 | The board MUST resist DNS rebinding, cross-site writes and oversized bodies. | Implemented |
| NFR-SEC-005 | Trust boundaries and refused capabilities MUST be documented. | Implemented |
| NFR-SEC-006 | Security requirements SHOULD map to a pinned external standard and independent review. | Implemented (#148). |
| NFR-REL-001 | Duplicate, concurrent or replayed requests MUST NOT cause duplicate transitions or budget spend. | Implemented |
| NFR-REL-002 | Interrupted work MUST be recoverable without inventing completion or losing owned state. | Implemented for controller leases; partial for harness sessions. |
| NFR-REL-003 | Waits and retries MUST be bounded and MUST NOT convert time or quota into success. | Implemented |
| NFR-REL-004 | The system MUST NOT claim automatic crash replay where it does not exist. | Implemented reporting. |
| NFR-AUD-001 | State transitions MUST be recorded in an append-only event journal. | Implemented |
| NFR-AUD-002 | Evidence MUST identify contract, head, command and observed result. | Implemented |
| NFR-AUD-003 | The full requirement-to-evidence chain SHOULD be queryable in one ledger. | Implemented (#150): `apipe trace`. |
| NFR-PORT-001 | The toolkit MUST run on Python 3.12 on Linux and Windows; Linux is the authoritative full-suite environment. | Partial: Linux authoritative; Windows hosts show bash/WSL, path-separator, CRLF-hash and locale-decoding gaps in named suites. |
| NFR-COMP-001 | Harness support MUST be gated on a tested version and reported per harness. | Implemented |
| NFR-COMP-002 | Changes MUST preserve existing users, boards and history; no automatic migration. | Implemented |
| NFR-PERF-001 | Gate and command execution MUST be bounded by configured timeouts; no numeric throughput SLA is claimed. | Implemented |
| NFR-MAINT-001 | Documentation MUST be fingerprint-checked against covered code. | Implemented |
| NFR-MAINT-002 | Non-obvious decisions MUST have a decision record. | Implemented |
| NFR-OBS-001 | Errors MUST expose a stable code, category, retryability and required action. | Implemented |
| NFR-OBS-002 | Telemetry MUST distinguish measured values from unknown cost. | Implemented |
| NFR-USE-001 | CLI output SHOULD be readable by humans and parseable as JSON where automation needs it. | Implemented |
| NFR-TEST-001 | Deterministic tests and live provider probes MUST be separated and clearly labelled. | Implemented |
| NFR-SEC-007 | Read-only surfaces (graph view, MCP, probe, conventions, ux-report, stuck-card monitor) MUST NOT write repository, lifecycle or board state. | Implemented |
| NFR-SEC-008 | The pipeline guard plugin MUST fail closed on an internal error and MUST NOT make network or subprocess calls. | Implemented |
| NFR-REL-005 | Native rollback MUST restore historical events, counters and active-card sentinels rather than assuming an empty target. | Implemented |
| NFR-AUD-004 | Program obligations MUST retain their source, status and evidence in one ledger. | Implemented |
| NFR-PORT-002 | Graph, decision and advisory analysis MUST work without network access by default. | Implemented |
| NFR-MAINT-003 | Installed skill drift MUST be detectable and repairable from the declared mapping. | Implemented |
| NFR-COMP-003 | Generated CI MUST support the declared python, node and dotnet stacks without guessing versions. | Implemented |
| NFR-USE-002 | Advisory commands MUST NOT alter a gate plan, required check or exit code. | Implemented |
| NFR-TEST-002 | The acceptance suite MUST exercise real browser, database and tenant boundaries rather than mock-only substitutes. | Implemented |

## 9. System invariants

| ID | Invariant | Status |
| --- | --- | --- |
| INV-001 | Only the controller records lifecycle transitions; harnesses and boards submit requests. | Implemented |
| INV-002 | No milestone is verified without independent, measured evidence bound to contract and head. | Implemented |
| INV-003 | No QA admission without complete milestones, a PR and exact-head CI evidence. | Implemented (Linux): SUCCESS needs a credentialed receipt for the exact head. |
| INV-004 | No approval from the author, implementer or same session as the implementer. | Partial: caller-provided names are compared, but controller review identity and session are not authenticated. |
| INV-005 | No release or landing claim across a mismatched head, contract or intended target state. | Partial: landing readback checks a caller-selected target and release relies on recorded CI and review claims. |
| INV-006 | A stale, expired or superseded lease cannot authorize a transition. | Implemented |
| INV-007 | Idempotency keys are payload-bound; replayed events cause no additional spend or transition. | Implemented |
| INV-008 | Protected tests, invariants and security policies cannot be weakened by the implementer. | Partial: protected set and correction requests (#149); equivalent-but-weaker assertions are not detected. |
| INV-009 | Harness receipts remain untrusted claims until controller validation; unauthenticated provenance is refused. | Partial: the OpenCode adapter refuses reviewer receipts, but controller review entry points accept unauthenticated names. |
| INV-010 | Prose, exit code alone or tool success alone never constitute evidence. | Implemented |
| INV-011 | No automatic migration and no live-board mutation. | Implemented |
| INV-012 | Product requirements and visual direction require explicit human approval before dispatch. | Implemented for flagged UI work (#152). |
| INV-013 | Every required requirement and invariant traces to a test and current evidence. | Implemented (#150): release refuses incomplete traceability (`release_traceability_incomplete`). |
| INV-014 | An independent verifier challenges the specification before implementation. | Implemented for schema version 2 contracts (#148). |
| INV-015 | Read-only surfaces remain read-only: no graph view, MCP, probe, advisory or monitor operation writes repository, lifecycle or board state. | Implemented |
| INV-016 | Advisory output never changes a gate plan, required check or exit code. | Implemented |
| INV-017 | A rename is dry-run by default, refuses ambiguity, edits only identifier syntax and verifies its own result. | Implemented |
| INV-018 | A plugin internal error blocks the tool call; an unreadable rule is never an allow. | Implemented |
| INV-019 | A VERIFIED program obligation has reproduced evidence; an unavailable live integration stays NOT_MEASURED. | Implemented |
| INV-020 | Native activation is owner-authorized; shadow mode proves zero legacy mutation before rollout. | Implemented |

## 10. Out of scope

- Content or architecture of applications built with the pipeline, including .NET, PostgreSQL, Testcontainers or Playwright choices. The pipeline may verify those applications, but this SRS does not specify them.
- Production dispatch, unattended merge authority or cutover without explicit owner approval. The controller merges only when `release.enabled` is true, and `apipe run` asks it to only when `release.auto_merge` is true too; with `release.full_suite` it asks only after that workflow succeeded on the exact head (#829).
- Authenticated reviewer or specification-verifier provenance where the harness cannot provide it.
- Authenticated CI when the adapter has no read-only provider credential.
- Automatic migration of Hermes boards or historical records.
- Security certification, ASVS compliance certification or a penetration test.
- A hard latency, throughput or cost SLA.
- Developer-only helpers under `tools/` (function-body checks, unpushed probes, mutation proofs, revendor) as supported runtime interfaces. They are repository development aids.
- `.impeccable/` design-question state and prompts; it is local design-review data, not a pipeline capability.
- The internals and interfaces of third-party harnesses and CI providers beyond the documented calls.
- Production cutover, live board migration or unattended merge authority.

## 11. Traceability

The companion [software test description](std.md) maps requirement groups to test cases. Implemented requirements are covered by deterministic tests and, where applicable, opt-in live probes. Proposed requirements have expected tests but no passing evidence; they MUST remain marked proposed until implemented and demonstrated.

## 12. References

- [Portable lifecycle and adapter contract](portable-lifecycle-contract.md)
- [Portable harness delegation](portable-harness-delegation.md)
- [OpenCode integration](opencode-integration.md)
- [Catalog specification](catalog-spec.md)
- [Comment standard](comment-standard.md)
- [Pipeline 2.0 program](pipeline-v2/program.md)
- [Pipeline 2.0 inventory](pipeline-v2/inventory.md)
- [Pipeline 2.0 testing extension](pipeline-v2/testing-extension.md)
- [Pipeline 2.0 operator runbook](pipeline-v2/operator-runbook.md)
- [Pipeline 2.0 architecture decisions](pipeline-v2/decisions.md)
- [Pipeline 2.0 RFC](pipeline-v2/rfc.md)
- [Feature documentation standard](doc-standard.md)
- Issues: #129, #131, #132, #133, #134, #135, #136, #145, #146, #147, #148, #149, #150, #151, #152
