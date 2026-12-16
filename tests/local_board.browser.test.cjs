// Run with: node --test tests/local_board.browser.test.cjs
// Requires the project's Playwright dependency and an installed Chromium browser.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const { mkdtemp, rm } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { basename, dirname, join, resolve } = require('node:path');
const { once } = require('node:events');
const { chromium } = require('playwright');

const repo = resolve(__dirname, '..');
const python = process.env.APIPE_TEST_PYTHON || join(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');

test('board creates and edits cards, handles stale edits, and works at mobile width', { timeout: 60000 }, async () => {
  const scratchRoot = resolve(process.env.APIPE_TEST_TMPDIR || tmpdir());
  const scratch = await mkdtemp(join(scratchRoot, 'apipe-board-browser-'));
  const child = spawn(python, ['-m', 'agentic_pipeline.local_board', '--init-db', join(scratch, 'board.db'), '--port', '0'], {
    cwd: repo, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, TEMP: scratch, TMP: scratch },
  });
  let browser;
  try {
    let stderr = '';
    child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
    const url = await new Promise((resolveUrl, reject) => {
      let stdout = '';
      const timer = setTimeout(() => reject(new Error('board did not start')), 10000);
      child.stdout.setEncoding('utf8').on('data', chunk => {
        stdout += chunk;
        const match = stdout.match(/Board: (http:\/\/127\.0\.0\.1:\d+\/)/);
        if (match) { clearTimeout(timer); resolveUrl(match[1]); }
      });
      child.once('exit', code => { clearTimeout(timer); reject(new Error(`board exited ${code}: ${stderr}`)); });
      child.once('error', reject);
    });
    browser = await chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH } : {}) });
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const page = await context.newPage();
    await page.goto(url);
    await page.getByRole('heading', { name: 'Draft 0' }).waitFor();
    await page.getByRole('button', { name: 'New feature' }).press('Enter');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'feature_id');
    await page.getByLabel('Feature ID').fill('browser-test');
    await page.getByLabel('Repository').fill('example/repo');
    await page.getByLabel('Worktree path').fill(scratch);
    await page.getByLabel('Branch').fill('main');
    await page.getByLabel('Base commit SHA').fill('a'.repeat(40));
    await page.getByRole('button', { name: 'Create draft' }).click();
    await page.getByRole('heading', { name: 'browser-test', exact: true }).waitFor();
    await page.getByText('No milestones recorded.', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'New feature' }).click();
    await page.getByLabel('Feature ID').fill('browser-parent');
    await page.getByLabel('Repository').fill('example/repo');
    await page.getByLabel('Worktree path').fill(scratch);
    await page.getByLabel('Branch').fill('main');
    await page.getByLabel('Base commit SHA').fill('a'.repeat(40));
    await page.getByRole('button', { name: 'Create draft' }).click();
    await page.getByRole('heading', { name: 'browser-parent', exact: true }).waitFor();
    execFileSync(python, ['-c', `import sys
from agentic_pipeline.controller import Controller
from agentic_pipeline.testing_contracts import contract_hash
Controller(sys.argv[1]).enqueue_outbox('browser-parent', action_type='native_review_handoff', target_id='task', payload={}, idempotency_key='fixture-outbox')`, join(scratch, 'board.db')], { cwd: repo, env: { ...process.env, TEMP: scratch, TMP: scratch } });
    await page.evaluate(() => refreshRecordedState());
    await page.getByText(/Existing actions prevent adding dependencies/).waitFor();
    await page.getByLabel('Feature dependencies').fill('browser-test');
    assert.equal(await page.getByRole('button', { name: 'Save dependencies' }).isDisabled(), true);
    await page.getByLabel('Feature dependencies').fill('');
    assert.equal(await page.getByRole('button', { name: 'Save dependencies' }).isDisabled(), false);
    await page.getByRole('button', { name: /browser-test/ }).click();
    await page.getByRole('heading', { name: 'browser-test', exact: true }).waitFor();
    await page.getByLabel('Feature dependencies').fill('browser-parent');
    await page.getByRole('button', { name: 'Save dependencies' }).press('Enter');
    await page.waitForFunction(() => document.querySelector('#dependency-status').textContent === 'Saved.', null, { timeout: 5000 })
      .catch(async () => { throw new Error(`dependency save: ${await page.locator('#dependency-status').textContent()}`); });
    await page.getByText('WAIT FOR DEPENDENCIES', { exact: true }).waitFor();
    if (process.env.APIPE_BOARD_SCREENSHOT) await page.screenshot({ path: process.env.APIPE_BOARD_SCREENSHOT, fullPage: true });
    await page.getByLabel('Feature dependencies').fill('');
    await page.getByRole('button', { name: 'Save dependencies' }).click();
    await page.waitForFunction(() => document.querySelector('#dependency-status').textContent === 'Saved.');
    await page.getByLabel('Title').fill('Browser test feature');
    await page.getByLabel('Description').fill('Initial description');
    await page.getByRole('button', { name: 'Save details' }).click();
    await page.waitForFunction(() => document.querySelector('#edit-status').textContent === 'Saved.');

    // A user may type again after the save POST but before its detail refresh.
    let releaseDetail, detailRequested;
    const heldDetail = new Promise(resolve => { releaseDetail = resolve; });
    const detailStarted = new Promise(resolve => { detailRequested = resolve; });
    await page.route('**/api/cards/browser-test', async route => {
      if (route.request().method() === 'GET') { detailRequested(); await heldDetail; }
      await route.continue();
    });
    await page.getByLabel('Description').fill('Saved during request');
    await page.getByRole('button', { name: 'Save details' }).click();
    await detailStarted;
    await page.getByLabel('Title').fill('Newer unsaved edit');
    releaseDetail();
    await page.getByText('Saved previous changes; newer edits are not saved yet.', { exact: true }).waitFor({ timeout: 5000 })
      .catch(async () => { throw new Error(`edit status: ${await page.locator('#edit-status').textContent()}; global: ${await page.locator('#global-status').textContent()}; revision: ${await page.locator('#edit-form').getAttribute('data-revision')}; facts: ${await page.locator('#facts').textContent()}`); });
    assert.equal(await page.getByLabel('Title').inputValue(), 'Newer unsaved edit');
    await page.unroute('**/api/cards/browser-test');

    // A dirty dependency field must not make a details save report unsaved newer edits.
    await page.getByLabel('Title').fill('Browser test feature');
    await page.getByLabel('Description').fill('Saved with dependency dirty');
    await page.getByLabel('Feature dependencies').fill('browser-parent');
    await page.getByRole('button', { name: 'Save details' }).click();
    await page.waitForFunction(() => document.querySelector('#edit-status').textContent === 'Saved.', null, { timeout: 5000 })
      .catch(async () => { throw new Error(`edit status with dirty dependencies: ${await page.locator('#edit-status').textContent()}`); });
    assert.equal(await page.getByLabel('Feature dependencies').inputValue(), 'browser-parent');
    await page.getByLabel('Feature dependencies').fill('');

    const other = await context.newPage();
    await other.goto(url);
    await other.getByRole('button', { name: /Browser test feature/ }).click();
    await other.getByLabel('Title').fill('Updated in second tab');
    await other.getByRole('button', { name: 'Save details' }).click();
    await other.getByText('Saved.', { exact: true }).waitFor();
    await page.getByLabel('Title').fill('My unsaved edit');
    await page.getByRole('button', { name: 'Save details' }).click();
    await page.getByText(/changed elsewhere/i).waitFor();
    assert.equal(await page.getByLabel('Title').inputValue(), 'My unsaved edit');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);

    // Populate the existing controller through its real API, not a mocked response.
    const fixture = `
import sys
from agentic_pipeline.controller import Controller
from agentic_pipeline.testing_contracts import contract_hash
c = Controller(sys.argv[1])
s = c.get_feature('browser-test')
contract = {'id':'feature','version':1,'schema_version':2,'contract_sha256':'0'*64,
 'requirements':[{'id':'REQ-1','description':'First','assurance':[{'kind':'scenario','reference':'first'}]},
                 {'id':'REQ-2','description':'Second','assurance':[{'kind':'scenario','reference':'second'}]}],
 'coverage':[{'requirement_id':'REQ-1','case_ids':['first'],'layer':'unit'},
             {'requirement_id':'REQ-2','case_ids':['second'],'layer':'unit'},
             {'requirement_id':'REQ-1','case_ids':['first'],'layer':'integration'},
             {'requirement_id':'REQ-2','case_ids':['second'],'layer':'integration'}],
 'milestones':[{'id':'M1','depends_on':[],'requirements':['REQ-1'],'case_ids':['first'],'failure_case_ids':['first'],'surfaces':['controller'],'risk':'low','architecture':'controller-sqlite','visible_behavior':False},
               {'id':'M2','depends_on':['M1'],'requirements':['REQ-2'],'case_ids':['second'],'failure_case_ids':['second'],'surfaces':['controller'],'risk':'low','architecture':'controller-sqlite','visible_behavior':False}]}
s = c.approve_contract('browser-test', contract=contract, expected_revision=s['revision'], approver='planner', idempotency_key='fixture-contract')
c.record_spec_verification('browser-test', verifier='spec-verifier', planner='fixture-planner', contract_hash=contract_hash(contract), verdict='ACCEPTED', findings=[])
c.acquire_lease('browser-test','M1',worker_id='<img src=x>',run_id='run-1',expected_revision=s['revision'],idempotency_key='fixture-lease')
`;
    execFileSync(python, ['-c', fixture, join(scratch, 'board.db')], { cwd: repo, env: { ...process.env, TEMP: scratch, TMP: scratch } });
    await other.reload();
    await other.getByRole('button', { name: /Updated in second tab/ }).click();
    const milestones = other.locator('#milestones > li');
    await milestones.first().waitFor();
    assert.equal(await other.getByLabel('Feature dependencies').isDisabled(), true);
    assert.equal(await other.getByRole('button', { name: 'Save dependencies' }).isDisabled(), true);
    assert.equal(await milestones.count(), 2);
    assert.match(await milestones.nth(0).innerText(), /M1 · RUNNING/);
    assert.match(await milestones.nth(0).innerText(), /No milestone dependencies/);
    assert.match(await milestones.nth(0).innerText(), /Worker: <img src=x> · Run: run-1/);
    assert.equal(await milestones.nth(0).locator('img').count(), 0);
    assert.match(await milestones.nth(1).innerText(), /M2 · QUEUED/);
    assert.match(await milestones.nth(1).innerText(), /Depends on: M1/);
    assert.match(await milestones.nth(1).innerText(), /No active run recorded/);

    // An external lifecycle update refreshes recorded runs without touching edits
    // or silently advancing the edit revision.
    await other.getByLabel('Title').fill('Unsaved while the worker updates');
    const revisionBeforeCheckpoint = Number(await other.locator('#facts dd').last().innerText());
    const checkpoint = `
import sys
from agentic_pipeline.controller import Controller
from agentic_pipeline.testing_contracts import contract_hash
c = Controller(sys.argv[1])
s = c.get_feature('browser-test')
c.record_checkpoint('browser-test','M1',lease_id=s['active_leases'][0]['lease_id'],head_sha=s['head_sha'],changed_paths=[],tests_run=[],open_criteria=[],owned_resources=[],next_command=[],expected_revision=s['revision'],idempotency_key='fixture-checkpoint')
`;
    execFileSync(python, ['-c', checkpoint, join(scratch, 'board.db')], { cwd: repo, env: { ...process.env, TEMP: scratch, TMP: scratch } });
    await other.getByText('M1 · CHECKPOINTED', { exact: true }).waitFor({ timeout: 16000 });
    assert.match(await other.locator('#history').textContent(), /checkpoint/i);
    assert.equal(Number(await other.locator('#facts dd').last().innerText()), revisionBeforeCheckpoint + 1);
    assert.match(await milestones.nth(0).innerText(), /No active run recorded/);
    assert.equal(await other.getByLabel('Title').inputValue(), 'Unsaved while the worker updates');
    await other.getByRole('button', { name: 'Save details' }).click();
    await other.getByText(/changed elsewhere/i).waitFor();
    assert.equal(await other.getByLabel('Title').inputValue(), 'Unsaved while the worker updates');

    // An older response must not replace newer cards or clear a newer failure.
    const race = await other.evaluate(async () => {
      const original = window.fetch;
      const card = title => ({ cards: [{ feature_id: 'race', title, feature_state: 'DRAFT' }] });
      const response = value => new Response(JSON.stringify(value), { status: 200, headers: { 'Content-Type': 'application/json' } });
      try {
        let resolveOld;
        let count = 0;
        window.fetch = () => ++count === 1 ? new Promise(resolve => { resolveOld = resolve; }) : Promise.resolve(response(card('New state')));
        const old = refresh();
        await refresh();
        resolveOld(response(card('Old state')));
        await old;
        const latest = document.querySelector('#board').textContent;

        count = 0;
        window.fetch = () => ++count === 1 ? new Promise(resolve => { resolveOld = resolve; }) : Promise.reject(new Error('connection failed'));
        const staleSuccess = refresh();
        await refresh();
        resolveOld(response(card('Stale success')));
        await staleSuccess;
        return { latest, afterFailure: document.querySelector('#board').textContent,
                 status: document.querySelector('#global-status').textContent,
                 busy: document.querySelector('#board').getAttribute('aria-busy') };
      } finally { window.fetch = original; }
    });
    assert.match(race.latest, /New state/);
    assert.doesNotMatch(race.latest, /Old state/);
    assert.match(race.afterFailure, /New state/);
    assert.match(race.status, /Could not load features/);
    assert.equal(race.busy, 'false');
    await context.close();
  } finally {
    if (browser) await browser.close();
    if (child.exitCode === null) { child.kill(); await once(child, 'exit').catch(() => {}); }
    if (dirname(resolve(scratch)) !== scratchRoot || !basename(scratch).startsWith('apipe-board-browser-')) throw new Error('unsafe scratch path');
    await rm(scratch, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test('checkpoint, block and request-verification buttons are journaled as human-board', { timeout: 90000 }, async () => {
  const scratchRoot = resolve(process.env.APIPE_TEST_TMPDIR || tmpdir());
  const scratch = await mkdtemp(join(scratchRoot, 'apipe-board-browser-'));
  const child = spawn(python, ['-m', 'agentic_pipeline.local_board', '--init-db', join(scratch, 'board.db'), '--port', '0'], {
    cwd: repo, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, TEMP: scratch, TMP: scratch },
  });
  let browser;
  try {
    let stderr = '';
    child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
    const url = await new Promise((resolveUrl, reject) => {
      let stdout = '';
      const timer = setTimeout(() => reject(new Error('board did not start')), 10000);
      child.stdout.setEncoding('utf8').on('data', chunk => {
        stdout += chunk;
        const match = stdout.match(/Board: (http:\/\/127\.0\.0\.1:\d+\/)/);
        if (match) { clearTimeout(timer); resolveUrl(match[1]); }
      });
      child.once('exit', code => { clearTimeout(timer); reject(new Error(`board exited ${code}: ${stderr}`)); });
      child.once('error', reject);
    });
    // One leased feature per button: each request consumes the milestone's active run.
    const fixture = `
import os, sys
from agentic_pipeline.controller import Controller
from agentic_pipeline.testing_contracts import contract_hash
c = Controller(sys.argv[1])
contract = {'id':'feature','version':1,'schema_version':2,'contract_sha256':'0'*64,
 'requirements':[{'id':'REQ-1','description':'First','assurance':[{'kind':'scenario','reference':'s;one'}]}],
 'coverage':[{'requirement_id':'REQ-1','case_ids':['s;one'],'layer':'unit'},
             {'requirement_id':'REQ-1','case_ids':['s;one'],'layer':'integration'}],
 'milestones':[{'id':'M1','depends_on':[],'requirements':['REQ-1'],'case_ids':['s;one'],'failure_case_ids':['s;one'],
                'surfaces':['controller'],'risk':'low','architecture':'controller-sqlite','visible_behavior':False}]}
for fid in ('btn-checkpoint', 'btn-block', 'btn-verify'):
    wt = os.path.join(sys.argv[2], fid)
    os.makedirs(wt)
    s = c.create_feature(fid, repository='owner/repo', worktree_path=wt, branch='main', base_sha='a'*40, idempotency_key='create-'+fid)
    s = c.approve_contract(fid, contract=contract, expected_revision=s['revision'], approver='planner', idempotency_key='approve-'+fid)
    c.record_spec_verification(fid, verifier='spec-verifier', planner='fixture-planner', contract_hash=contract_hash(contract), verdict='ACCEPTED', findings=[])
    c.acquire_lease(fid, 'M1', worker_id='w', run_id='run-'+fid, expected_revision=s['revision'], idempotency_key='lease-'+fid)
`;
    execFileSync(python, ['-c', fixture, join(scratch, 'board.db'), scratch], { cwd: repo, env: { ...process.env, TEMP: scratch, TMP: scratch } });
    browser = await chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH } : {}) });
    const page = await (await browser.newContext({ viewport: { width: 1000, height: 900 } })).newPage();
    await page.goto(url);

    for (const [fid, button, state, reason] of [
      ['btn-checkpoint', 'Request checkpoint for M1', 'M1 · CHECKPOINTED'],
      ['btn-block', 'Block on external prerequisite for M1', 'M1 · BLOCKED EXTERNAL', 'waiting on upstream'],
      ['btn-verify', 'Request verification for M1', 'M1 · VERIFYING'],
    ]) {
      await page.reload();
      await page.locator('#board').getByText(fid, { exact: false }).first().click();
      await page.locator('#milestones > li').first().waitFor();
      if (reason) await page.getByLabel('Reason for blocking (required to block)').fill(reason);
      await page.getByRole('button', { name: button }).click();
      await page.getByText('Request accepted by the controller.').waitFor({ timeout: 10000 });
      await page.getByText(state, { exact: true }).waitFor({ timeout: 16000 });
      await page.locator('#history-details summary').click();
      await page.getByRole('button', { name: 'Load full history' }).click();
      await page.locator('#history-full li').last().waitFor();
      assert.match(await page.locator('#history-full li').last().innerText(), /Actor: human-board/, fid);
    }
  } finally {
    if (browser) await browser.close();
    if (child.exitCode === null) { child.kill(); await once(child, 'exit').catch(() => {}); }
    if (dirname(resolve(scratch)) !== scratchRoot || !basename(scratch).startsWith('apipe-board-browser-')) throw new Error('unsafe scratch path');
    await rm(scratch, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});
