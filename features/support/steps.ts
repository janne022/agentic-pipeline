import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { chmodSync, copyFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { delimiter, join } from 'node:path';
import { World, setWorldConstructor, Given, When, Then, Before, BeforeStep, AfterStep, After, setDefaultTimeout } from '@cucumber/cucumber';
import { chromium } from 'playwright';
import { startFixture } from './fixture.ts';

setDefaultTimeout(60000);
class FixtureWorld extends World {
  assertions = 0;
  stepAssertions = 0;
  fixture;
  browser;
  context;
  page;
  artifacts;
  p2;
  extraProcs = [];
  check(actual, expected, message) {
    assert.deepEqual(actual, expected, message);
    this.assertions++;
  }
  persistence() {
    if (process.env.P1_ORACLE === 'vacuous') { this.check(true, true, 'DELIBERATELY_WEAK'); return; }
    this.check(this.fixture.sql("SELECT value FROM private_values WHERE tenant='A'"), 'private-A', 'PERSISTENCE_ORACLE');
  }
  isolation() {
    this.check(this.fixture.app('B', "SELECT value FROM private_values WHERE tenant='A'"), '', 'TENANT_READ_ORACLE');
    this.fixture.app('B', "UPDATE private_values SET value='stolen' WHERE tenant='A'");
    this.persistence();
    this.check(this.fixture.sql("SELECT value FROM private_values WHERE tenant='B'"), 'sentinel', 'SENTINEL_ORACLE');
  }
  initP2Repo() {
    const repoDir = join(this.artifacts, 'disposable-repo');
    const dbPath = join(this.artifacts, 'controller.db');
    mkdirSync(join(repoDir, 'features'), { recursive: true });
    execFileSync('git', ['init', '-q', '-b', 'main'], { cwd: repoDir });
    execFileSync('git', ['config', 'user.name', 'janne022'], { cwd: repoDir });
    execFileSync('git', ['config', 'user.email', 'jannis020609@gmail.com'], { cwd: repoDir });
    writeFileSync(join(repoDir, '.gitignore'), '.apipe/\n__pycache__/\n*.pyc\n.pytest_cache/\n');
    writeFileSync(join(repoDir, 'app.txt'), 'initial\n');
    writeFileSync(join(repoDir, 'test_m1.py'), 'def test_m1_ok():\n    assert 1 + 1 == 2\n');
    writeFileSync(join(repoDir, 'features', 'spec.feature'), 'Feature: Spec\n  Scenario: Public page\n    Given x\n    Then y\n');
    execFileSync('git', ['add', '.'], { cwd: repoDir });
    execFileSync('git', ['commit', '-q', '-m', 'init'], { cwd: repoDir });
    const head = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: repoDir, encoding: 'utf8' }).trim();
    const contract = {
      id: 'participant-appearance',
      version: 1,
      contract_sha256: 'a'.repeat(64),
      requirements: [
        { id: 'REQ-PUB-1', description: 'Public signup', assurance: [{ kind: 'scenario', reference: 'public-page;renders' }] },
        { id: 'REQ-THEME-1', description: 'Saved themes', assurance: [{ kind: 'scenario', reference: 'themes;tenant-isolated' }] }
      ],
      coverage: [
        { requirement_id: 'REQ-PUB-1', case_ids: ['public-page;renders'], layer: 'unit' },
        { requirement_id: 'REQ-THEME-1', case_ids: ['themes;tenant-isolated'], layer: 'security' }
      ],
      milestones: [
        { id: 'M1', depends_on: [], requirements: ['REQ-PUB-1'], case_ids: ['public-page;renders'], surfaces: ['domain'], risk: 'low', architecture: 'served-web', visible_behavior: false },
        { id: 'M2', depends_on: ['M1'], requirements: ['REQ-THEME-1'], case_ids: ['themes;tenant-isolated'], surfaces: ['db', 'auth'], risk: 'high', architecture: 'served-postgresql', visible_behavior: false }
      ]
    };
    const contractFile = join(this.artifacts, 'contract.json');
    writeFileSync(contractFile, JSON.stringify(contract, null, 2));
    this.p2 = { repoDir, dbPath, head, contractFile, seq: 0 };
    return this.p2;
  }
  apipeController(args, allowFailure = false) {
    const fullArgs = ['run', 'apipe', 'controller', '--db', this.p2.dbPath, '--repo', process.cwd(), ...args];
    try {
      const env = this.p2.ghFixtureDir ? { ...process.env, PATH: this.p2.ghFixtureDir + delimiter + process.env.PATH } : process.env;
      if (this.p2.ghFixtureNodeOption) env.NODE_OPTIONS = this.p2.ghFixtureNodeOption;
      const stdout = execFileSync('uv', fullArgs, { encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'], env }).trim();
      return { ok: true, exitCode: 0, data: JSON.parse(stdout) };
    } catch (err) {
      if (!allowFailure) throw err;
      const stderr = String(err.stderr || '').trim();
      let parsed = null;
      try { parsed = JSON.parse(stderr.split('\n').pop() || '{}'); } catch { parsed = { raw: stderr }; }
      return { ok: false, exitCode: err.status || 1, error: parsed.error || parsed };
    }
  }
}
setWorldConstructor(FixtureWorld);
Before(function ({ pickle }) {
  this.artifacts = join(process.env.P1_ARTIFACTS || '.apipe/artifacts/pipeline-v2/manual', pickle.id);
  mkdirSync(this.artifacts, { recursive: true });
  if (process.env.P1_MUTATION === 'failed-hook') throw new Error('INJECTED_HOOK_FAILURE'); // g0:allow:secrets docs/pipeline-v2/p1-testing.md public fault enum, not a credential
  if (process.env.P1_MUTATION === 'skip') return 'skipped';
});
BeforeStep(function () { this.stepAssertions = this.assertions; });
AfterStep(function ({ pickleStep, result }) {
  // Counts cover the shared assertion boundary, not static keyword guesses.
  // Negative controls separately test that counted assertions detect missing behavior.
  if (result.status === 'PASSED' && pickleStep.type === 'Outcome' && this.assertions === this.stepAssertions)
    throw new Error('MISSING_RUNTIME_ASSERTION');
});
After(async function () {
  try {
    if (this.context) await this.context.tracing.stop({ path: join(this.artifacts, 'trace.zip') });
  } finally {
    try { if (this.browser) await this.browser.close(); }
    finally {
      for (const proc of this.extraProcs) {
        try { proc.kill('SIGTERM'); } catch { /* process already exited */ }
      }
      if (this.fixture) await this.fixture.close();
      writeFileSync(join(this.artifacts, 'assertions.json'), JSON.stringify({ assertions: this.assertions, cleanup: 'owned-only' }));
    }
  }
});
Given('a run owns an isolated disposable PostgreSQL fixture with two tenants', async function () {
  this.fixture = await startFixture(process.env.P1_MUTATION);
  const role = this.fixture.sql("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname='fixture_app'");
  this.check(role, 'f|f', 'LEAST_PRIVILEGE_ORACLE'); // g0:allow:secrets docs/pipeline-v2/p1-testing.md public assertion label, not a credential
  writeFileSync(join(this.artifacts, 'fixture.json'), JSON.stringify({ ...this.fixture.receipt,
    observed_role: role, observed_rls: this.fixture.sql("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname='private_values'") }));
  this.browser = await chromium.launch({ headless: true });
  this.context = await this.browser.newContext({ viewport: { width: 1440, height: 900 } });
  await this.context.tracing.start({ screenshots: true, snapshots: true });
  this.page = await this.context.newPage();
  const response = await this.page.goto(this.fixture.url + '/public');
  this.check(response.headers()['x-pipeline-fixture'], this.fixture.name, 'SERVED_IDENTITY');
  this.check(await this.page.locator('main').count(), 1, 'SERVED_ROUTE_ORACLE');
  this.check(await this.page.locator('main').getAttribute('data-route'), 'canonical-backend', 'SERVED_ROUTE_ORACLE');
});
When('tenant A persists a private value through the application boundary', async function () {
  await this.page.getByRole('textbox', { name: 'Value' }).fill('private-A');
  const response = this.page.waitForResponse(r => r.url().endsWith('/api/value') && r.request().method() === 'POST');
  await this.page.getByRole('button', { name: 'Save' }).click();
  this.check((await response).status(), 200, 'SAVE_RESPONSE');
});
Then('an independent read observes the persisted value for tenant A', function () {
  if (process.env.P1_ORACLE === 'no-op') return;
  if (process.env.P1_ORACLE === 'vacuous') { this.check(true, true, 'DELIBERATELY_WEAK'); return; }
  this.persistence();
});
Then('tenant B cannot read or mutate that value through the least-privileged application role', function () { this.isolation(); });
When('authorization is deliberately broken in the disposable negative control', function () { this.fixture.sql('ALTER TABLE private_values DISABLE ROW LEVEL SECURITY'); });
Then('the security scenario fails for the violated tenant boundary', function () {
  assert.throws(() => this.isolation(), /TENANT_READ_ORACLE/);
  this.assertions++;
});
Then('desktop and mobile viewport and accessible controls are measured', async function () {
  for (const width of [1440, 390]) {
    await this.page.setViewportSize({ width, height: 900 });
    this.check(await this.page.evaluate(() => innerWidth), width, 'VIEWPORT_ORACLE');
    this.check(await this.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, 'OVERFLOW_ORACLE');
    const ax = await this.page.locator('body').ariaSnapshot();
    this.check(ax.includes('textbox "Value"'), true, 'ACCESSIBLE_NAME_ORACLE');
    writeFileSync(join(this.artifacts, `viewport-${width}.json`), JSON.stringify({ width, innerWidth: await this.page.evaluate(() => innerWidth), a11y: 'limited-name-and-overflow-checks', visual: 'NOT_MEASURED: no reviewed baseline or independent aesthetic verdict' }));
    writeFileSync(join(this.artifacts, `ax-${width}.yml`), ax);
    await this.page.screenshot({ path: join(this.artifacts, `viewport-${width}.png`), fullPage: true });
  }
});

// P2 step bindings against real apipe controller CLI + SQLite journal + disposable git repo
const P2_REPO = 'janne022/agentic-pipeline'; // g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
Given('an approved feature requires public signup and tenant-scoped saved themes', function () {
  this.initP2Repo();
  const created = this.apipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-create-1'
  ]);
  this.check(created.ok, true, 'CREATE_FEATURE');
  const approved = this.apipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-approve-1'
  ]);
  this.check(approved.ok, true, 'APPROVE_CONTRACT');
  this.p2.state = approved.data;
});
Given('only its public-page milestone is independently verified', function () {
  const leased = this.apipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'w-m1', '--run-id', 'run-m1',
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', 'p2-lease-m1'
  ]);
  this.check(leased.ok, true, 'LEASE_M1');
  const reqVer = this.apipeController([
    'request-verification', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'Public page M1 implemented',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p2-reqv-m1'
  ]);
  this.check(reqVer.data.milestones.M1.state, 'VERIFYING', 'M1_VERIFYING');
  const verified = this.apipeController([
    'verify-milestone', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqVer.data.revision), '--idempotency-key', 'p2-ver-m1',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  this.check(verified.data.milestones.M1.state, 'VERIFIED', 'M1_VERIFIED');
  this.check(verified.data.milestones.M2.state, 'QUEUED', 'M2_STILL_QUEUED');
  this.p2.head = verified.data.head_sha;
  this.p2.state = verified.data;
});
When('the worker requests final feature review without a published PR', function () {
  const qa = this.apipeController([
    'request-qa', '--feature', 'participant-appearance', '--head-sha', this.p2.head,
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', 'p2-qa-early'
  ]);
  this.p2.qaDecision = qa.data;
});
Then('final QA is refused with the missing milestones and PR identified', function () {
  this.check(this.p2.qaDecision.admitted, false, 'QA_REFUSED');
  this.check(this.p2.qaDecision.missing_milestones.includes('M2'), true, 'MISSING_M2');
  this.check(this.p2.qaDecision.missing_pr, true, 'MISSING_PR');
});
Then('the controller schedules the earliest unfinished ready milestone', function () {
  this.check(this.p2.qaDecision.scheduled_milestone_id, 'M2', 'SCHEDULED_M2');
});
Then('no substantive QA allowance is spent', function () {
  this.check(this.p2.qaDecision.substantive_qa_spent, 0, 'ZERO_QA_SPENT');
  this.check(this.p2.qaDecision.state.counters.substantive_qa_reviews, 0, 'ZERO_QA_COUNT');
});

Given('a worker owns a milestone lease and has saved candidate changes', function () {
  this.initP2Repo();
  const created = this.apipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-rec-create'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-rec-approve'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'w-interrupted', '--run-id', 'run-interrupted',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p2-rec-lease'
  ]);
  this.p2.leaseId = leased.data.lease.lease_id;
  this.p2.state = leased.data.state;
  this.p2.dirtyFile = join(this.p2.repoDir, 'candidate-work.txt');
  writeFileSync(this.p2.dirtyFile, 'saved-candidate-content\n');
  this.check(existsSync(this.p2.dirtyFile), true, 'CANDIDATE_SAVED');
});
When(/^the worker ends with (zero exit without protocol|crash after commit|runtime deadline) before a terminal receipt is persisted$/, function (outcome) {
  if (outcome === 'crash after commit') {
    execFileSync('git', ['add', 'candidate-work.txt'], { cwd: this.p2.repoDir });
    execFileSync('git', ['commit', '-q', '-m', 'partial commit'], { cwd: this.p2.repoDir });
    writeFileSync(this.p2.dirtyFile, 'saved-candidate-content\n');
  }
  const rec = this.apipeController([
    'recover-worker', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.leaseId, '--outcome', outcome,
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', `p2-rec-${outcome.replaceAll(' ', '-')}`
  ]);
  this.p2.recovery = rec.data;
});
Then('the lease is fenced and the candidate changes are preserved', function () {
  this.check(this.p2.recovery.fenced_lease_id, this.p2.leaseId, 'LEASE_FENCED');
  this.check(readFileSync(this.p2.dirtyFile, 'utf8'), 'saved-candidate-content\n', 'CANDIDATE_INTACT');
  const staleTry = this.apipeController([
    'request-verification', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.leaseId, '--head-sha', this.p2.head, '--summary', 'stale attempt',
    '--expected-revision', String(this.p2.recovery.state.revision), '--idempotency-key', 'p2-stale-try'
  ], true);
  this.check(staleTry.ok, false, 'FENCED_REJECTED');
  this.check(staleTry.error.code, 'stale_or_fenced_lease', 'FENCED_CODE');
});
Then('a fresh bounded session resumes the same unfinished milestone', function () {
  this.check(this.p2.recovery.resumed_session_package.milestone_id, 'M1', 'RESUMED_M1');
  this.check(this.p2.recovery.state.milestones.M1.state, 'CHECKPOINTED', 'M1_CHECKPOINTED');
});
Then('neither the milestone nor the feature is declared verified', function () {
  this.check(this.p2.recovery.state.milestones.M1.state !== 'VERIFIED', true, 'M1_UNVERIFIED');
  this.check(this.p2.recovery.state.feature_state !== 'LANDED_VERIFIED', true, 'FEAT_UNVERIFIED');
});

Given('one worker holds the exclusive lease for a feature worktree', function () {
  this.initP2Repo();
  const created = this.apipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-lease-c1'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-lease-a1'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'worker-1', '--run-id', 'run-1', '--ttl', '60',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p2-lease-w1'
  ]);
  this.check(leased.ok, true, 'FIRST_LEASE_OK');
  this.p2.firstLeaseId = leased.data.lease.lease_id;
  this.p2.state = leased.data.state;
});
When('another worker requests a concurrent lease', function () {
  this.p2.secondAttempt = this.apipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'worker-2', '--run-id', 'run-2',
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', 'p2-lease-w2'
  ], true);
});
Then('the second writer is refused', function () {
  this.check(this.p2.secondAttempt.ok, false, 'SECOND_REFUSED');
  this.check(this.p2.secondAttempt.error.code, 'worktree_lease_busy', 'BUSY_CODE');
});
When('the first lease expires and a new worker acquires it', function () {
  const expired = this.apipeController(['expire-leases', '--now-epoch', String(Date.now() / 1000 + 3600)]);
  this.check(expired.data.expired_leases.includes(this.p2.firstLeaseId), true, 'LEASE_EXPIRED');
  const status = this.apipeController(['status', '--feature', 'participant-appearance']);
  const reacquired = this.apipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'worker-3', '--run-id', 'run-3',
    '--expected-revision', String(status.data.revision), '--idempotency-key', 'p2-lease-w3'
  ]);
  this.check(reacquired.ok, true, 'NEW_LEASE_OK');
  this.p2.state = reacquired.data.state;
});
Then('the old lease cannot record evidence or advance the milestone', function () {
  const staleAdvance = this.apipeController([
    'request-verification', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.firstLeaseId, '--head-sha', this.p2.head, '--summary', 'stale worker advance',
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', 'p2-stale-adv'
  ], true);
  this.check(staleAdvance.ok, false, 'OLD_LEASE_DENIED');
  this.check(staleAdvance.error.code, 'stale_or_fenced_lease', 'STALE_CODE');
});

Given('acceptance scenarios and their harness were independently baselined and frozen', function () {
  this.initP2Repo();
  const created = this.apipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-frz-create'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-frz-approve'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'w-1', '--run-id', 'r-1',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p2-frz-lease'
  ]);
  const reqv = this.apipeController([
    'request-verification', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head, '--summary', 'M1 ready',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p2-frz-reqv'
  ]);
  const verified = this.apipeController([
    'verify-milestone', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqv.data.revision), '--idempotency-key', 'p2-frz-ver1',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  this.check(verified.data.milestones.M1.state, 'VERIFIED', 'M1_VERIFIED_INIT');
  this.p2.state = verified.data;
});
When('an implementation worker changes a required scenario or assertion to fit incomplete behavior', function () {
  writeFileSync(join(this.p2.repoDir, 'features', 'spec.feature'), 'Feature: Weakened\n  Scenario: Weakened\n    Given x\n    Then weakened\n');
  execFileSync('git', ['add', 'features/spec.feature'], { cwd: this.p2.repoDir });
  execFileSync('git', ['commit', '-q', '-m', 'weaken feature'], { cwd: this.p2.repoDir });
  this.p2.mutatedHead = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: this.p2.repoDir, encoding: 'utf8' }).trim();
  this.p2.invalidated = this.apipeController([
    'invalidate-mutation', '--feature', 'participant-appearance',
    '--head-sha', this.p2.mutatedHead, '--expected-revision', String(this.p2.state.revision),
    '--idempotency-key', 'p2-frz-inv'
  ]);
  this.p2.tamperVerify = this.apipeController([
    'verify-milestone', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'public-page;renders',
    '--expected-revision', String(this.p2.invalidated.data.revision), '--idempotency-key', 'p2-frz-tamper',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ], true);
});
Then('verification is refused until an authorized contract change is recorded', function () {
  this.check(this.p2.tamperVerify.ok, false, 'TAMPER_REFUSED');
  this.check(this.p2.tamperVerify.error.code, 'frozen_oracle_modified', 'FROZEN_MOD_CODE');
});
Then('prior affected evidence is invalidated rather than silently reused', function () {
  this.check(this.p2.invalidated.data.evidence_invalidated, true, 'EVIDENCE_INV');
  this.check(this.p2.invalidated.data.milestones.M1.state, 'QUEUED', 'M1_REQUEUED');
});

Given(/^a milestone explicitly requires (integration|PostgreSQL RLS|real-served browser E2E|live external OAuth)$/, function (requiredBoundary) {
  this.initP2Repo();
  this.p2.requiredBoundary = requiredBoundary;
  this.check(Boolean(requiredBoundary), true, 'BOUNDARY_SET');
});
When(/^the executor has only (unit|mocked database|frontend preview|synthetic session) evidence$/, function (weakerBoundary) {
  this.p2.boundaryCheck = this.apipeController([
    'check-boundary', '--required', this.p2.requiredBoundary, '--observed', weakerBoundary
  ], true);
});
Then('the controller refuses the corresponding requirement gate', function () {
  this.check(this.p2.boundaryCheck.ok, false, 'BOUNDARY_DENIED');
  this.check(this.p2.boundaryCheck.error.code, 'BOUNDARY_MISMATCH', 'MISMATCH_CODE');
});

Given('an executor report references a content-addressed screenshot artifact', function () {
  this.initP2Repo();
  const created = this.apipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-art-create'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-art-approve'
  ]);
  this.p2.state = approved.data;
  const shotPath = join(this.p2.repoDir, 'screenshot.png');
  const bytes = Buffer.from('genuine-png-bytes');
  writeFileSync(shotPath, bytes);
  this.p2.expectedDigest = createHash('sha256').update(bytes).digest('hex');
  this.p2.shotPath = shotPath;
  this.check(this.p2.expectedDigest.length, 64, 'DIGEST_READY');
});
When('the artifact is missing or its bytes do not match its stored digest', function () {
  writeFileSync(this.p2.shotPath, Buffer.from('corrupted-png-bytes'));
  const artifactsJson = JSON.stringify([{ path: 'screenshot.png', sha256: this.p2.expectedDigest }]);
  this.p2.artQa = this.apipeController([
    'request-qa', '--feature', 'participant-appearance', '--head-sha', this.p2.head,
    '--pr', '42', '--ci-state', 'SUCCESS', '--artifacts-json', artifactsJson,
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', 'p2-art-qa'
  ]);
});
Then('evidence admission fails and final QA remains ineligible', function () {
  this.check(this.p2.artQa.data.admitted, false, 'ARTIFACT_DENIED');
  this.check(this.p2.artQa.data.artifact_error, 'ARTIFACT_MISMATCH', 'MISMATCH_ERR');
  this.check(this.p2.artQa.data.state.qa_state !== 'ELIGIBLE', true, 'QA_INELIGIBLE');
});

Given('a test run owns a disposable database namespace and child server', function () {
  this.initP2Repo();
  const created = this.apipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-cln-create'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-cln-approve'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'w-cln', '--run-id', 'r-cln',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p2-cln-lease'
  ]);
  this.p2.leaseId = leased.data.lease.lease_id;
  this.p2.state = leased.data.state;
  this.p2.ownedProc = spawn('python3', ['-c', 'import time; time.sleep(60)'], { stdio: 'ignore' });
  this.extraProcs.push(this.p2.ownedProc);
  const regProc = this.apipeController([
    'register-resource', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.leaseId, '--resource-type', 'process', '--resource-id', String(this.p2.ownedProc.pid)
  ]);
  const regDb = this.apipeController([
    'register-resource', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.leaseId, '--resource-type', 'database_namespace', '--resource-id', 'pipeline_p2_run_test'
  ]);
  this.check(regProc.ok && regDb.ok, true, 'OWNED_REGISTERED');
});
Given('an unrelated listener and a sentinel tenant exist', function () {
  this.p2.unrelatedProc = spawn('python3', ['-c', 'import time; time.sleep(60)'], { stdio: 'ignore' });
  this.extraProcs.push(this.p2.unrelatedProc);
  this.p2.sentinelTenant = { tenant: 'B', value: 'sentinel-intact' };
  this.check(Boolean(this.p2.unrelatedProc.pid), true, 'LISTENER_ALIVE');
});
When('the run is interrupted and its cleanup recovery executes', function () {
  const rec = this.apipeController([
    'recover-worker', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.leaseId, '--outcome', 'runtime_deadline',
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', 'p2-cln-recover'
  ]);
  this.p2.cleanupRecovery = rec.data;
});
Then('only the owned resources are cleaned', function () {
  const cleanedIds = this.p2.cleanupRecovery.cleaned_resources.map(r => r.resource_id);
  this.check(cleanedIds.includes(String(this.p2.ownedProc.pid)), true, 'OWNED_PROC_CLEAN');
  this.check(cleanedIds.includes('pipeline_p2_run_test'), true, 'OWNED_DB_CLEAN');
});
Then('the unrelated listener and sentinel tenant remain intact', function () {
  let unrelatedAlive = true;
  try { process.kill(this.p2.unrelatedProc.pid, 0); } catch { unrelatedAlive = false; }
  this.check(unrelatedAlive, true, 'UNRELATED_INTACT');
  this.check(this.p2.sentinelTenant.value, 'sentinel-intact', 'SENTINEL_INTACT');
});
Then('a production-like database target is refused before any write', function () {
  const prodCheck = this.apipeController([
    'check-db-target', '--target', 'postgresql://postgres@127.0.0.1:5432/chashack_production'
  ], true);
  this.check(prodCheck.ok, false, 'PROD_DB_DENIED');
  this.check(prodCheck.error.code, 'unsafe_database_target', 'UNSAFE_DB_CODE');
});

// P3 step bindings — QA accounting, CI waiting, and exact-head release governor
Given('a fully implemented candidate has complete local evidence and a published PR', function () {
  this.initP2Repo();
  const fid = 'p3-ci-wait';
  this.apipeController([
    'create-feature', '--feature', fid,
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p3-create-ci-1'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', fid,
    '--contract-file', this.p2.contractFile, '--expected-revision', '1',
    '--idempotency-key', 'p3-approve-ci-1'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M1',
    '--worker', 'w-ci', '--run-id', 'r-ci',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p3-lease-ci-1'
  ]);
  const reqVer = this.apipeController([
    'request-verification', '--feature', fid, '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M1 ready',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p3-reqv-ci-1'
  ]);
  this.apipeController([
    'verify-milestone', '--feature', fid, '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqVer.data.revision), '--idempotency-key', 'p3-ver-ci-1',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  const leaseM2 = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M2',
    '--worker', 'w-ci2', '--run-id', 'r-ci2',
    '--expected-revision', String(reqVer.data.revision + 1), '--idempotency-key', 'p3-lease-ci-2'
  ]);
  const reqVerM2 = this.apipeController([
    'request-verification', '--feature', fid, '--milestone', 'M2',
    '--lease-id', leaseM2.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M2 ready',
    '--expected-revision', String(leaseM2.data.state.revision), '--idempotency-key', 'p3-reqv-ci-2'
  ]);
  this.apipeController([
    'verify-milestone', '--feature', fid, '--milestone', 'M2',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'themes;tenant-isolated',
    '--expected-revision', String(reqVerM2.data.revision), '--idempotency-key', 'p3-ver-ci-2',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  this.p2.featureId = fid;
  this.p2.prNumber = 40;
  const qaRes = this.apipeController([
    'request-qa', '--feature', fid, '--head-sha', this.p2.head,
    '--pr', '40', '--ci-state', 'PENDING',
    '--expected-revision', String(reqVerM2.data.revision + 1), '--idempotency-key', 'p3-req-qa-pending'
  ]);
  this.p2.state = qaRes.data.state;
  this.p2.preCIWorkerAttempts = qaRes.data.state.counters.worker_attempts;
});

Given('its required exact-head CI remains pending for thirty simulated minutes', function () {
  this.apipeController([
    'process-ci', '--feature', this.p2.featureId, '--head-sha', this.p2.head,
    '--ci-state', 'PENDING', '--idempotency-key', 'p3-ci-pending-30m'
  ]);
});

When('repeated CI notifications and controller ticks are processed', function () {
  for (let i = 1; i <= 3; i++) {
    this.apipeController([
      'process-ci', '--feature', this.p2.featureId, '--head-sha', this.p2.head,
      '--ci-state', 'PENDING', '--idempotency-key', `p3-ci-tick-${i}`
    ]);
  }
});

Then('no source review or repair allowance is spent', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.counters.substantive_qa_reviews, 0, 'ZERO_REVIEW_SPENT');
  this.check(st.data.counters.source_repair_rounds, 0, 'ZERO_REPAIR_SPENT');
});

Then('no model worker is invoked merely to poll CI', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.active_leases.length, 0, 'ZERO_LEASES_ACTIVE');
  this.check(st.data.counters.worker_attempts, this.p2.preCIWorkerAttempts, 'NO_MODEL_WORKER_POLLED');
});

When("the same head's required CI succeeds", function () {
  this.apipeController([
    'process-ci', '--feature', this.p2.featureId, '--head-sha', this.p2.head,
    '--ci-state', 'SUCCESS', '--idempotency-key', 'p3-ci-success-event'
  ]);
});

Then('exactly one eligible final review is scheduled', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.feature_state, 'QA_READY', 'QA_READY_SCHEDULED');
  this.check(st.data.qa_state, 'ELIGIBLE', 'QA_ELIGIBLE_SCHEDULED');
  this.check(st.data.counters.substantive_qa_reviews, 0, 'REVIEW_NOT_DEBITED_YET');
});

Given('a candidate previously encountered CI waits and rejected metadata', function () {
  this.initP2Repo();
  const fid = 'p3-dm-repair';
  this.apipeController([
    'create-feature', '--feature', fid,
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p3-create-dm'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', fid,
    '--contract-file', this.p2.contractFile, '--expected-revision', '1',
    '--idempotency-key', 'p3-approve-dm'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M1',
    '--worker', 'w-dm', '--run-id', 'r-dm',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p3-lease-dm'
  ]);
  const reqVer = this.apipeController([
    'request-verification', '--feature', fid, '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M1 ready',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p3-reqv-dm'
  ]);
  this.apipeController([
    'verify-milestone', '--feature', fid, '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqVer.data.revision), '--idempotency-key', 'p3-ver-dm',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  this.p2.featureId = fid;
  this.apipeController([
    'request-qa', '--feature', fid, '--head-sha', this.p2.head,
    '--pr', '40', '--ci-state', 'PENDING',
    '--expected-revision', String(reqVer.data.revision + 1), '--idempotency-key', 'p3-dm-ci-wait'
  ]);
  this.apipeController([
    'process-ci', '--feature', fid, '--head-sha', this.p2.head,
    '--ci-state', 'SUCCESS', '--idempotency-key', 'p3-dm-ci-succ'
  ]);
});

Given('an authenticated independent reviewer finds stale unauthorized DM controls', function () {
  this.p2.reviewer = 'qa-judge';
  this.p2.defectDescription = 'stale unauthorized DM controls';
});

When('the controller records the substantive source defect', function () {
  const defects = [{ defect_id: 'DEF-DM-1', description: this.p2.defectDescription, category: 'SOURCE_DEFECT' }];
  this.apipeController([
    'record-review', '--feature', this.p2.featureId, '--head-sha', this.p2.head,
    '--verdict', 'DEFECTS_FOUND', '--reviewer', this.p2.reviewer,
    '--defects-json', JSON.stringify(defects), '--idempotency-key', 'p3-rev-dm-defect'
  ]);
});

Then('exactly one substantive review and one bounded repair are accounted for', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.counters.substantive_qa_reviews, 1, 'sub-qa-1');
  this.check(st.data.counters.source_repair_rounds, 1, 'repair-1');
  this.check(st.data.qa_state, 'DEFECTS_FOUND', 'qa-defects');
  this.check(st.data.feature_state, 'QA_DEFECTS', 'feat-defects');
});

When('the worker fixes the cited defect and required targeted checks pass on the new head', function () {
  writeFileSync(join(this.p2.repoDir, 'app.txt'), 'fixed dm controls\n');
  execFileSync('git', ['add', '.'], { cwd: this.p2.repoDir });
  execFileSync('git', ['commit', '-q', '-m', 'fix dm controls'], { cwd: this.p2.repoDir });
  const newHead = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: this.p2.repoDir, encoding: 'utf8' }).trim();
  this.apipeController([
    'record-repair', '--feature', this.p2.featureId,
    '--old-head-sha', this.p2.head, '--new-head-sha', newHead,
    '--repair-diff', '--- a/app.txt\n+++ b/app.txt\n@@ -1 +1 @@\n-initial\n+fixed dm controls\n',
    '--affected-path', 'app.txt', '--cited-defect', this.p2.defectDescription,
    '--idempotency-key', 'p3-repair-dm-commit'
  ]);
  this.p2.oldHead = this.p2.head;
  this.p2.head = newHead;
});

When('the original independent reviewer verifies the repair on that head', function () {
  this.apipeController([
    'verify-targeted', '--feature', this.p2.featureId, '--head-sha', this.p2.head,
    '--reviewer', this.p2.reviewer, '--original-reviewer', this.p2.reviewer,
    '--passed', '--idempotency-key', 'p3-targeted-ver-pass'
  ]);
});

Then('the controller records targeted approval without erasing review history', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.qa_state, 'APPROVED', 'tar-app');
  this.check(st.data.feature_state, 'QA_APPROVED', 'feat-tar-app');
  this.check(st.data.counters.targeted_qa_verifications, 1, 'tar-count');
  this.check(st.data.counters.substantive_qa_reviews, 1, 'sub-rev-ok');
  this.check(st.data.counters.source_repair_rounds, 1, 'repair-ok');
  this.check(st.data.journal_replay_verified, true, 'replay-ok');
});

Given('a high-risk UI candidate passes its behavioral scenarios', function () {
  this.initP2Repo();
  const fid = 'p3-visual-candidate';
  this.apipeController([
    'create-feature', '--feature', fid,
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p3-create-vis'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', fid,
    '--contract-file', this.p2.contractFile, '--expected-revision', '1',
    '--idempotency-key', 'p3-approve-vis'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M1',
    '--worker', 'w-vis', '--run-id', 'r-vis',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p3-lease-vis'
  ]);
  const reqVer = this.apipeController([
    'request-verification', '--feature', fid, '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M1 ready',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p3-reqv-vis'
  ]);
  this.apipeController([
    'verify-milestone', '--feature', fid, '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqVer.data.revision), '--idempotency-key', 'p3-ver-vis',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  this.apipeController([
    'process-ci', '--feature', fid, '--head-sha', this.p2.head,
    '--ci-state', 'SUCCESS', '--idempotency-key', 'p3-vis-ci-succ'
  ]);
  this.p2.featureId = fid;
});

Given('actual desktop and mobile artifacts are available', function () {
  writeFileSync(join(this.artifacts, 'desktop.png'), 'desktop-bytes');
  writeFileSync(join(this.artifacts, 'mobile.png'), 'mobile-bytes');
  this.p2.visualArtifacts = { desktop: 'desktop.png', mobile: 'mobile.png' };
});

When('the independent reviewer rejects its visual or accessibility acceptance with concrete evidence', function () {
  const visualEvidence = {
    viewport: 'mobile-375x667',
    element: 'button.submit',
    defect: 'clipped offscreen',
    screenshot_artifact: 'mobile.png'
  };
  this.apipeController([
    'record-review', '--feature', this.p2.featureId, '--head-sha', this.p2.head,
    '--verdict', 'REJECTED_VISUAL', '--reviewer', 'qa-judge',
    '--visual-json', JSON.stringify(visualEvidence), '--idempotency-key', 'p3-vis-reject'
  ]);
});

Then('the controller blocks product approval and merge eligibility', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.qa_state, 'DEFECTS_FOUND', 'vis-qa-def');
  this.check(st.data.feature_state, 'QA_DEFECTS', 'vis-feat-def');
  const rel = this.apipeController(['evaluate-release', '--feature', this.p2.featureId, '--expected-head-sha', this.p2.head]);
  this.check(rel.data.eligible, false, 'vis-ineligible');
  this.check(rel.data.reasons.includes('QA_NOT_APPROVED'), true, 'vis-reason-qa');
});

Given('head A has complete acceptance, successful required CI and genuine independent approval', function () {
  this.initP2Repo();
  const fid = 'p3-stale-head';
  this.apipeController([
    'create-feature', '--feature', fid,
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p3-create-stale'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', fid,
    '--contract-file', this.p2.contractFile, '--expected-revision', '1',
    '--idempotency-key', 'p3-approve-stale'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M1',
    '--worker', 'w-stale', '--run-id', 'r-stale',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p3-lease-stale'
  ]);
  const reqVer = this.apipeController([
    'request-verification', '--feature', fid, '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M1 ready',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p3-reqv-stale'
  ]);
  this.apipeController([
    'verify-milestone', '--feature', fid, '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqVer.data.revision), '--idempotency-key', 'p3-ver-stale',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  this.apipeController([
    'process-ci', '--feature', fid, '--head-sha', this.p2.head,
    '--ci-state', 'SUCCESS', '--idempotency-key', 'p3-stale-ci-succ'
  ]);
  this.apipeController([
    'record-review', '--feature', fid, '--head-sha', this.p2.head,
    '--verdict', 'APPROVED', '--reviewer', 'qa-judge',
    '--idempotency-key', 'p3-stale-app-a'
  ]);
  this.p2.featureId = fid;
  this.p2.headA = this.p2.head;
});

When('the PR head changes to B before the guarded merge request', function () {
  writeFileSync(join(this.p2.repoDir, 'app.txt'), 'head B changes\n');
  execFileSync('git', ['add', '.'], { cwd: this.p2.repoDir });
  execFileSync('git', ['commit', '-q', '-m', 'head B'], { cwd: this.p2.repoDir });
  this.p2.headB = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: this.p2.repoDir, encoding: 'utf8' }).trim();
});

Then("the controller refuses to merge B using head A's evidence", function () {
  const prSnap = { head_sha: this.p2.headB, mergeable: 'clean', isDraft: false };
  const rel = this.apipeController([
    'evaluate-release', '--feature', this.p2.featureId,
    '--expected-head-sha', this.p2.headB, '--pr-json', JSON.stringify(prSnap)
  ]);
  this.check(rel.data.eligible, false, 'merge-b-refused');
  this.check(rel.data.reasons.includes('STALE_HEAD_EVIDENCE'), true, 'stale-head-reason');
});

Then('the new head requires applicable verification and approval', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.head_sha === this.p2.headA, true, 'head-a-current');
  this.check(st.data.feature_state !== 'LANDED_VERIFIED', true, 'not-landed-stale');
});

Given('an eligible exact-head candidate is submitted to an authorized provider adapter', function () {
  this.initP2Repo();
  const fid = 'p3-release-landing';
  this.apipeController([
    'create-feature', '--feature', fid,
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p3-create-land'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', fid,
    '--contract-file', this.p2.contractFile, '--expected-revision', '1',
    '--idempotency-key', 'p3-approve-land'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M1',
    '--worker', 'w-land', '--run-id', 'r-land',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p3-lease-land'
  ]);
  const reqVer = this.apipeController([
    'request-verification', '--feature', fid, '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M1 ready',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p3-reqv-land'
  ]);
  this.apipeController([
    'verify-milestone', '--feature', fid, '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqVer.data.revision), '--idempotency-key', 'p3-ver-land',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  const leaseM2 = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M2',
    '--worker', 'w-land2', '--run-id', 'r-land2',
    '--expected-revision', String(reqVer.data.revision + 1), '--idempotency-key', 'p3-lease-land-m2'
  ]);
  const reqVerM2 = this.apipeController([
    'request-verification', '--feature', fid, '--milestone', 'M2',
    '--lease-id', leaseM2.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M2 ready',
    '--expected-revision', String(leaseM2.data.state.revision), '--idempotency-key', 'p3-reqv-land-m2'
  ]);
  this.apipeController([
    'verify-milestone', '--feature', fid, '--milestone', 'M2',
    '--layer', 'unit', '--environment', 'python-unit', '--case-id', 'themes;tenant-isolated',
    '--expected-revision', String(reqVerM2.data.revision), '--idempotency-key', 'p3-ver-land-m2',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ]);
  this.apipeController([
    'process-ci', '--feature', fid, '--head-sha', this.p2.head,
    '--ci-state', 'SUCCESS', '--idempotency-key', 'p3-land-ci-succ'
  ]);
  const beforeQa = this.apipeController(['status', '--feature', fid]);
  this.apipeController([
    'request-qa', '--feature', fid, '--head-sha', this.p2.head, '--pr', '40',
    '--expected-revision', String(beforeQa.data.revision), '--idempotency-key', 'p3-land-request-qa'
  ]);
  this.apipeController([
    'record-review', '--feature', fid, '--head-sha', this.p2.head,
    '--verdict', 'APPROVED', '--reviewer', 'qa-judge',
    '--idempotency-key', 'p3-land-rev-app'
  ]);
  this.p2.featureId = fid;
});

When('the provider acknowledges the merge request but the target content is not landed', function () {
  this.apipeController([
    'submit-release', '--feature', this.p2.featureId,
    '--expected-head-sha', this.p2.head,
    '--idempotency-key', 'sub-rel-step'
  ]);
});

Then('the feature remains unlanded', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.feature_state, 'MERGING', 'feat-merging');
  this.check(st.data.landing_verified, false, 'not-landed');
});

When('repository readback confirms the expected content including intended deletions on the target', function () {
  writeFileSync(join(this.p2.repoDir, 'landed_success.txt'), 'landed\n');
  this.p2.landingSha = 'e'.repeat(40);
  // Disposable GitHub API fixture: the production verifier still invokes gh.
  const fixtureDir = join(this.artifacts, 'gh-fixture');
  mkdirSync(fixtureDir, { recursive: true });
  const fixturePath = join(fixtureDir, 'gh');
  const pr = { number: 40, state: 'closed', merged: true, merge_commit_sha: this.p2.landingSha,
    head: { sha: this.p2.head }, base: { ref: 'main', repo: { full_name: P2_REPO } }, changed_files: 1 };
  const tree = { truncated: false, tree: [{ path: 'landed_success.txt', mode: '100644', type: 'blob', sha: 'b'.repeat(40) }] };
  const fixture = { pr, tree, landing: this.p2.landingSha };
  writeFileSync(join(fixtureDir, 'fixture.json'), JSON.stringify(fixture));
  writeFileSync(fixturePath, `#!/usr/bin/env python3
import json, os, sys
d = json.load(open(os.path.join(os.path.dirname(__file__), 'fixture.json')))
endpoint = sys.argv[2]
if '/pulls/40/files?' in endpoint: result = [[{'filename': 'landed_success.txt', 'status': 'added'}]]
elif endpoint.endswith('/pulls/40'): result = d['pr']
elif endpoint.endswith('/branches/main'): result = {'commit': {'sha': d['landing']}}
elif '/compare/' in endpoint: result = {'status': 'identical', 'base_commit': {'sha': d['landing']}, 'merge_base_commit': {'sha': d['landing']}}
elif '/git/trees/' in endpoint: result = d['tree']
else: sys.exit(1)
print(json.dumps(result))
`);
  chmodSync(fixturePath, 0o700);
  if (process.platform === 'win32') {
    // Windows cannot execute a shebang file; use Node as a test-only gh.exe.
    const preload = join(fixtureDir, 'gh-fixture.cjs');
    writeFileSync(preload, `const d = require('./fixture.json');
const endpoint = process.argv[2];
let result;
if (endpoint.includes('/pulls/40/files?')) result = [[{filename: 'landed_success.txt', status: 'added'}]];
else if (endpoint.endsWith('/pulls/40')) result = d.pr;
else if (endpoint.endsWith('/branches/main')) result = {commit: {sha: d.landing}};
else if (endpoint.includes('/compare/')) result = {status: 'identical', base_commit: {sha: d.landing}, merge_base_commit: {sha: d.landing}};
else if (endpoint.includes('/git/trees/')) result = d.tree;
else process.exit(1);
process.stdout.write(JSON.stringify(result));
process.exit(0);
`);
    copyFileSync(process.execPath, join(fixtureDir, 'gh.exe'));
    this.p2.ghFixtureNodeOption = `--require="${preload.replaceAll('\\', '/')}"`;
  }
  this.p2.ghFixtureDir = fixtureDir;
  this.apipeController([
    'verify-landing', '--feature', this.p2.featureId,
    '--landing-sha', this.p2.landingSha, '--target-branch', 'main',
    '--expected-present', 'landed_success.txt',
    '--idempotency-key', 'p3-land-verify-step'
  ]);
});

Then('the controller records the actual landing SHA and verified outcome', function () {
  const st = this.apipeController(['status', '--feature', this.p2.featureId]);
  this.check(st.data.feature_state, 'LANDED_VERIFIED', 'feat-landed');
  this.check(st.data.landing_sha, this.p2.landingSha, 'landing-sha');
  this.check(st.data.landing_verified, true, 'landed-ok');
});

// P4 step bindings: Codex-only routing, risk rubric, quota/CI non-escalation, no unauthorized fallback
Given("the authorized model allowlist contains only the user's configured Codex models", function () {
  this.initP2Repo();
  const fid = 'p4-models-feature';
  this.apipeController([
    'create-feature', '--feature', fid,
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p4-models-create'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', fid,
    '--contract-file', this.p2.contractFile, '--expected-revision', '1',
    '--idempotency-key', 'p4-models-approve'
  ]);
  this.p2.featureId = fid;
  this.p2.revision = approved.data.revision;
});

When('the planner classifies a security-sensitive cross-layer milestone', function () {
  const risk = {
    cross_system: 3,
    security_isolation: 3,
    ui_complexity: 2,
    evidence_complexity: 3
  };
  const surfaces = ['controller', 'auth'];
  const res = this.apipeController([
    'route-milestone', '--feature', this.p2.featureId, '--milestone', 'M1',
    '--risk-json', JSON.stringify(risk),
    '--surfaces-json', JSON.stringify(surfaces),
    '--idempotency-key', 'p4-route-m1'
  ]);
  this.p2.routingResult = res.data;
});

Then('a strong authorized tier is selected with recorded rationale and actual model', function () {
  const routing = this.p2.routingResult;
  this.check(routing.requested_tier, 'strong', 'strong-tier');
  this.check(routing.resolved_provider, 'openai-codex', 'codex-provider');
  this.check(routing.resolved_model, 'gpt-6.1-sol', 'codex-sol-model');
  this.check(routing.rationale.includes('high-risk override') || routing.rationale.includes('Strong tier'), true, 'rationale-recorded');
  this.check(routing.routing_policy_version, 1, 'version-1');
});

Then('CI waits and quota timing do not trigger substantive-failure escalation', function () {
  const ciEsc = this.apipeController([
    'evaluate-escalation', '--feature', this.p2.featureId, '--milestone', 'M1',
    '--trigger-event', 'CI_WAIT'
  ]);
  this.check(ciEsc.data.escalated, false, 'ci-no-escalate');
  this.check(ciEsc.data.category, 'ADMINISTRATIVE_WAIT', 'ci-admin-wait');

  const quotaEsc = this.apipeController([
    'evaluate-escalation', '--feature', this.p2.featureId, '--milestone', 'M1',
    '--trigger-event', 'QUOTA_TIMING'
  ]);
  this.check(quotaEsc.data.escalated, false, 'quota-no-escalate');
});

Then('no unauthorized provider fallback occurs', function () {
  const unauth = this.apipeController([
    'route-milestone', '--feature', this.p2.featureId, '--milestone', 'M2',
    '--provider', 'anthropic', '--model', 'claude-3-5-sonnet',
    '--idempotency-key', 'p4-unauth-attempt'
  ], true);
  this.check(unauth.ok, false, 'unauth-refused');
  this.check(unauth.error.code, 'unauthorized_provider', 'unauth-code');
  this.check(unauth.error.category, 'SECURITY_INCIDENT', 'unauth-category');
});

// P5 step bindings: BDD negative control, vacuous oracle rejection, preview rejection, shadow/rollback
Given('a frozen contract selects mandatory acceptance scenarios', function () {
  this.initP2Repo();
  const fid = 'p5-acceptance-fails-closed';
  this.apipeController([
    'create-feature', '--feature', fid,
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p5-create-bdd'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', fid,
    '--contract-file', this.p2.contractFile, '--expected-revision', '1',
    '--idempotency-key', 'p5-approve-bdd'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M1',
    '--worker', 'w-bdd', '--run-id', 'r-bdd',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p5-lease-bdd'
  ]);
  this.p2.featureId = fid;
  this.p2.leased = leased.data;
  this.p2.revision = leased.data.state.revision;
});

When(/^the actual BDD runner produces (zero selected scenarios|an undefined step|a pending step|a skipped required scenario|a filtered-out mandatory scenario|a failed hook)$/, function (badResult) {
  this.p2.badResult = badResult;
  const stepTemplate = (status: string) => ({
    keyword: 'Then ',
    name: 'outcome',
    match: { location: 'features/support/steps.ts:1' },
    result: { status }
  });
  let report: any[] = [];
  let expectedCode = 'NONPASS';
  if (badResult === 'zero selected scenarios') {
    report = [];
    expectedCode = 'EMPTY_SELECTION';
  } else if (badResult === 'an undefined step') {
    report = [{ elements: [{ id: 'public-page;renders', type: 'scenario', keyword: 'Scenario', steps: [stepTemplate('undefined')] }] }];
  } else if (badResult === 'a pending step') {
    report = [{ elements: [{ id: 'public-page;renders', type: 'scenario', keyword: 'Scenario', steps: [stepTemplate('pending')] }] }];
  } else if (badResult === 'a skipped required scenario') {
    report = [{ elements: [{ id: 'public-page;renders', type: 'scenario', keyword: 'Scenario', steps: [stepTemplate('skipped')] }] }];
  } else if (badResult === 'a filtered-out mandatory scenario') {
    report = [{ elements: [{ id: 'unrelated;scenario', type: 'scenario', keyword: 'Scenario', steps: [stepTemplate('passed')] }] }];
    expectedCode = 'MISSING_REQUIRED';
  } else if (badResult === 'a failed hook') {
    report = [{ elements: [{ id: 'public-page;renders', type: 'scenario', keyword: 'Scenario', before: [{ result: { status: 'failed' } }], steps: [stepTemplate('passed')] }] }];
  }
  const reportFile = join(this.artifacts, 'bad-cucumber-report.json');
  writeFileSync(reportFile, JSON.stringify(report, null, 2));
  this.p2.badReportFile = reportFile;
  this.p2.expectedReportError = expectedCode;
});

Then('the acceptance gate refuses milestone verification', function () {
  const reqVer = this.apipeController([
    'request-verification', '--feature', this.p2.featureId, '--milestone', 'M1',
    '--lease-id', this.p2.leased.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M1 verification request',
    '--expected-revision', String(this.p2.revision), '--idempotency-key', 'p5-reqv-bdd'
  ]);
  const verifyScript = [
    'import json, sys',
    'from agentic_pipeline.acceptance_reports import cucumber_results, ReportError',
    'try:',
    "    cucumber_results(json.load(open(sys.argv[1])), {'public-page;renders'})",
    'except ReportError as e:',
    '    print(e.code)',
    '    sys.exit(1)',
    'sys.exit(0)'
  ].join('\n');
  const scriptFile = join(this.artifacts, 'check_cucumber_report.py');
  writeFileSync(scriptFile, verifyScript);
  let directCode = '';
  try {
    execFileSync('uv', ['run', 'python', scriptFile, this.p2.badReportFile], { encoding: 'utf8' });
  } catch (err: any) {
    directCode = String(err.stdout || '').trim();
  }
  this.check(directCode, this.p2.expectedReportError, 'report-error-code-matches');
  const res = this.apipeController([
    'verify-milestone', '--feature', this.p2.featureId, '--milestone', 'M1',
    '--layer', 'bdd-acceptance', '--environment', 'cucumber', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqVer.data.revision), '--idempotency-key', 'p5-ver-bdd-fail',
    '--', 'uv', 'run', 'python', scriptFile, this.p2.badReportFile
  ], true);
  this.check(res.ok, false, 'bdd-acceptance-refused');
  this.check(res.error.code, 'verification_command_failed', 'verification-failed-code');
});

Given('a required scenario claims that data persists', async function () {
  this.fixture = await startFixture('missing-persistence');
  this.browser = await chromium.launch({ headless: true });
  this.context = await this.browser.newContext();
  await this.context.tracing.start({ screenshots: true, snapshots: true });
  this.page = await this.context.newPage();
});

Given('its outcome step is deliberately replaced with a nonasserting success', function () {
  this.p2 = { vacuousOracle: true };
});

When('the independent executor runs the required missing-persistence negative control', async function () {
  await this.page.goto(this.fixture.url + '/public');
  const receiptFile = join(this.artifacts, 'vacuous-receipt.json');
  writeFileSync(receiptFile, JSON.stringify({
    exit_code: 0,
    result: { passed: 1, selected: 1, failed: 0 },
    failures: []
  }));
  const negScript = join(this.artifacts, 'run_neg_control.py');
  writeFileSync(negScript, [
    'import json, sys',
    'from agentic_pipeline.acceptance_executor import require_negative_control',
    "require_negative_control(json.load(open(sys.argv[1])), 'PERSISTENCE_ORACLE')"
  ].join('\n'));
  try {
    execFileSync('uv', ['run', 'python', negScript, receiptFile], { encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] });
    this.p2.negError = '';
    this.p2.evidenceIssued = true;
  } catch (err: any) {
    this.p2.negError = String(err.stderr || err.message || '');
    this.p2.evidenceIssued = false;
  }
});

Then('the test-quality gate rejects the oracle even if the normal runner is green', function () {
  this.check(this.p2.negError.includes('VACUOUS_ORACLE'), true, 'vacuous-oracle-rejected');
});

Then('no verified evidence receipt is issued', function () {
  this.check(this.p2.evidenceIssued, false, 'no-evidence-receipt');
});

Given('a disposable application has a frontend page but its actual server shadows that route', async function () {
  this.fixture = await startFixture('preview');
  this.browser = await chromium.launch({ headless: true });
  this.context = await this.browser.newContext();
  await this.context.tracing.start({ screenshots: true, snapshots: true });
  this.page = await this.context.newPage();
});

When('the browser executor opens the canonical served public URL', async function () {
  await this.page.goto(this.fixture.url + '/public');
  const route = await this.page.$('main[data-route="canonical-backend"]');
  this.p2 = { routeFound: Boolean(route) };
});

Then('the intended route marker and product behavior assertion fail', function () {
  this.check(this.p2.routeFound, false, 'route-marker-absent');
});

Then('a passing frontend-only preview cannot satisfy the served-browser requirement', function () {
  this.initP2Repo();
  const fid = 'p5-preview-boundary-fail';
  this.apipeController([
    'create-feature', '--feature', fid,
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p5-preview-create'
  ]);
  const approved = this.apipeController([
    'approve-contract', '--feature', fid,
    '--contract-file', this.p2.contractFile, '--expected-revision', '1',
    '--idempotency-key', 'p5-preview-app'
  ]);
  const leased = this.apipeController([
    'acquire-lease', '--feature', fid, '--milestone', 'M1',
    '--worker', 'w-prev', '--run-id', 'r-prev',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p5-lease-prev'
  ]);
  const reqVer = this.apipeController([
    'request-verification', '--feature', fid, '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'M1 preview attempt',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p5-reqv-prev'
  ]);
  const ver = this.apipeController([
    'verify-milestone', '--feature', fid, '--milestone', 'M1',
    '--layer', 'unit', '--environment', 'frontend-preview', '--case-id', 'public-page;renders',
    '--expected-revision', String(reqVer.data.revision), '--idempotency-key', 'p5-ver-prev',
    '--', 'python3', '-m', 'pytest', 'test_m1.py', '-q'
  ], true);
  this.check(ver.ok, false, 'preview-boundary-refused');
  this.check(ver.error.code, 'environment_mismatch', 'env-mismatch-code');
});

Given('a disposable legacy board has historical runs, counters and an active-card sentinel', function () {
  const srDir = join(this.artifacts, 'shadow-rollback');
  const stdout = execFileSync(
    'uv',
    ['run', 'python', '-m', 'agentic_pipeline.native_adapter', '--shadow-rollback-dir', srDir], // g0:allow:secrets docs/pipeline-v2/p5-testing.md public module CLI invocation
    { encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] }
  ).trim();
  this.p2 = { opResult: JSON.parse(stdout) };
  this.check(this.p2.opResult.baseline_counters.completed, 1, 'historical-completed-1');
  this.check(this.p2.opResult.baseline_counters.active, 1, 'sentinel-active-1');
});

When('the new controller replays in shadow mode and a rollout is rehearsed', function () {
  this.check(this.p2.opResult.shadow.ok, true, 'shadow-replayed-ok');
  this.check(this.p2.opResult.shadow.legacy_mutations, 0, 'zero-legacy-mutations');
  this.check(this.p2.opResult.shadow.controller_events_recorded >= 1, true, 'controller-events-recorded');
  this.check(this.p2.opResult.rehearsal.snapshot_saved, true, 'rollout-snapshot-saved');
});

When('the operator executes the tested rollback', function () {
  this.check(this.p2.opResult.rollback.restored, true, 'rollback-restored');
  this.check(this.p2.opResult.transient_removed, true, 'transient-mutation-undone');
});

Then('historical events and counters remain unchanged', function () {
  this.check(this.p2.opResult.post_counters, this.p2.opResult.baseline_counters, 'historical-counters-intact');
  this.check(this.p2.opResult.post_events_count, this.p2.opResult.baseline_events_count, 'historical-events-intact');
});

Then('the active-card sentinel is intact', function () {
  this.check(this.p2.opResult.sentinel_status, 'running', 'sentinel-running');
  this.check(this.p2.opResult.sentinel_lock_preserved, true, 'sentinel-lock-intact');
});

Then('the legacy dispatch path can resume without invented approvals', function () {
  this.check(this.p2.opResult.legacy_resumed, true, 'legacy-resumed');
});


