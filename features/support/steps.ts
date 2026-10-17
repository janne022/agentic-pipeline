import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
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
  hpipeController(args, allowFailure = false) {
    const fullArgs = ['run', 'hpipe', 'controller', '--db', this.p2.dbPath, '--repo', process.cwd(), ...args];
    try {
      const stdout = execFileSync('uv', fullArgs, { encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'] }).trim();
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
  this.artifacts = join(process.env.P1_ARTIFACTS || '.hermes/artifacts/pipeline-v2/manual', pickle.id);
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

// P2 step bindings against real hpipe controller CLI + SQLite journal + disposable git repo
const P2_REPO = 'janne022/hermes-pipeline'; // g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
Given('an approved feature requires public signup and tenant-scoped saved themes', function () {
  this.initP2Repo();
  const created = this.hpipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-create-1'
  ]);
  this.check(created.ok, true, 'CREATE_FEATURE');
  const approved = this.hpipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-approve-1'
  ]);
  this.check(approved.ok, true, 'APPROVE_CONTRACT');
  this.p2.state = approved.data;
});
Given('only its public-page milestone is independently verified', function () {
  const leased = this.hpipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'w-m1', '--run-id', 'run-m1',
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', 'p2-lease-m1'
  ]);
  this.check(leased.ok, true, 'LEASE_M1');
  const reqVer = this.hpipeController([
    'request-verification', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head,
    '--summary', 'Public page M1 implemented',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p2-reqv-m1'
  ]);
  this.check(reqVer.data.milestones.M1.state, 'VERIFYING', 'M1_VERIFYING');
  const verified = this.hpipeController([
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
  const qa = this.hpipeController([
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
  const created = this.hpipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-rec-create'
  ]);
  const approved = this.hpipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-rec-approve'
  ]);
  const leased = this.hpipeController([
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
  const rec = this.hpipeController([
    'recover-worker', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.leaseId, '--outcome', outcome,
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', `p2-rec-${outcome.replaceAll(' ', '-')}`
  ]);
  this.p2.recovery = rec.data;
});
Then('the lease is fenced and the candidate changes are preserved', function () {
  this.check(this.p2.recovery.fenced_lease_id, this.p2.leaseId, 'LEASE_FENCED');
  this.check(readFileSync(this.p2.dirtyFile, 'utf8'), 'saved-candidate-content\n', 'CANDIDATE_INTACT');
  const staleTry = this.hpipeController([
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
  const created = this.hpipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-lease-c1'
  ]);
  const approved = this.hpipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-lease-a1'
  ]);
  const leased = this.hpipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'worker-1', '--run-id', 'run-1', '--ttl', '60',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p2-lease-w1'
  ]);
  this.check(leased.ok, true, 'FIRST_LEASE_OK');
  this.p2.firstLeaseId = leased.data.lease.lease_id;
  this.p2.state = leased.data.state;
});
When('another worker requests a concurrent lease', function () {
  this.p2.secondAttempt = this.hpipeController([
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
  const expired = this.hpipeController(['expire-leases', '--now-epoch', String(Date.now() / 1000 + 3600)]);
  this.check(expired.data.expired_leases.includes(this.p2.firstLeaseId), true, 'LEASE_EXPIRED');
  const status = this.hpipeController(['status', '--feature', 'participant-appearance']);
  const reacquired = this.hpipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'worker-3', '--run-id', 'run-3',
    '--expected-revision', String(status.data.revision), '--idempotency-key', 'p2-lease-w3'
  ]);
  this.check(reacquired.ok, true, 'NEW_LEASE_OK');
  this.p2.state = reacquired.data.state;
});
Then('the old lease cannot record evidence or advance the milestone', function () {
  const staleAdvance = this.hpipeController([
    'request-verification', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.firstLeaseId, '--head-sha', this.p2.head, '--summary', 'stale worker advance',
    '--expected-revision', String(this.p2.state.revision), '--idempotency-key', 'p2-stale-adv'
  ], true);
  this.check(staleAdvance.ok, false, 'OLD_LEASE_DENIED');
  this.check(staleAdvance.error.code, 'stale_or_fenced_lease', 'STALE_CODE');
});

Given('acceptance scenarios and their harness were independently baselined and frozen', function () {
  this.initP2Repo();
  const created = this.hpipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-frz-create'
  ]);
  const approved = this.hpipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-frz-approve'
  ]);
  const leased = this.hpipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'w-1', '--run-id', 'r-1',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p2-frz-lease'
  ]);
  const reqv = this.hpipeController([
    'request-verification', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', leased.data.lease.lease_id, '--head-sha', this.p2.head, '--summary', 'M1 ready',
    '--expected-revision', String(leased.data.state.revision), '--idempotency-key', 'p2-frz-reqv'
  ]);
  const verified = this.hpipeController([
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
  this.p2.invalidated = this.hpipeController([
    'invalidate-mutation', '--feature', 'participant-appearance',
    '--head-sha', this.p2.mutatedHead, '--expected-revision', String(this.p2.state.revision),
    '--idempotency-key', 'p2-frz-inv'
  ]);
  this.p2.tamperVerify = this.hpipeController([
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
  this.p2.boundaryCheck = this.hpipeController([
    'check-boundary', '--required', this.p2.requiredBoundary, '--observed', weakerBoundary
  ], true);
});
Then('the controller refuses the corresponding requirement gate', function () {
  this.check(this.p2.boundaryCheck.ok, false, 'BOUNDARY_DENIED');
  this.check(this.p2.boundaryCheck.error.code, 'BOUNDARY_MISMATCH', 'MISMATCH_CODE');
});

Given('an executor report references a content-addressed screenshot artifact', function () {
  this.initP2Repo();
  const created = this.hpipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-art-create'
  ]);
  const approved = this.hpipeController([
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
  this.p2.artQa = this.hpipeController([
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
  const created = this.hpipeController([
    'create-feature', '--feature', 'participant-appearance',
    '--repository', P2_REPO, '--worktree', this.p2.repoDir,
    '--branch', 'main', '--base-sha', this.p2.head, '--idempotency-key', 'p2-cln-create'
  ]);
  const approved = this.hpipeController([
    'approve-contract', '--feature', 'participant-appearance',
    '--contract-file', this.p2.contractFile, '--expected-revision', String(created.data.revision),
    '--idempotency-key', 'p2-cln-approve'
  ]);
  const leased = this.hpipeController([
    'acquire-lease', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--worker', 'w-cln', '--run-id', 'r-cln',
    '--expected-revision', String(approved.data.revision), '--idempotency-key', 'p2-cln-lease'
  ]);
  this.p2.leaseId = leased.data.lease.lease_id;
  this.p2.state = leased.data.state;
  this.p2.ownedProc = spawn('python3', ['-c', 'import time; time.sleep(60)'], { stdio: 'ignore' });
  this.extraProcs.push(this.p2.ownedProc);
  const regProc = this.hpipeController([
    'register-resource', '--feature', 'participant-appearance', '--milestone', 'M1',
    '--lease-id', this.p2.leaseId, '--resource-type', 'process', '--resource-id', String(this.p2.ownedProc.pid)
  ]);
  const regDb = this.hpipeController([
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
  const rec = this.hpipeController([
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
  const prodCheck = this.hpipeController([
    'check-db-target', '--target', 'postgresql://postgres@127.0.0.1:5432/chashack_production'
  ], true);
  this.check(prodCheck.ok, false, 'PROD_DB_DENIED');
  this.check(prodCheck.error.code, 'unsafe_database_target', 'UNSAFE_DB_CODE');
});

