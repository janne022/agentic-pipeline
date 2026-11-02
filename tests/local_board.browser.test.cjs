// Run with: node --test tests/local_board.browser.test.cjs
// Requires the project's Playwright dependency and an installed Chromium browser.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { mkdtemp, rm } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { basename, dirname, join, resolve } = require('node:path');
const { once } = require('node:events');
const { chromium } = require('playwright');

const repo = resolve(__dirname, '..');
const python = process.env.HPIPE_TEST_PYTHON || join(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');

test('board creates and edits cards, handles stale edits, and works at mobile width', { timeout: 60000 }, async () => {
  const scratchRoot = resolve(process.env.HPIPE_TEST_TMPDIR || tmpdir());
  const scratch = await mkdtemp(join(scratchRoot, 'hpipe-board-browser-'));
  const child = spawn(python, ['-m', 'hermes_pipeline.local_board', '--init-db', join(scratch, 'board.db'), '--port', '0'], {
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
    await page.getByLabel('Title').fill('Browser test feature');
    await page.getByLabel('Description').fill('Initial description');
    await page.getByRole('button', { name: 'Save details' }).click();
    await page.getByText('Saved.', { exact: true }).waitFor();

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
    await page.getByText('Saved previous changes; newer edits are not saved yet.', { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Title').inputValue(), 'Newer unsaved edit');
    await page.unroute('**/api/cards/browser-test');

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
    await context.close();
  } finally {
    if (browser) await browser.close();
    if (child.exitCode === null) { child.kill(); await once(child, 'exit').catch(() => {}); }
    if (dirname(resolve(scratch)) !== scratchRoot || !basename(scratch).startsWith('hpipe-board-browser-')) throw new Error('unsafe scratch path');
    await rm(scratch, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});
