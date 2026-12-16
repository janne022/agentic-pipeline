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

test('board explains the unresolved writer and unavailable verification', { timeout: 60000 }, async () => {
  const scratchRoot = resolve(process.env.APIPE_TEST_TMPDIR || tmpdir());
  const scratch = await mkdtemp(join(scratchRoot, 'apipe-board-hold-'));
  const db = join(scratch, 'board.db');
  const env = { ...process.env, TEMP: scratch, TMP: scratch };
  const server = spawn(python, ['-m', 'agentic_pipeline.local_board', '--init-db', db, '--port', '0'], { cwd: repo, env, stdio: ['ignore', 'pipe', 'pipe'] });
  let browser;
  try {
    const url = await new Promise((resolveUrl, reject) => {
      let stdout = '', stderr = '';
      const timer = setTimeout(() => reject(new Error('board did not start: ' + stderr)), 10000);
      server.stderr.setEncoding('utf8').on('data', data => { stderr += data; });
      server.stdout.setEncoding('utf8').on('data', data => {
        stdout += data;
        const match = stdout.match(/Board: (http:\/\/127\.0\.0\.1:\d+\/)/);
        if (match) { clearTimeout(timer); resolveUrl(match[1]); }
      });
      server.once('exit', code => { clearTimeout(timer); reject(new Error(`board exited ${code}: ${stderr}`)); });
    });
    const fixture = `
import sys
from agentic_pipeline.controller import Controller
from agentic_pipeline.testing_contracts import contract_hash
c = Controller(sys.argv[1])
s = c.create_feature('held', repository='example/repo', worktree_path=sys.argv[2], branch='main', base_sha='a'*40, idempotency_key='create')
contract = {'id':'f','version':1,'schema_version':2,'contract_sha256':'0'*64,'requirements':[{'id':'REQ-1','description':'x','assurance':[{'kind':'scenario','reference':'case;one'}]}], 'coverage':[{'requirement_id':'REQ-1','case_ids':['case;one'],'layer':'unit'},{'requirement_id':'REQ-1','case_ids':['case;one'],'layer':'integration'}], 'milestones':[{'id':'M1','depends_on':[],'requirements':['REQ-1'],'case_ids':['case;one'],'failure_case_ids':['case;one'],'surfaces':['controller'],'risk':'low','architecture':'controller-sqlite','visible_behavior':False}]}
s = c.approve_contract('held', contract=contract, approver='planner', expected_revision=s['revision'], idempotency_key='approve')
c.record_spec_verification('held', verifier='spec-verifier', planner='fixture-planner', contract_hash=contract_hash(contract), verdict='ACCEPTED', findings=[])
l = c.acquire_lease('held','M1',worker_id='worker',run_id='run',expected_revision=s['revision'],idempotency_key='lease')
c.record_checkpoint('held','M1',lease_id=l['lease']['lease_id'],head_sha='a'*40,changed_paths=[],tests_run=[],open_criteria=[],owned_resources=[],next_command=[],expected_revision=l['state']['revision'],idempotency_key='checkpoint')
`;
    execFileSync(python, ['-c', fixture, db, scratch], { cwd: repo, env });
    browser = await chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH } : {}) });
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await page.goto(url);
    await page.getByRole('button', { name: /held/ }).click();
    await page.getByText('A previous worker may still write here; trusted worker supervision is not yet supported.', { exact: true }).waitFor();
    await page.getByText('Independent verification requires trusted worktree supervision, which is not yet supported.', { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  } finally {
    if (browser) await browser.close();
    if (server.exitCode === null) { server.kill(); await once(server, 'exit').catch(() => {}); }
    if (dirname(resolve(scratch)) !== scratchRoot || !basename(scratch).startsWith('apipe-board-hold-')) throw new Error('unsafe scratch path');
    await rm(scratch, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});
