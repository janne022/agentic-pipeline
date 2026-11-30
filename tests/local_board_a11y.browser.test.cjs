// Run with: node --test tests/local_board_a11y.browser.test.cjs
// Requires the project's Playwright and axe-core dev dependencies and an installed Chromium browser.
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
const axeSource = require.resolve('axe-core/axe.min.js');

async function violations(page, label) {
  await page.addScriptTag({ path: axeSource });
  const result = await page.evaluate(() => axe.run(document, { resultTypes: ['violations'] }));
  const serious = result.violations.filter(v => v.impact === 'serious' || v.impact === 'critical');
  assert.deepEqual(serious.map(v => `${v.id}: ${v.nodes.map(n => n.target.join(' ')).join(', ')}`), [], `axe violations in ${label}`);
}

test('board is keyboard operable, announces status, shows history and passes axe', { timeout: 60000 }, async () => {
  const scratchRoot = resolve(process.env.APIPE_TEST_TMPDIR || tmpdir());
  const scratch = await mkdtemp(join(scratchRoot, 'apipe-board-browser-'));
  const env = { ...process.env, TEMP: scratch, TMP: scratch };
  const db = join(scratch, 'board.db');
  execFileSync(python, ['-c', `import sys
from agentic_pipeline.controller import Controller
c = Controller(sys.argv[1])
c.create_feature(feature_id='kbd-feature', repository='example/repo', worktree_path=sys.argv[2], branch='main', base_sha='a'*40, idempotency_key='fixture-create')`, db, scratch], { cwd: repo, env });
  const child = spawn(python, ['-m', 'agentic_pipeline.local_board', '--db', db, '--port', '0'], { cwd: repo, stdio: ['ignore', 'pipe', 'pipe'], env });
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
    const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
    await page.goto(url);
    await page.getByRole('button', { name: /kbd-feature/ }).waitFor();
    await violations(page, 'board');

    // Keyboard only: open the create panel and close it with Escape; focus returns to the opener.
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'new');
    await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'feature_id');
    await violations(page, 'create panel');
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('#create-panel').isHidden(), true);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'new');

    // Open a card with the keyboard; focus moves to the details heading.
    await page.getByRole('button', { name: /kbd-feature/ }).focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => document.activeElement.id === 'detail-heading');
    // Focus indicators are visible on keyboard focus.
    await page.getByRole('button', { name: 'Close feature details' }).focus();
    assert.notEqual(await page.evaluate(() => getComputedStyle(document.activeElement).outlineStyle), 'none');

    // History is loaded through the keyboard and announced in a live region.
    await page.getByText('Event history').click();
    await page.getByRole('button', { name: 'Load full history' }).focus();
    await page.keyboard.press('Enter');
    await page.getByText(/Showing \d+ recorded events/).waitFor();
    assert.equal(await page.locator('#history-status').getAttribute('role'), 'status');
    assert.equal(await page.locator('#history-full li').count(), 1);
    assert.match(await page.locator('#history-full li').first().innerText(), /#1 .*feature/i);
    await violations(page, 'details with history');

    // Escape from inside the details closes them and returns focus to the card.
    await page.locator('#title').focus();
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('#detail').isHidden(), true);
    await page.waitForFunction(() => document.activeElement.dataset.featureId === 'kbd-feature');
  } finally {
    if (browser) await browser.close();
    if (child.exitCode === null) { child.kill(); await once(child, 'exit').catch(() => null); }
    if (dirname(resolve(scratch)) !== scratchRoot || !basename(scratch).startsWith('apipe-board-browser-')) throw new Error('unsafe scratch path');
    await rm(scratch, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});
