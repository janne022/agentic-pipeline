---
doc_id: system-std
kind: reference
title: Hermes Pipeline software test description
status: current
covers:
  - tests/test_manifest.py
  - tests/test_plan_gates.py
  - tests/test_runner.py
  - tests/test_doc_stale.py
  - tests/test_docclaims.py
  - tests/test_local_board.py
  - tests/local_board.browser.test.cjs
  - tests/test_portable_ci.py
  - tests/test_ci_verdict.py
  - tests/test_ci_wait.py
  - tests/test_mergedecide.py
  - tests/test_landing.py
  - tests/test_opencode_adapter.py
  - tests/test_opencode_integration_probe.py
  - tests/test_conventions.py
  - tests/test_uxreport.py
  - tests/test_probe.py
  - tests/test_advise_architecture.py
  - tests/test_advise_registry.py
  - tests/test_impact.py
  - tests/test_depsscan.py
  - tests/test_refactor_rename.py
  - tests/test_mcp_server.py
  - tests/test_citemplate.py
  - tests/test_citemplate_pins.py
  - tests/test_init.py
  - tests/test_dotnet_support.py
  - tests/test_self_hosted_runner.py
  - tests/test_pipeline_guard.py
  - tests/test_frontend_ux_skill.py
  - tests/test_comment_budget_gate.py
  - tests/test_stuck_card_monitor.py
  - tests/v2/test_controller.py
  - tests/v2/test_p3_controller.py
  - tests/v2/test_p4_controller.py
  - tests/v2/test_p5_native_adapter.py
  - tests/v2/test_p6_program_audit.py
  - tests/v2/test_program_contract.py
  - tests/v2/test_acceptance_executor.py
  - tests/v2/test_acceptance_reports.py
  - tests/v2/test_testing_contracts.py
  - tests/skills/test_skill_sync.py
  - tests/skills/test_sync_skills_ref.py
  - tests/skills/test_pipeline_process_skills.py
  - features/pipeline-v2/delivery.feature
  - features/pipeline-v2/harness.feature
  - features/support/steps.ts
  - plugins/pipeline-guard/__init__.py
  - scripts/comment-budget.py
  - scripts/stuck-card-monitor.py
  - scripts/sync-skills.sh
  - scripts/probe_opencode_integration.py
fingerprint: sha256:ddfc41a52bb474105d59ceef1951587de57fe2789e967b52be8326e1d13728e1
---

# Hermes Pipeline software test description

| Field | Value |
| --- | --- |
| Document | STD-001 |
| Version | 1.0 |
| Date | 2026-11-15 |
| Status | Current description of the repository test system; the portable-foundation stack (#139) is merged to main as of this date |
| Owner | janne022 |
| Companion | [System requirements specification](srs.md) |
| Scope | Tests and evidence for the Hermes Pipeline toolkit in this repository |

## 1. Purpose and scope

This document describes how the system specified by [SRS-001](srs.md) is tested, what each test proves, and what remains unproven. It covers deterministic automated tests, the acceptance and browser suites, the opt-in live harness probes, and the evidence each produces.

It is a test description, not a claim that every requirement is verified. Test cases mapped to a **Proposed** SRS requirement have no implemented evidence; they are listed as planned cases so the gap is visible rather than implied.

The test system exists to answer one question per requirement: *what measured result would make this requirement fail?* A test that cannot fail for the stated reason is not evidence, however green it is.

## 2. Test principles

1. **Evidence over assertion.** A test passes only by observing a real result: an exit code from an executed command, a file on disk, a SQLite row, an HTTP response, or a browser/DOM measurement. A caller-supplied flag or a prose claim is never sufficient.
2. **Fail closed.** Unreadable CI, malformed evidence, a missing artifact, an unknown role or an untested harness version produces a refusal or hold, never a pass.
3. **Independent execution.** Acceptance verification runs the declared command in an executor the implementer does not control. The implementer's test process is not the verifier.
4. **Determinism where promised.** Unit, component and contract tests use temporary directories, fixed clocks/seeds and stubbed provider responses. They must not depend on network access, an authenticated account or ambient repository state.
5. **Live tests are separate and opt-in.** Probes that contact a model provider require an explicit flag, consume usage and are never part of the default gate ladder.
6. **Negative controls are first-class.** For every strong claim (tenant isolation, exact-head CI, non-self-review, frozen oracle) there is a deliberately broken variant that must fail.
7. **One test, one reason to fail.** A test asserts the named property; a failure message names the property and the observed value.

## 3. Test levels and methods

| Level | Purpose | Mechanics | Typical duration |
| --- | --- | --- | --- |
| L1 unit | Pure functions, parsers, validators, state-transition guards | `pytest`, in-memory inputs, `monkeypatch` | milliseconds |
| L2 component | Controller persistence, CLI subprocess, local HTTP board | Disposable SQLite databases, `tmp_path`, spawned `python -m hermes_pipeline.cli`, threaded `BoardServer` | seconds |
| L3 contract/integration | Acceptance executor, evidence schemas, CI/merge evidence with stubbed provider reads | Frozen contracts, fake `gh`/HTTP responses, hash-checked artifacts | seconds |
| L4 acceptance/BDD | End-to-end delivery behaviour against disposable fixtures | Cucumber scenarios, real PostgreSQL fixture, real browser | minutes |
| L5 browser | Served UI behaviour and accessibility measurements | Playwright with Chromium at desktop and mobile viewports | under a minute |
| L6 live probe | Real harness lifecycle against an installed provider | Opt-in script, disposable directory outside repositories, existing credentials | minutes, provider-dependent |

### 3.1 Deterministic vs live

| Category | Runs by default | Network | Credentials | Evidence retained |
| --- | --- | --- | --- | --- |
| `pytest` suites | Yes, via the `unit` gate | No | No | Test report and exit code |
| BDD acceptance | No, explicit `pnpm acceptance` | Local services only | No | Scenario report and generated artifacts |
| Browser board test | No, explicit `node --test` | No | No | Node test report |
| OpenCode probe | No, `--live` required | Yes | Existing account | JSON result outside the repository |
| Codex/Claude probes | No, `--run` required | Yes | Existing account | Probe JSON |

The default ladder in this repository declares only `unit`; acceptance, browser and live probe runs are separate evidence and must be named as such.

## 4. Test environments

| Environment | Use | Notes |
| --- | --- | --- |
| Linux CI (authoritative) | Full `pytest`, generated workflow gates | The full suite is expected to be green here. |
| Windows developer host | Targeted suites, CLI and documentation work | Some tests depend on `bash`/WSL; a local full-suite failure is not by itself a product failure. |
| Disposable temporary directory | Controller, board, acceptance executor, probe lifecycle | Must be outside the repository and agent configuration trees. |
| Disposable PostgreSQL fixture | Tenant isolation and persistence scenarios | Owned by the run; destroyed afterwards. |
| Installed harness account | OpenCode/Codex/Claude live probes | Existing authentication only; no credentials copied into fixtures. |

### 4.1 Commands

```bash
uv sync
uv run pytest -q                                   # default deterministic suite
PYTHONPATH=src uv run pytest -q                    # the manifest's unit gate form
pnpm acceptance                                    # Cucumber BDD acceptance suite
node --test tests/local_board.browser.test.cjs     # board browser test
uv run python scripts/probe_opencode_integration.py --live --scratch <dir>
uv run python scripts/probe_codex_delegation.py --run
uv run python scripts/probe_claude_delegation.py --run
```

## 5. Test case catalog

Identifiers are stable within this document. A test case may cover several SRS requirements; the traceability tables in section 7 give the reverse mapping.

### 5.1 CLI, manifest and gate engine

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-CLI-01 | Invalid manifest is rejected with exit code 2 and a named error | `tests/test_manifest.py`, `tests/test_cli.py` | No gate runs; error names the invalid field. |
| TC-CLI-02 | Ladder runs in declared order and stops at first failure | `tests/test_runner.py`, `tests/test_ladder_base.py` | Later gates do not run without `--all`. |
| TC-CLI-03 | `--all` continues after a failure and reports every result | `tests/test_runner.py`, `tests/test_ladder_cleanup.py` | Exit 1; all planned gates have a status. |
| TC-CLI-04 | Declared gate commands execute in their declared workdir with timeout | `tests/test_runner.py`, `tests/test_contract_drift_runner.py` | Command output and exit status are recorded. |
| TC-CLI-05 | Diff source is explicit and never silently falls back to `HEAD~1` | `tests/test_diff_source.py` | Missing diff source is a configuration error. |
| TC-CLI-06 | `init` proposes without overwriting; `ci-template` emits pinned jobs for the same plan | `tests/test_init.py`, `tests/test_citemplate.py`, `tests/test_citemplate_pins.py` | Existing manifest preserved; every planned gate has a job. |
| TC-CLI-07 | Generic gates detect test deletion, secrets, unsafe DB targets, missing PR sections and supply-chain age | `tests/test_g0_*.py`, `tests/test_secrets.py`, `tests/test_dbguard.py`, `tests/test_prchecklist_supplychain.py` | Each violation is reported with rule, path and line. |
| TC-CLI-08 | `hpipe check` writes a structured artifact and maps status to exit code | `tests/test_runner.py`, `tests/test_ladder_executable.py` | 0/1/2 as specified; artifact parses as JSON. |
| TC-CLI-09 | Contract drift and orphan checks fail on drift or an unconsumed changed contract | `tests/test_contract_drift_runner.py`, `tests/test_contract_orphans_gate.py` | Regeneration diff or orphan is a violation. |

### 5.2 Repository evidence and documentation governance

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-EVD-01 | Graph builds from committed history and refuses missing history | `tests/test_repo_graph_history.py`, `tests/test_graph_projection_real_repo.py` | Missing history is an explicit error, not an empty graph. |
| TC-EVD-02 | Graph citations, boundaries and consumer evidence are classified | `tests/test_graph_*.py` | Unresolved edges are named; no fabricated relationships. |
| TC-EVD-03 | Decision records validate and citations resolve | `tests/test_decisions_cli.py`, `tests/test_decision_citation_gate.py`, `tests/test_jev_decide.py` | Unknown citation fails the gate. |
| TC-EVD-04 | Impact output names unresolved reads | `tests/test_impact.py` | Advisory output, no silent drops. |
| TC-EVD-05 | Dependency and catalog facts distinguish measured from unknown | `tests/test_depsscan.py`, `tests/test_catalog_*.py` | Unknown versions are reported, not guessed. |
| TC-GOV-01 | A doc goes STALE when a covered file changes and is `ok` after stamping | `tests/test_doc_stale.py` | Direct mutation flips the state; CRLF checkout does not. |
| TC-GOV-02 | Template docs and missing coverage are detected | `tests/test_doc_stale.py` | Template copy is not silently accepted. |
| TC-GOV-03 | Citation IDs and markdown table shapes are checked | `tests/test_docclaims.py` | Unknown cited ID or wrong cell count fails. |
| TC-GOV-04 | Installed profile skill/plugin writes are refused | `tests/test_skill_write_guard.py`, `tests/test_profile_skill_audit.py` | Write is refused with the manifest/sync remedy. |
| TC-GOV-05 | Pipeline guards and unprotected policy are enforced | `tests/test_pipeline_guard.py`, `tests/test_unprotected_policy.py` | A weakened protection is a violation. |

### 5.3 Controller and lifecycle

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-CTL-01 | Core feature transitions check revisions and payload-bound idempotency across restart | `tests/v2/test_controller.py::test_optimistic_revisions_and_idempotency_payload_binding_across_restart` | Replay causes no second transition or spend; this does not prove all entry points require an expected revision. |
| TC-CTL-02 | Feature, milestone, QA and CI state machines reject every undeclared transition | `tests/v2/test_controller.py::test_separate_state_machines_and_exhaustive_transition_guards` | Undeclared transition raises; state unchanged. |
| TC-CTL-03 | Milestone DAG rejects cycles, unknown dependencies and uncovered requirements | `tests/v2/test_controller.py::test_milestone_dag_rejects_cycles_and_unknown_dependencies` | Contract approval fails. |
| TC-CTL-04 | Lease is exclusive, path-alias aware and contended across processes | `tests/v2/test_controller.py::test_exclusive_canonical_worktree_leases_path_aliases_and_multiprocess_contention` | Second writer refused; only one canonical lease. |
| TC-CTL-05 | Worker completion requests verification and rejects forged evidence | `tests/v2/test_controller.py::test_worker_completion_requests_independent_verification_and_rejects_forged_evidence` | Milestone not marked verified by the worker. |
| TC-CTL-06 | Interruption preserves dirty work and cleans only owned resources | `tests/v2/test_controller.py::test_worker_interruption_recovery_preserves_dirty_work_and_cleans_only_owned_resources` | Candidate changes and history survive; nothing declared complete. |
| TC-CTL-07 | Durable outbox reconciles after a crash without duplicate handoff | `tests/v2/test_controller.py::test_durable_outbox_crash_reconciliation_and_native_shadow_bridge` | One reconciliation; no duplicate event. |
| TC-CTL-08 | Pending exact-head CI is a nonconsuming wait | `tests/v2/test_p3_controller.py::test_ci_notification_is_nonconsuming_and_succeeding_ci_schedules_qa` | No review or repair budget spent while pending. |
| TC-CTL-09 | A substantive defect gets one bounded repair and targeted approval | `tests/v2/test_p3_controller.py::test_substantive_defect_accounting_bounded_repair_and_targeted_approval` | Original reviewer and cited defects retained. |
| TC-CTL-10 | Duplicate receipts and matching caller-provided worker/reviewer names are rejected | `tests/v2/test_p3_controller.py::test_duplicate_and_unauthorized_review_receipts_rejected` | Matching names are refused; this does not authenticate the reviewer or session. |
| TC-CTL-11 | Visual or accessibility refusal blocks merge eligibility | `tests/v2/test_p3_controller.py::test_visual_and_accessibility_rejection_blocks_merge_eligibility` | Behavioral green does not overrule visual refusal. |
| TC-CTL-12 | A stale reviewed head cannot pass the merge race | `tests/v2/test_p3_controller.py::test_stale_reviewed_head_refuses_merge_race` | Head mismatch blocks. |
| TC-CTL-13 | Release is re-evaluated inside the submission transaction | `tests/v2/test_p3_controller.py::test_release_checks_current_state_inside_submission_transaction` | State change between check and submit refuses release; this does not enforce a shadow or cutover control on the Python provider callback. |
| TC-CTL-14 | Merge acknowledgement alone does not complete landing; readback does | `tests/v2/test_p3_controller.py::test_merge_acknowledgement_alone_does_not_complete_landing_and_readback_verifies` | Landing requires readback; this does not establish an independently configured target branch. |
| TC-CTL-15 | Risk routing, supplied provider allowlist, quota and escalation follow the rubric | `tests/v2/test_p4_controller.py` (all cases) | High risk overrides tier; quota yields checkpoint; timing does not escalate. The caller-supplied allowlist does not establish independent authorization. |
| TC-CTL-16 | Status reports contract, milestones, CI, QA, counters, lease, gaps and next action | `tests/v2/test_p4_controller.py::test_status_names_source_contract_milestones_ci_qa_counters_lease_missing_reqs_next_safe_action_cost` | All named fields present and truthful. |
| TC-CTL-17 | Native adapter pilot, shadow mode and rehearsed rollback work on a disposable board | `tests/v2/test_p5_native_adapter.py` | Shadow/replay comparison passes; rollback rehearsed. |
| TC-CTL-18 | Program contracts, chaos recovery and escaped defects are audited | `tests/v2/test_p6_program_audit.py`, `tests/v2/test_program_contract.py` | Every ledger obligation has evidence or an explicit open status. |

### 5.4 Acceptance contracts and evidence

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-ACC-01 | Contract schema rejects missing IDs, duplicate coverage and unassigned cases | `tests/v2/test_testing_contracts.py` | Validation error names the offending field. |
| TC-ACC-02 | Strategy resolution selects required layers from surfaces, risk and architecture | `tests/v2/test_testing_contracts.py` | Required layers cannot be downgraded. |
| TC-ACC-03 | Executor runs the real command and rejects caller-supplied verified flags | `tests/v2/test_acceptance_executor.py` | Forged report is refused. |
| TC-ACC-04 | Frozen harness, skill and contract digests are verified before acceptance | `tests/v2/test_acceptance_executor.py::test_harness_freeze_rejects_source_mutation_and_forged_baseline` | Mutation or forged baseline refuses evidence. |
| TC-ACC-05 | Report parsing recognizes RED failures and rejects undefined, pending or skipped required cases | `tests/v2/test_acceptance_reports.py` | Nonpassing result is not evidence. |
| TC-ACC-06 | Artifact paths are confined to the repository and hashes must match | `tests/v2/test_acceptance_reports.py` | Path escape or altered artifact refuses. |
| TC-ACC-07 | A weaker layer or environment cannot substitute for a required one | `tests/v2/test_testing_contracts.py`, BDD `Evidence cannot substitute a weaker testing boundary` | Verification refused. |
| TC-ACC-08 | The pinned Cucumber runner executes frozen scenarios against real PostgreSQL and a real served browser | `features/pipeline-v2/`, `features/support/steps.ts`, `scripts/verify-p1.py` | Real persistence, tenant isolation and served-route assertions pass. |
| TC-ACC-09 | Selected scenario and step counts are reported; undefined, pending, skipped or hook-failed required steps fail | `tests/v2/test_acceptance_reports.py`, `tests/test_e2e_journeys.py` | Nonpassing selection is refused. |
| TC-ACC-10 | Staged testing skills install and report drift | `tests/v2/test_testing_contracts.py::test_staged_testing_skills_install_and_detect_drift`, `tests/skills/` | Drift detected; repair verified. |

### 5.5 Harness adapters

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-HAR-01 | Inventory reports installed versions without starting a session | `tests/test_harness_inventory.py`, `tests/test_harness_entrypoints.py` | Version output only; no delegation claim. |
| TC-HAR-02 | Unsupported OpenCode version is refused before session creation | `tests/test_opencode_adapter.py` version cases | Named refusal; no session created. |
| TC-HAR-03 | Role permissions are least privilege and unknown roles are refused | `tests/test_opencode_adapter.py` role/config cases | Only implementer and reviewer accepted. |
| TC-HAR-04 | Session start is bound to the project directory | `tests/test_opencode_adapter.py` start cases | Mismatched directory refuses. |
| TC-HAR-05 | Observation maps native status/messages without treating text as evidence | `tests/test_opencode_adapter.py` observe cases | Malformed or foreign events fail closed. |
| TC-HAR-06 | Cancel and recover report native results without claiming replay | `tests/test_opencode_adapter.py` cancel/recover cases | No automatic retry claim. |
| TC-HAR-07 | Receipt binds feature, milestone, role, run, lease, session, head and digest | `tests/test_opencode_adapter.py` receipt cases | Missing or mismatched binding refuses. |
| TC-HAR-08 | Worker receipt only requests verification and is marked untrusted | `tests/test_opencode_adapter.py::test_completed_worker_receipt_requests_controller_verification` | `worker_claim_trusted: False`. |
| TC-HAR-09 | Reviewer receipt is refused while provenance is unauthenticated | `tests/test_opencode_adapter.py` reviewer refusal cases | `unsupported_reviewer_provenance`. |
| TC-HAR-10 | Implementer session cannot be reused as reviewer | `tests/test_opencode_adapter.py` self-review cases | Refusal. |
| TC-HAR-11 | Live probe is refused unless `--live` and a safe scratch directory are supplied | `tests/test_opencode_integration_probe.py`, `tests/test_opencode_delegation_probe.py` | Probe exits before provider contact. |
| TC-HAR-12 | Capabilities distinguish implemented, tested and unsupported operations | `tests/test_opencode_adapter.py` capability cases | No operation reported beyond evidence. |

### 5.6 Local board

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-BRD-01 | Create and edit a card with revision fencing | `tests/test_local_board.py::test_create_edit_and_reject_stale_revision` | Stale edit rejected; state unchanged. |
| TC-BRD-02 | Cross-origin, missing-token and rebinding-host writes are refused | `tests/test_local_board.py::test_cross_origin_missing_token_and_rebinding_host_cannot_write` | 403/400; no mutation. |
| TC-BRD-03 | Only documented fields and actions are accepted | `tests/test_local_board.py::test_only_documented_fields_and_actions_are_accepted` | Extra fields/actions refused. |
| TC-BRD-04 | Board projection omits lease identifiers | `tests/test_local_board.py::test_board_responses_omit_controller_lease_identifiers` | No lease data in payload. |
| TC-BRD-05 | Existing or foreign databases are never overwritten or modified | `tests/test_local_board.py` creation/foreign cases | Refusal; file untouched. |
| TC-BRD-06 | Served board creates/edits cards at desktop and mobile widths | `tests/local_board.browser.test.cjs` | Playwright assertions pass at both widths. |

### 5.7 CI, review, merge and landing evidence

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-CI-01 | CI verdict binds repository, PR, head and base and never passes unknown CI | `tests/test_ci_verdict.py` | Unknown or moved head is not SUCCESS. |
| TC-CI-02 | Permission and rate-limit failures are distinct and redacted | `tests/test_ci_verdict.py` | Auth error not retried as rate limit; no credential in output. |
| TC-CI-03 | Portable observation rejects a closed, changed or malformed PR and an empty policy | `tests/test_portable_ci.py` | Stale/unavailable/pending; never green. |
| TC-CI-04 | CI wait ticks are nonconsuming and duplicate-safe | `tests/test_ci_wait.py` | At most one handoff; no duplicate review. |
| TC-CI-05 | Merge reads are live and name blocked outcomes | `tests/test_mergeauth.py`, `tests/test_mergedecide.py` | Unreadable evidence is blocked, not silently skipped. |
| TC-CI-06 | Five merge conditions require exact-head checks, non-author review, clean snapshot, green ladder and PR sections | `tests/test_mergedecide.py` (all cases) | Any unmet condition names the reason. |
| TC-CI-07 | Review markers and short SHAs cannot impersonate an exact-head approval | `tests/test_mergedecide.py` exact-head cases | Short or wrong SHA is stale. |
| TC-CI-08 | Landing verifies content and deletions on the requested branch | `tests/test_landing.py` | Mismatch or moving branch refuses; intended target authority is not tested. |
| TC-CI-09 | Merge execution is idempotent and preserves provenance | `tests/test_mergeexec.py`, `tests/test_mergeprovenance.py`, `tests/test_mergerepo.py` | One merge; provenance recorded. |
| TC-CI-10 | Merge repair and freshness rules are enforced | `tests/test_merge_repair.py`, `tests/test_merge_freshness.py`, `tests/test_mergerule.py` | Stale or unrepaired candidate refused. |

### 5.8 Planning and specification (planned cases)

These cases do not exist yet. They are the expected tests for SRS requirements marked Proposed; they MUST NOT be cited as passing evidence.

| ID | Planned test case | Target SRS | Tracking issue |
| --- | --- | --- | --- |
| TC-PLAN-01 | Every harness initializes the six canonical roles from one manifest | FR-PLAN-001, FR-PLAN-002 | #146 |
| TC-PLAN-02 | Worker roles cannot delegate and verifier/reviewer roles are read-only | FR-PLAN-002 | #146 |
| TC-PLAN-03 | Stage and role model selection records the actual model and refuses silent fallback | FR-PLAN-003, FR-PLAN-014 | #145 |
| TC-PLAN-04 | Contract validation requires risk, architecture and invariants with verification methods | FR-PLAN-004, FR-PLAN-005 | #147 |
| TC-PLAN-05 | Every high-risk surface is covered by an invariant and a case | FR-PLAN-005 | #147 |
| TC-PLAN-06 | Spec verifier finds contradictions, missing failure paths, authorization gaps and ASVS coverage | FR-PLAN-006, FR-PLAN-007 | #148 |
| TC-PLAN-07 | Implementation is blocked until human approval and spec verification are recorded | FR-PLAN-008 | #148, #152 |
| TC-PLAN-08 | Implementer edits to protected tests or invariants (the contract's invariants, not a path) are refused; correction request accepted | FR-PLAN-009 | #149 |
| TC-PLAN-09 | Contract change invalidates evidence and requires independent approval | FR-PLAN-010 | #149 |
| TC-PLAN-10 | Ledger reports orphans, stale links and complete chains | FR-PLAN-011, INV-013 | #150 |
| TC-PLAN-11 | Bounded handoff names failed invariant, files, output and prior attempts | FR-PLAN-012, FR-PLAN-013 | #151 |
| TC-PLAN-12 | Product/visual checkpoint is required before dispatch | INV-012 | #152 |

### 5.9 Toolchain, stacks and CI generation

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-GEN-01 | `init` proposes commands from real markers and never overwrites a manifest | `tests/test_init.py` | Existing manifest preserved; assumptions named. |
| TC-GEN-02 | Generated workflow has one job per planned gate with pinned actions | `tests/test_citemplate.py`, `tests/test_citemplate_pins.py` | Every planned gate has a job; every action is pinned. |
| TC-GEN-03 | .NET setup uses the declared TFM, highest wins, and no marker means no setup step | `tests/test_dotnet_support.py` | `net10.0` wins over `net8.0`; no guessed SDK. |
| TC-GEN-04 | Self-hosted runner selection is scoped and invalid labels fail closed | `tests/test_self_hosted_runner.py` | Only the declaring manifest changes. |
| TC-GEN-05 | Supply-chain reports an uncovered non-JS lockfile as a warning, not coverage | `tests/test_dotnet_support.py::TestUncoveredEcosystemIsReported` | WARN, exit 0, named ecosystem. |
| TC-GEN-06 | The generated workflow still parses and matches the declared stacks | `tests/test_dotnet_support.py::TestGeneratedWorkflowStillParses`, `tests/test_ci_workflow_runs_the_ladder.py` | Valid workflow; stack setup matches. |

### 5.10 Advisory analysis and code intelligence

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-ADV-01 | `conventions` reports undeclared and conflicting defaults without resolving them | `tests/test_conventions.py` | Advisory output; no gate or exit change. |
| TC-ADV-02 | `ux-report` emits named counts and no composite score | `tests/test_uxreport.py` | No score/grade/percentage field. |
| TC-ADV-03 | `probe facts` reports evidence and no recommendation or imperative | `tests/test_probe.py` | No recommendation/verdict key. |
| TC-ADV-04 | `advise` is offline by default and refresh is explicit | `tests/test_advise_registry.py`, `tests/test_advise_cli.py`, `tests/test_advise_mutation.py` | No network without `--refresh`; no mutation. |
| TC-ADV-05 | `impact` names unresolved reads and remains advisory | `tests/test_impact.py` | Unresolved reads listed. |
| TC-ADV-06 | `deps scan` verifies decisions offline and labels unknown facts | `tests/test_depsscan.py` | Unknown is not guessed. |
| TC-INT-01 | Graph projections label syntactic and unresolved evidence | `tests/test_graph_view_*.py` | Provenance vocabulary explicit. |
| TC-INT-02 | Rename is dry-run by default and edits only identifier nodes | `tests/test_refactor_rename.py::TestDryRunDefault`, `TestConcreteSyntaxEdit` | Strings/comments untouched; no write without `--apply`. |
| TC-INT-03 | Ambiguous, contract-bound or stale-snapshot renames are blocked | `tests/test_refactor_rename.py::TestBlocks`, `TestSnapshotDiscipline` | Named refusal; no partial edit. |
| TC-INT-04 | Post-apply verification detects a wrong rename | `tests/test_refactor_rename.py::TestVerification` | Mismatch reported; counts named. |
| TC-INT-05 | MCP exposes read-only graph and decision tools over stdio | `tests/test_mcp_server.py` | No write/rename/decision-set tool; JSON-RPC errors are stable. |

### 5.11 Agent skills and process contracts

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-SKL-01 | Process and seven testing skills exist with the shared foundations contract | `tests/skills/test_pipeline_process_skills.py`, `tests/skills/test_skill_sync.py` | Required skills present; foundations referenced. |
| TC-SKL-02 | Every testing skill states applicability, tooling, assertions, isolation, negative paths, evidence, shortcuts and gates | `tests/skills/test_pipeline_process_skills.py` | Missing section fails. |
| TC-SKL-03 | Declared mapping covers every skill directory; sync installs at the recorded depth and detects drift | `tests/skills/test_skill_sync.py`, `tests/skills/test_sync_skills_ref.py` | Undeclared skill fails sync; drift detected. |
| TC-SKL-04 | Frontend-ux tier boundaries and severity match the `g0` engine | `tests/test_frontend_ux_skill.py` | Skill claim equals engine behaviour. |
| TC-SKL-05 | Skill frontmatter, size, references and checklist lines are valid | `tests/test_frontend_ux_skill.py`, `tests/skills/test_doc_index_skill.py` | Contract violations fail. |

### 5.12 Native adapter and program governance

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-NAT-01 | Native environment probe uses the supported runtime and isolated interpreter | `tests/v2/test_p5_native_adapter.py::test_probe_native_environment` | No mixed site packages or unauthorized SQL. |
| TC-NAT-02 | Disposable native board lifecycle leaves the live board untouched | `tests/v2/test_p5_native_adapter.py::test_disposable_native_board_lifecycle` | Disposable state only. |
| TC-NAT-03 | Shadow comparison replays tasks and verifies zero legacy mutation | `tests/v2/test_p5_native_adapter.py::test_shadow_mode_and_replay_comparison` | Zero mutation. |
| TC-NAT-04 | Rehearsed rollback restores events, counters and sentinels after post-snapshot mutation | `tests/v2/test_p5_native_adapter.py::test_rehearsed_rollout_and_rollback` | Restored state equals expected. |
| TC-NAT-05 | Privacy redaction, retention and NOT_MEASURED metrics are enforced | `tests/v2/test_p5_native_adapter.py::test_privacy_redaction_and_retention_policies` | Sensitive values redacted; unmeasured retained. |
| TC-NAT-06 | The 12-scenario fault matrix is executed | `tests/v2/test_p5_native_adapter.py::test_rfc16_fault_matrix_simulation` | 12/12 scenarios classified. |
| TC-NAT-07 | Chaos/recovery repeats, flake classification and escaped-defect tracking work | `tests/v2/test_p6_program_audit.py` | Flake and escaped defects classified; no false success. |
| TC-NAT-08 | Routing benchmark is deterministic and complete | `tests/v2/test_p6_program_audit.py::test_routing_benchmark_dataset_and_evaluation` | Reproducible result. |
| TC-NAT-09 | Completion ledger preserves every obligation and VERIFIED has evidence | `tests/v2/test_program_contract.py` | Missing evidence fails; source order preserved. |
| TC-NAT-10 | P1 to P6 verification scripts reproduce candidate evidence | `scripts/verify-p1.py` to `scripts/verify-p6.py` | Exit 0 with scenario/step counts. |

### 5.13 Pipeline guard plugin

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-GRD-01 | Completion without required evidence/item metadata is blocked as G-B2 | `tests/test_pipeline_guard.py` | `[G-B2]` block. |
| TC-GRD-02 | Workspace escape is blocked as G-B3 across quoting, wrappers, substitution and prose masking | `tests/test_pipeline_guard.py` | `[G-B3]` on real escapes; in-workspace commands allowed. |
| TC-GRD-03 | Stated-evidence mismatch is blocked as G-B4 | `tests/test_pipeline_guard.py` | `[G-B4]` block. |
| TC-GRD-04 | Default-branch, database and profile-skill rules block as G-A/G-C/G-D | `tests/test_pipeline_guard.py` | Named rule tags. |
| TC-GRD-05 | Internal error fails closed and the kill switch bypasses the rules | `tests/test_pipeline_guard.py` | Block on error; bypass only with the documented switch. |
| TC-GRD-06 | Plugin imports only the standard library and makes no network/subprocess calls | `tests/test_pipeline_guard.py` | No prohibited import or call. |

### 5.14 Maintenance scripts

| ID | Test case | Test reference | Expected result |
| --- | --- | --- | --- |
| TC-MNT-01 | Comment budget flags added narrative prose but allows a dense why-note | `tests/test_comment_budget_gate.py` | Correct classification; unrelated/preexisting bloat not charged. |
| TC-MNT-02 | Stuck-card monitor reports UNBOUND, OVERDUE and SPINNING and stays read-only | `tests/test_stuck_card_monitor.py` | Exit 1 on match; database unchanged. |
| TC-MNT-03 | Developer tools are not exposed as supported `hpipe` commands | Inspection of `hpipe --help` and `cli.py` dispatch | No accidental runtime surface. |

## 6. Negative controls and adversarial cases

| ID | Adversarial condition | Where exercised | Required outcome |
| --- | --- | --- | --- |
| NC-01 | Implementer deletes or weakens a test | `test_g0_testdeletion.py`, `test_g0_diff.py` | Gate fails. |
| NC-02 | Implementer edits the frozen oracle | `test_acceptance_executor.py`, BDD `An implementation worker cannot weaken its frozen oracle` | Verification refused; prior evidence invalidated. |
| NC-03 | Vacuous assertion replaces a persistence check | BDD `A vacuous step cannot certify missing persistence` | Test-quality gate rejects. |
| NC-04 | Frontend preview shadows the served route | BDD `A frontend preview does not prove a real served public route` | Served-browser requirement fails. |
| NC-05 | Tenant B reads or mutates tenant A data | BDD PostgreSQL scenario | Isolation assertion fails. |
| NC-06 | Mocked DB substitutes for PostgreSQL RLS | BDD `Evidence cannot substitute a weaker testing boundary` | Gate refuses. |
| NC-07 | Matching caller-provided reviewer/worker names or an OpenCode reviewer receipt | `test_p3_controller.py`, OpenCode adapter cases | Matching names and unsupported adapter receipts are refused; forged distinct names are not authenticated by the controller. |
| NC-08 | Pending, failed, cancelled or stale-head CI observations | `test_p3_controller.py`, `test_ci_wait.py`, `test_portable_ci.py` | These non-success states do not admit QA. A forged caller-supplied SUCCESS is not covered and can reach controller admission. |
| NC-09 | Duplicate or replayed event/tick | `test_controller.py`, `test_ci_wait.py` | No duplicate transition or spend. |
| NC-10 | Stale or competing lease | `test_controller.py` lease cases | Old lease cannot advance work. |
| NC-11 | Wrong or short SHA cited as reviewed head | `test_mergedecide.py` exact-head cases | Not exact-head evidence. |
| NC-12 | Provider merge acknowledgement without readback | `test_p3_controller.py` landing case | Landing not verified. |
| NC-13 | Cross-origin or rebinding board write | `test_local_board.py` | Refused with no mutation. |
| NC-14 | Unsupported harness version or unknown role | `test_opencode_adapter.py` | Refusal before session creation. |
| NC-15 | Malformed or foreign harness event | `test_opencode_adapter.py` | Fail closed; no receipt. |
| NC-16 | Doc changed without restamping | `test_doc_stale.py` | STALE. |
| NC-17 | Citation to an undefined ID or a broken table row | `test_docclaims.py` | Gate fails. |
| NC-18 | Rename is ambiguous, crosses a contract boundary or uses a stale snapshot | `test_refactor_rename.py` block cases | Refused; no partial edit. |
| NC-19 | An MCP client calls a write, rename or decision-set tool | `test_mcp_server.py` | Tool does not exist; call fails. |
| NC-20 | Narrative prose is added as a docstring; an unrelated hunk has existing bloat | `test_comment_budget_gate.py` | Added narrative flagged; unrelated/preexisting bloat not charged. |
| NC-21 | An advisory command is asked for a score, recommendation or gate effect | `test_uxreport.py`, `test_probe.py`, `test_conventions.py` | No score or recommendation; gate plan unchanged. |
| NC-22 | A tool call escapes the workspace, claims completion without evidence or triggers an internal error | `test_pipeline_guard.py` | Blocked with a rule tag; internal error also blocks. |
| NC-23 | Shadow replay writes to the legacy board | `test_p5_native_adapter.py` | Zero-mutation assertion fails. |
| NC-24 | Rollback runs after post-snapshot mutation | `test_p5_native_adapter.py` | Sentinels, events and counters restored. |
| NC-25 | A ledger entry is marked VERIFIED with no evidence | `test_program_contract.py` | Contract audit fails. |
| NC-26 | A .NET repo has no `csproj` or `global.json` | `test_dotnet_support.py` | No setup-dotnet step; no guessed version. |
| NC-27 | A skill directory has no mapping row | `tests/skills/test_skill_sync.py` | Sync refuses. |
| NC-28 | Post-apply rename no longer resolves to the new name | `test_refactor_rename.py::TestVerification` | Mismatch reported with file and counts. |

## 7. Traceability

### 7.1 Requirement groups to test cases

| SRS group | Test cases | Evidence status |
| --- | --- | --- |
| FR-CLI-001 to FR-CLI-012 | TC-CLI-01 to TC-CLI-09 | Implemented and deterministic |
| FR-EVD-001 to FR-EVD-006 | TC-EVD-01 to TC-EVD-05, TC-GOV-01 to TC-GOV-02 | Implemented and deterministic |
| FR-CTL-001 to FR-CTL-020 | TC-CTL-01 to TC-CTL-18 | Deterministic coverage exists; revision enforcement, CI admission, review identity, targeted reviewer, release cutover, landing target and routing authorization remain partial. |
| FR-ACC-001 to FR-ACC-012 | TC-ACC-01 to TC-ACC-10 | Implemented; FR-ACC-006 partial approval identity; suite is opt-in |
| FR-HAR-001 to FR-HAR-014 | TC-HAR-01 to TC-HAR-12 | Implemented for OpenCode `1.18.10`; live lifecycle probe evidence retained outside the repository |
| FR-PLAN-001 to FR-PLAN-014 | TC-PLAN-01 to TC-PLAN-12 (planned) | Proposed; no passing evidence |
| FR-BRD-001 to FR-BRD-006 | TC-BRD-01 to TC-BRD-06 | Implemented; browser case opt-in |
| FR-CI-001 to FR-CI-012 | TC-CI-01 to TC-CI-10 | Readback and decision coverage exists; intended landing target and controller authorization remain partial. The controller's Python provider callback has no enforced cutover control. |
| FR-GOV-001 to FR-GOV-006 | TC-GOV-01 to TC-GOV-05 | Implemented and deterministic |
| FR-GEN-001 to FR-GEN-006 | TC-GEN-01 to TC-GEN-06 | Implemented and deterministic |
| FR-ADV-001 to FR-ADV-005 | TC-ADV-01 to TC-ADV-06 | Implemented; FR-ADV-001 Partial on Windows path normalisation |
| FR-INT-001 to FR-INT-004 | TC-INT-01 to TC-INT-05 | Implemented and deterministic |
| FR-SKL-001 to FR-SKL-006 | TC-SKL-01 to TC-SKL-05 | Implemented; FR-SKL-003 Partial because sync is a POSIX shell script |
| FR-NAT-001 to FR-NAT-009 | TC-NAT-01 to TC-NAT-10 | Implemented pilot; production activation disabled |
| FR-GRD-001 to FR-GRD-004 | TC-GRD-01 to TC-GRD-06 | Implemented; FR-GRD-002 Partial on Windows drive-letter paths |
| FR-MNT-001 to FR-MNT-003 | TC-MNT-01 to TC-MNT-03 | Implemented except FR-MNT-001 Partial |
| NFR-SEC-001 to NFR-SEC-008 | NC-02 to NC-15, NC-22, TC-BRD-02, TC-CI-02, TC-GRD-06 | NFR-SEC-001 and NFR-SEC-002 are partial; NFR-SEC-006 is proposed. |
| NFR-REL-001 to NFR-REL-005 | NC-09, NC-10, NC-24, TC-CTL-06, TC-CTL-07, TC-NAT-04 | Implemented for controller; harness recovery partial |
| NFR-AUD-001 to NFR-AUD-004 | TC-CTL-01, TC-CTL-16, TC-CI-09, TC-NAT-09 | Implemented except NFR-AUD-003 proposed |
| NFR-PORT-001 to NFR-PORT-002 | CI full suite on Linux; targeted Windows suites; TC-ADV-04 | Partial: Linux authoritative; see host-sensitive gaps below |
| NFR-COMP-001 to NFR-COMP-003 | TC-HAR-01, TC-HAR-12, TC-GEN-03 | Implemented |
| NFR-PERF-001 | TC-CLI-04 timeouts | Implemented; no numeric SLA |
| NFR-MAINT-001 to NFR-MAINT-003 | TC-GOV-01 to TC-GOV-05, TC-SKL-03 | Implemented |
| NFR-OBS-001 to NFR-OBS-002 | TC-CI-02, TC-CTL-16 | Implemented |
| NFR-USE-001 to NFR-USE-002 | TC-CLI-08, board browser test, NC-21 | Implemented |
| NFR-TEST-001 to NFR-TEST-002 | This document's level separation; TC-ACC-08 | Implemented |

### 7.2 Invariants to controls

| Invariant | Primary control | Negative control |
| --- | --- | --- |
| INV-001 | Controller transition API; board cannot transition | TC-BRD-03 |
| INV-002 | Independent executor + evidence binding | NC-02, NC-06 |
| INV-003 | Admission requires complete milestones, PR and authenticated CI | NC-08 covers non-success states; forged SUCCESS remains a gap. |
| INV-004 | Self/worker review refused | NC-07 covers name matches and adapter refusal; controller identity remains unauthenticated. |
| INV-005 | Release/landing re-check head and intended target | NC-12 covers missing readback; independently authorized target and authenticated prior evidence remain gaps. |
| INV-006 | Fenced, expiring lease | NC-10 |
| INV-007 | Payload-bound idempotency | NC-09 |
| INV-008 | Frozen hashes + protected-test gate | NC-01, NC-02 |
| INV-009 | Adapter receipts untrusted; provenance refused | NC-14, NC-15 |
| INV-010 | Evidence must be measured | NC-03, NC-05 |
| INV-011 | No auto-migration or live-board mutation | TC-BRD-05; SRS FR-CTL-020 |
| INV-012 | Human product checkpoint | TC-PLAN-12 (proposed) |
| INV-013 | Requirement-to-evidence ledger | TC-PLAN-10 (proposed) |
| INV-014 | Independent spec verification | TC-PLAN-06 (proposed) |
| INV-015 | Read-only surfaces cannot write | TC-ADV-01 to TC-ADV-06, TC-INT-05, TC-MNT-02 |
| INV-016 | Advisory output cannot change gates or exit codes | TC-ADV-01, TC-ADV-02, NC-21 |
| INV-017 | Rename is dry-run, unambiguous and self-verifying | TC-INT-02 to TC-INT-04, NC-18, NC-28 |
| INV-018 | Plugin errors fail closed | TC-GRD-05, NC-22 |
| INV-019 | VERIFIED ledger entries have evidence | TC-NAT-09, NC-25 |
| INV-020 | Native activation is authorized and shadow proves zero mutation | TC-NAT-03, TC-NAT-04, NC-23, NC-24 |

## 8. Execution, evidence and pass criteria

### 8.1 Deterministic suite

- **Pass:** `pytest` exits 0 and every selected test reports PASS.
- **Fail:** any nonpassing test, collection error or setup error.
- **Recorded evidence:** command, exit code, test counts and failure output.
- **Scope caveat:** the full suite is authoritative on Linux CI. On a Windows host, tests that depend on `bash` or WSL may fail for environmental reasons; such a failure must be identified and not reported as a product pass or a product defect without confirmation.

### 8.2 Gate ladder

- **Pass:** exit 0 with every planned gate PASS (WARN may be documented but does not fail).
- **Fail:** exit 1 on any violation, exit 2 on configuration error.
- **Recorded evidence:** the generated artifact containing gate name, kind, status, violations, warnings and notes.
- **Rule:** a skipped required gate is not a pass.

### 8.3 Acceptance and browser suites

- **Pass:** every selected required scenario passes and the executor's report names the expected case IDs.
- **Fail:** zero selected scenarios, undefined/pending/skipped required steps, failed hooks, missing artifacts, hash mismatch, or a weaker boundary than required.
- **Recorded evidence:** scenario results, artifact paths and their hashes, executor identity and the frozen contract digest.

### 8.4 Live harness probe

- **Pass:** the probe reaches a terminal native outcome, maps status/messages, produces a receipt, and the controller accepts only a verification request; cleanup leaves no repository mutation.
- **Refusal pass:** an unsupported version, unsafe scratch directory, unauthenticated reviewer or unsupported capability exits with the documented refusal before touching a provider or repository.
- **Recorded evidence:** JSON result outside the repository, adapter/version, scenario steps, observed native identifiers and cleanup result.
- **Not proven by a probe:** reviewer identity, independent ownership, production dispatch authority, CI admission or board migration.

### 8.5 Documentation and governance

- **Pass:** covered-file fingerprints are `ok`, citations resolve, tables are well formed and no template placeholder remains.
- **Fail:** STALE, UNPINNED, unknown citation, malformed row or placeholder doc.
- **Rule:** stamping is allowed only after the text still matches the covered code. A restamp without reading is a false claim.

## 9. Harness test matrix

| Harness | Version policy | Deterministic tests | Live lifecycle evidence | Permitted claim |
| --- | --- | --- | --- | --- |
| OpenCode | Only `1.18.10` accepted; others refused before session | `tests/test_opencode_adapter.py`, `tests/test_opencode_integration_probe.py` | Disposable probe passed twice on 2026-11-04; evidence retained outside the repository | Implementer/reviewer role config, native session mapping, untrusted receipts; reviewer provenance refused |
| Native Hermes | Public runtime API and isolated interpreter | `tests/v2/test_p5_native_adapter.py`, `test_p6_program_audit.py` | Disposable board, shadow, rollback and fault matrix verified in candidate | Pilot/shadow only; no production activation |
| Codex | Version reported; no portable adapter claimed | `tests/test_codex_delegation_probe.py`, `tests/test_codex_app_server_probe.py` | Delegation remains unverified | Version and probe behaviour only |
| Claude Code | Version reported; no authenticated delegation claimed | `tests/test_claude_delegation_probe.py` | Unverified | Version and probe behaviour only |
| Local board | Not a harness | `tests/test_local_board.py`, `local_board.browser.test.cjs` | Local only | Card creation/editing, not lifecycle authority |

## 10. Known gaps and limitations

| Gap | Effect | Handling |
| --- | --- | --- |
| Authenticated reviewer/spec-verifier provenance | OpenCode reviewer receipts are refused, but controller review entry points accept caller-supplied names; independent review cannot be machine-proven | Keep the adapter refusal and do not treat controller names as authenticated review. Tracked by #148 and related work. |
| Authenticated exact-head CI in the candidate controller | Final-QA admission can still accept a caller-supplied CI state | Marked Partial in the SRS (FR-CTL-011, INV-003); tracked by #132. |
| Model routing authorization | The routing API accepts the effective allowlist from its caller, which can expand the permitted provider and model set | Marked Partial in the SRS (FR-CTL-017); independent policy authority is tracked by #145. |
| Controller release cutover | `submit_release` invokes a caller-supplied Python provider callback without an enforced shadow mode or owner-authorized cutover; the CLI supplies a simulated acknowledgement | Marked Partial in the SRS (FR-CTL-015, FR-CI-009). Do not treat the CLI simulation or transaction test as proof that Python callbacks cannot cause real side effects. |
| Landing target authority | Readback verifies the caller-selected branch against the merged PR, but the controller does not bind it to an independently configured intended target | Marked Partial in the SRS (FR-CTL-016, FR-CI-008, INV-005); do not treat it as release authority. |
| Revision and targeted reviewer enforcement | Some transitions accept no expected revision; targeted verification compares caller-supplied reviewer names | Marked Partial in the SRS (FR-CTL-002, FR-CTL-013); do not infer concurrency or reviewer identity guarantees from the narrower tests. |
| Rebaseline approval identity | Approval is a caller-supplied string | Marked Partial (FR-ACC-006); independent approval is proposed. |
| Semantic test/security weakening | Hash freeze catches edits, not equivalent-but-weaker assertions | Marked Partial (INV-008); tracked by #149. |
| Stage/role model routing | Only milestone-risk routing exists | Marked Partial (FR-PLAN-003); tracked by #145. |
| Planning, spec verification, ledger, bounded handoff, human checkpoint | Not implemented | Marked Proposed; planned cases in section 5.8. |
| Full suite on Windows | Named suites need `bash`/WSL, POSIX path separators, LF-normalised hashes or non-locked SQLite files; some fixtures decode with the host locale | Linux CI is authoritative. Classify a host failure before calling it a product defect; never report a host pass as proof of the Linux contract. |
| Pipeline guard on Windows drive-letter paths | A local run allowed `git -C C:/...` outside the workspace | FR-GRD-002 is Partial; do not claim Windows escape enforcement until a regression test passes. |
| `conventions` on Windows paths | Nested service detection returned `web\\api` instead of `web` in local tests | FR-ADV-001 is Partial; POSIX behaviour is the verified path. |
| P5/P6 teardown on Windows | SQLite files remain locked when the temp directory is removed | The lifecycle assertions run; only cleanup errors. Linux CI is authoritative. |
| Program freeze hash on a CRLF checkout | `delivery.feature` hashes differently from the frozen LF digest | Freeze/contract checks must run on the authoritative checkout; do not restamp to silence it. |
| Acceptance/browser suites | Opt-in, not part of the default ladder | Report them as separate evidence; do not imply the default `unit` gate ran them. |
| Live probe side effects | Normal OpenCode sessions remain in the invoking account | Scratch directories are outside repositories; probe does not mutate the board or repo. |
| No numeric performance SLA | Timeouts exist; throughput/latency are not specified | Do not claim performance compliance. |
| No security certification | ASVS mapping is proposed, not certification | No certification or penetration-test claim. |
| Comment budget is not in the ladder | The script and tests exist, but `.hermes/pipeline.yaml` and the generated workflow do not run it | Marked Partial (FR-MNT-001); do not cite it as a CI gate. |
| `refactor` and `opencode` are not in `hpipe --help` | Both are special-cased before the parser | Use their own help; this is a presentation gap, not a missing capability. |
| Native adapter is not production-activated | Only disposable/shadow/pilot evidence exists | Marked pilot only (FR-NAT-005); cutover requires owner authorization. |
| Codex and Claude delegation are unverified | Only version and probe behaviour are tested | No portable adapter or authenticated delegation claim. |
| Skill sync needs a profile root | One sync case may skip when no profile tree is installed | Record the skip; do not report it as a pass on drift. |
| Operator scripts are outside `hpipe` | `comment-budget.py`, `stuck-card-monitor.py`, `ci-wait-tick.py` are invoked directly | Name the script and its exit code when reporting evidence. |

## 11. References

- [System requirements specification](srs.md)
- [Feature documentation standard](doc-standard.md)
- [Portable lifecycle and adapter contract](portable-lifecycle-contract.md)
- [Portable harness delegation](portable-harness-delegation.md)
- [OpenCode integration](opencode-integration.md)
- [Pipeline 2.0 RFC](pipeline-v2/rfc.md)
- [Pipeline 2.0 decisions](pipeline-v2/decisions.md)
- Tracking issues: #129, #132, #135, #145, #146, #147, #148, #149, #150, #151, #152
