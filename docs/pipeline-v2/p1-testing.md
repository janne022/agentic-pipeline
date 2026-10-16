# P1 candidate testing contract and reproduction

Status: candidate harness checkpoint, NOT full P1 approval, program delivery, CI or independent QA. No runtime/profile installation was attempted.

## Commands and scope

- `pnpm install --frozen-lockfile --ignore-scripts`: exact runner/driver install.
- `PLAYWRIGHT_BROWSERS_PATH="$PWD/.hermes/artifacts/pipeline-v2/browsers" pnpm exec playwright install chromium`: install into this candidate's dedicated cache. Executor always uses this directory. On this host the initial invocation without that setting automatically pruned two older shared Playwright-managed browser cache directories; this was unintended and is recorded rather than hidden. No container, live profile, shared DB or listener was changed.
- `uv run pytest tests/v2 -q`: schema, normalization, strategy, artifact, freeze and negative-control gate unit tests.
- `uv run python scripts/verify-p1.py`: independent subprocess Cucumber executions, actual browser/PostgreSQL fixture, deliberate faults, classified full-suite discovery, source skill loading and content-addressed receipts.
- `uv run python -m hermes_pipeline.acceptance_executor [--db]`: one real runner execution; local executor receipt only, never a QA/CI certificate.

Artifacts live under `.hermes/artifacts/pipeline-v2/p1-<uuid>/`. Each invocation allocates new fixture names and fresh artifact paths. The script's zero exit certifies only its harness/negative-control subset. The summary explicitly preserves unmeasured accessibility/visual obligations, unresolved skill installation, and later-phase undefined scenarios. Never use the full-suite dry run as meaningful missing-behavior RED.

## Candidate adoption

Authorized named dependencies only: `@cucumber/cucumber` 12.2.0 (published 2025-08-22) and `playwright` 1.56.1 (published 2025-10-17); latest registry values observed during this run were respectively 13.3.0 and 1.64.1. These are intentionally not upgrades to latest. `pnpm-workspace.yaml` enforces minimumReleaseAge 4320 minutes. Exact package versions and integrity hashes are in the 34,088-byte pnpm-lock.yaml; 134 packages were installed (including transitive dependencies), with glob 11.1.0 and uuid 10.0.0 deprecation warnings retained. No assertion/schema/ORM dependency was added; assertions, HTTP, hashing and schemas use platform/stdlib capabilities. Python manifest, frozen uv lock and existing workflows remain unchanged.

Read version-specific Cucumber configuration, World and hooks docs at `https://github.com/cucumber/cucumber-js/tree/v12.2.0/docs`; Playwright ARIA snapshots and tracing at `https://github.com/microsoft/playwright/tree/v1.56.1/docs/src`. Node 24.20.0 runs erasable TypeScript directly; no new transpiler/typechecker is claimed. PostgreSQL uses the existing local postgres image digest recorded in `features/support/fixture.ts`; the owned network-none container exposes no host port. HTTP listens only on a fresh allocated loopback port. Auth is synthetic-session, not live OAuth.

## Evidence-to-skill table

| Skills | Executable evidence / actual refusal |
|---|---|
| foundations, unit | tests/v2: strict IDs/hashes/unknown and missing fields, coverage references, runtime gate error fields |
| integration, security | frozen real PostgreSQL scenario: app-role writes, separate owner readback, tenant-B read/update denial; disabled RLS fails TENANT_READ_ORACLE |
| browser-e2e | actual canonical backend URL and run identity; form submission; 1440/390 innerWidth and no overflow; AX, PNG and trace bytes |
| bdd-acceptance | actual Cucumber happy path; missing persistence fails PERSISTENCE_ORACLE; undefined/pending/skipped/zero/tag exclusion/hook faults rejected |
| foundations, bdd-acceptance | no-op rejected by runtime assertion count; counted true==true oracle deliberately stays green under missing behavior and is rejected as VACUOUS_ORACLE by the negative-control gate |
| accessibility | measured role/name and geometry only; full required layer refuses admission, not a fabricated WCAG pass |
| visual-regression | real screenshots, no reviewed baseline or independent aesthetic verdict; required layer refuses admission |
| all layers | exact strategy/environment/case/skill checks; unit/mock DB/preview/synthetic OAuth substitution rejected; actual artifacts read and hashed; source mutation and corrupt/missing/path-escaping artifacts refused |

## Protected manifest approval prerequisite

The write tool explicitly refused editing `.hermes/skills-to-profiles.tsv` because approval is unavailable in this headless run. It was not retried through another path. Required source manifest declarations are therefore still MISSING. The owner must authorize the protected source change before the existing staged sync/drift checks can pass. Do not install to live profiles.

Proposed rows, for review only (skill, depth, profiles; tab-separated in the real manifest):

    testing-foundations       software-development backend-worker frontend-worker planner qa-judge
    testing-unit              software-development backend-worker frontend-worker planner qa-judge
    testing-integration       software-development backend-worker frontend-worker planner qa-judge
    testing-browser-e2e       software-development backend-worker frontend-worker planner qa-judge
    testing-bdd-acceptance    software-development backend-worker frontend-worker planner qa-judge
    testing-accessibility     software-development backend-worker frontend-worker planner qa-judge
    testing-visual-regression software-development backend-worker frontend-worker planner qa-judge
    testing-security          software-development backend-worker frontend-worker planner qa-judge

After approval, test the existing sync script only against a newly owned disposable profile root, verify committed-ref parity and deliberately changed staged bytes, then leave actual installation for separate authorization. No live cross-profile sync is part of P1.

## Next seams

P1 must still reconcile the complete brief, authorize source manifest rows, execute staged installation/drift tests and bind the initial freeze through a planner-trusted digest. P2 consumes strict declarations and independently reproduced executor receipts in the real journal/session/lease admission boundary; it must not trust a worker-supplied `verified` flag or this script's exit alone. P3 adds authenticated exact-head QA/CI/release. P4 routing/telemetry, P5 native pilot/rollback and P6 final program audit/publication remain open. All program ledger obligations stay OPEN.
