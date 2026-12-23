---
doc_id: pipeline-v2-p1-testing
kind: reference
title: "P1 candidate testing contract and reproduction"
status: current
covers:
  - tests/v2/test_acceptance_executor.py
file_hashes:
  - 28f35b6c755e tests/v2/test_acceptance_executor.py
fingerprint: sha256:e49c4bcbfadf73f74aab591e94063805ff48fd4a4c7fee9386d6924fd778c2fb
---

# P1 candidate testing contract and reproduction

Status: P1 bootstrap milestone gate satisfied at candidate level; NOT whole-program delivery, PR publication, CI or independent QA. No live runtime or cross-profile installation was performed.

## Commands and scope

- `pnpm install --frozen-lockfile --ignore-scripts`: exact runner/driver install.
- `PLAYWRIGHT_BROWSERS_PATH="$PWD/.apipe/artifacts/pipeline-v2/browsers" pnpm exec playwright install chromium`: install into this candidate's dedicated cache. Executor always uses this directory. On this host the initial invocation without that setting automatically pruned two older shared Playwright-managed browser cache directories; this was unintended and is recorded rather than hidden. No container, live profile, shared DB or listener was changed.
- `uv run pytest tests/v2 -q`: schema, normalization, strategy, artifact, freeze, rebaseline, staged-skill parity and negative-control gate unit tests.
- `uv run python scripts/verify-p1.py`: independent subprocess Cucumber executions, actual browser/PostgreSQL fixture, deliberate faults, staged skill installation/drift/repair verification, classified full-suite discovery, source skill loading and content-addressed receipts.
- `uv run python -m agentic_pipeline.acceptance_executor [--db]`: one real runner execution; local executor receipt only, never a QA/CI certificate.

Artifacts live under `.apipe/artifacts/pipeline-v2/p1-<uuid>/`. Each invocation allocates new fixture names and fresh artifact paths. The script's zero exit certifies only its P1 harness/negative-control/staged-skill subset. The summary explicitly preserves unmeasured accessibility/visual obligations, staged-only skill installation, and later-phase undefined scenarios. Never use the full-suite dry run as meaningful missing-behavior RED.

## Candidate adoption

Authorized named dependencies only: `@cucumber/cucumber` 12.2.0 (published 2025-08-22) and `playwright` 1.56.1 (published 2025-10-17); latest registry values observed during this run were respectively 13.3.0 and 1.64.1. These are intentionally not upgrades to latest. `pnpm-workspace.yaml` enforces minimumReleaseAge 4320 minutes. Exact package versions and integrity hashes are in the 34,088-byte pnpm-lock.yaml; 134 packages were installed (including transitive dependencies), with glob 11.1.0 and uuid 10.0.0 deprecation warnings retained. No assertion/schema/ORM dependency was added; assertions, HTTP, hashing and schemas use platform/stdlib capabilities. Python manifest, frozen uv lock and existing workflows remain unchanged.

Read version-specific Cucumber configuration, World and hooks docs at `https://github.com/cucumber/cucumber-js/tree/v12.2.0/docs`; Playwright ARIA snapshots and tracing at `https://github.com/microsoft/playwright/tree/v1.56.1/docs/src`. Node 24.20.0 runs erasable TypeScript directly; no new transpiler/typechecker is claimed. PostgreSQL uses the existing local postgres image digest recorded in `features/support/fixture.ts`; the owned network-none container exposes no host port. HTTP listens only on a fresh allocated loopback port. Auth is synthetic-session, not live OAuth.

## Evidence-to-skill table

| Skills | Executable evidence / actual refusal |
|---|---|
| foundations, unit | tests/v2 (46 passed): strict IDs/hashes/unknown and missing fields, coverage references, runtime gate error fields, rebaseline change events, staged skill parity |
| integration, security | frozen real PostgreSQL scenario: app-role writes, separate owner readback, tenant-B read/update denial; disabled RLS fails TENANT_READ_ORACLE |
| browser-e2e | actual canonical backend URL and run identity; form submission; 1440/390 innerWidth and no overflow; AX, PNG and trace bytes |
| bdd-acceptance | actual Cucumber happy path; missing persistence fails PERSISTENCE_ORACLE; undefined/pending/skipped/zero/tag exclusion/hook faults rejected |
| foundations, bdd-acceptance | no-op rejected by runtime assertion count; counted true==true oracle deliberately stays green under missing behavior and is rejected as VACUOUS_ORACLE by the negative-control gate |
| accessibility | measured role/name and geometry only; full required layer refuses admission, not a fabricated WCAG pass |
| visual-regression | real screenshots, no reviewed baseline or independent aesthetic verdict; required layer refuses admission |
| all layers | exact strategy/environment/case/skill checks; unit/mock DB/preview/synthetic OAuth substitution rejected; actual artifacts read and hashed; source mutation and corrupt/missing/path-escaping artifacts refused; staged profile install/drift/repair verified |

## Candidate manifest registration and staged verification

Attended operator approval registered all eight testing skills in `.apipe/skills-to-profiles.tsv` at commit `c3cc3e69d1167b7e5172866db4318fe686e65dcf`:

    testing-foundations       software-development backend-worker frontend-worker planner qa-judge
    testing-unit              software-development backend-worker frontend-worker planner qa-judge
    testing-integration       software-development backend-worker frontend-worker planner qa-judge
    testing-browser-e2e       software-development backend-worker frontend-worker planner qa-judge
    testing-bdd-acceptance    software-development backend-worker frontend-worker planner qa-judge
    testing-accessibility     software-development backend-worker frontend-worker planner qa-judge
    testing-visual-regression software-development backend-worker frontend-worker planner qa-judge
    testing-security          software-development backend-worker frontend-worker planner qa-judge

Staged verification (`verify_staged_skills` in `agentic_pipeline.acceptance_executor` and `tests/skills/test_skill_sync.py`, `test_sync_skills_ref.py`, `test_skill_shadow_prune.py`) runs `scripts/sync-skills.sh` against an owned disposable `HERMES_PROFILE_ROOT`:
- initial install exits 0 across all declared skills and plugins;
- `--check --ref HEAD` exits 0 and verifies committed-ref byte parity;
- a deliberate single-byte mutation in a staged testing skill fails `--check --ref HEAD` with exit 1 and `DRIFT`;
- re-running `sync-skills.sh` repairs the mutated staged copy and `--check --ref HEAD` exits 0 again.
Live worker profiles under `~/.hermes/profiles` were not modified.

## Invariant verification methods and required layers (#147)

Each contract invariant (`schema_version` 2) names one `verification` method from a closed vocabulary; an unknown method is refused (`INVALID_FIELD`). `resolve_strategy(..., invariants=...)` unions the layer each method demands, for invariants that name the milestone, with the layers derived from risk and surfaces. Invariants never remove a layer; a contract with no invariants resolves exactly as before.

| Method | Required layer | Notes |
|---|---|---|
| `test` (alias `unit`) | `unit` | always required already |
| `integration` | `integration` | |
| `security` | `security` | |
| `property` (alias `property-based`) | `property-based` | idempotency, round-trips, laws |
| `concurrency` | `concurrency` | leases, fencing, duplicate delivery |
| `recovery` | `recovery` | crash, restart, resume |
| `browser` | `browser-e2e` | |
| `model-checking` | `model-checking` | bounded state-machine exploration |
| `infrastructure-experiment` | `infrastructure-experiment` | disposable infrastructure only |
| `gate`, `review` | none | verified outside the test layers |

`property-based`, `concurrency`, `recovery`, `model-checking` and `infrastructure-experiment` are layers only an invariant can demand; each has a `testing-<layer>` skill. A check demanded by invariants carries `invariant_ids` (sorted), and for those five layers its `case_ids` are the union of the demanding invariants' `case_ids`, so evidence traces back to the invariant that required the layer. Checks not demanded by an invariant omit the field.

Examples (fixtures in `tests/v2/fixtures/invariant_examples.json`, asserted in `tests/v2/test_testing_contracts.py`):

- idempotent write, low risk, `domain`: `property-based` verification gives `unit` + `property-based`.
- concurrent lease, low risk, `domain`: `concurrency` verification gives `unit` + `concurrency`.
- tenant authorization: `security` verification gives `unit` + `security` even at low risk on `domain`.
- crash recovery on `db`: `integration`, `security` (surface rules) + `recovery` + `unit`.

A contract change changes its `contract_sha256`, so evidence recorded against an earlier contract hash no longer matches and the new required layers must be run again.

## Next seams

P1 freezes the initial harness hashes (`harness-freeze.json`) and hands off to P2 (`t_4675f024`). P2 must implement the cohesive `apipe` controller package and CLI entry points, dedicated SQLite append-only journal + materialized state, optimistic revisions, idempotency payload binding, canonical-worktree exclusive leases/fencing, milestone DAG/session packages, independent executor reproduction, and checkpoint/timeout/crash/rc0 recovery, plus bind the `@lifecycle`, `@recovery`, `@leases`, `@contract`, `@evidence`, `@fixtures` Cucumber slices against the real controller. P3 adds QA accounting, exact-head CI waiting and release governor. P4 adds authorized Codex-only model routing and telemetry. P5 runs the native adapter, disposable product replay pilot, shadow comparison and rollback. P6 completes the full Section 18 + QE audit, single PR publication and one comprehensive independent QA review. All program ledger obligations stay `OPEN` or `IN_PROGRESS` until full program verification.
