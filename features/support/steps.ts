import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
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
