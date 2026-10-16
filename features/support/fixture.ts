// Disposable synthetic-auth reference application, never a production transport claim.
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { createServer } from 'node:http';

export const image = 'postgres@sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685';
export function safeDatabase(name: string) {
  if (!/^[a-z][a-z0-9_]*_(test|ci)$/.test(name)) throw new Error('UNSAFE_DATABASE');
}
const quote = (value: string) => "'" + value.replaceAll("'", "''") + "'";
const docker = (...args: string[]) => execFileSync('docker', args, { encoding: 'utf8', timeout: 30000, stdio: ['pipe', 'pipe', 'pipe'] }).trim();

export async function startFixture(mutation = '') {
  const name = `pipeline_p1_${randomUUID().replaceAll('-', '')}_test`;
  safeDatabase(name);
  let container = '';
  let server;
  const sql = (query: string, role = 'postgres') => docker('exec', container, 'psql', '-XAt', '-v', 'ON_ERROR_STOP=1', '-U', role, '-d', name, '-c', query);
  const app = (tenant: string, query: string) => sql(`BEGIN; SET LOCAL app.tenant = ${quote(tenant)}; ${query}; COMMIT;`, 'fixture_app').split('\n').filter(x => !['BEGIN', 'SET', 'COMMIT', ''].includes(x)).join('\n');
  const close = async () => {
    if (server) await new Promise<void>(resolve => server.close(() => resolve()));
    if (container) {
      const label = docker('inspect', '--format', '{{index .Config.Labels "pipeline.p1.owner"}}', container);
      if (label !== name) throw new Error('FIXTURE_OWNERSHIP_MISMATCH'); // g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum, not a credential
      docker('rm', '-f', '-v', container);
      container = '';
    }
  };
  try {
    container = docker('run', '-d', '--network', 'none', '--label', `pipeline.p1.owner=${name}`, '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', '-e', `POSTGRES_DB=${name}`, image); // g0:allow:secrets docs/pipeline-v2/p1-testing.md network-none disposable fixture setting, no password
    let ready = false;
    for (let i = 0; i < 100; i++) {
      try { docker('exec', container, 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres', '-d', name); ready = true; break; }
      catch { await new Promise(resolve => setTimeout(resolve, 100)); }
    }
    if (!ready) throw new Error('POSTGRES_NOT_READY');
    sql(`CREATE ROLE fixture_app LOGIN NOSUPERUSER NOBYPASSRLS;
      CREATE TABLE private_values (tenant text PRIMARY KEY, value text NOT NULL);
      ALTER TABLE private_values ENABLE ROW LEVEL SECURITY;
      ALTER TABLE private_values FORCE ROW LEVEL SECURITY;
      CREATE POLICY tenant_boundary ON private_values USING (tenant = current_setting('app.tenant')) WITH CHECK (tenant = current_setting('app.tenant'));
      GRANT SELECT, INSERT, UPDATE ON private_values TO fixture_app;
      INSERT INTO private_values VALUES ('B', 'sentinel');`);
    if (mutation === 'broken-authorization') sql('ALTER TABLE private_values DISABLE ROW LEVEL SECURITY');
    server = createServer(async (request, response) => {
      try {
        response.setHeader('x-pipeline-fixture', name);
        if (request.url === '/public' && request.method === 'GET') {
          response.setHeader('content-type', 'text/html; charset=utf-8');
          response.end(mutation === 'preview' ? '<h1>Frontend preview</h1>' : `<!doctype html><html lang="en"><meta name="viewport" content="width=device-width"><title>Owned fixture</title><main data-route="canonical-backend"><h1>Private value</h1><form><label for="value">Value</label><input id="value" required maxlength="80"><button>Save</button></form><p role="status"></p></main><script>document.querySelector('form').onsubmit=async e=>{e.preventDefault(); const r=await fetch('/api/value',{method:'POST',headers:{'content-type':'application/json','x-synthetic-tenant':'A'},body:JSON.stringify({value:document.querySelector('input').value})}); document.querySelector('[role=status]').textContent=r.ok?'Saved':'Save failed'}</script></html>`);
          return;
        }
        const tenant = request.headers['x-synthetic-tenant'];
        if (request.url !== '/api/value' || !['A', 'B'].includes(String(tenant))) { response.writeHead(403); response.end('Denied'); return; }
        response.setHeader('content-type', 'application/json');
        if (request.method === 'POST') {
          let body = '';
          for await (const chunk of request) { body += chunk; if (body.length > 512) { response.writeHead(413); response.end('{}'); return; } }
          const value = JSON.parse(body).value;
          if (typeof value !== 'string' || !value.length || value.length > 80) { response.writeHead(400); response.end('{}'); return; }
          if (mutation !== 'missing-persistence') app(String(tenant), `INSERT INTO private_values VALUES (${quote(String(tenant))}, ${quote(value)}) ON CONFLICT (tenant) DO UPDATE SET value=excluded.value`);
          response.end('{}');
        } else if (request.method === 'GET') {
          response.end(JSON.stringify({ rows: app(String(tenant), 'SELECT tenant FROM private_values ORDER BY tenant') }));
        } else { response.writeHead(405); response.end('{}'); }
      } catch { response.writeHead(400); response.end('{}'); }
    });
    await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
    const address = server.address();
    return { name, container, url: `http://127.0.0.1:${address.port}`, sql, app, close,
      receipt: { database: name, container, image, network: 'none', auth: 'synthetic-session', tenants: ['A', 'B'], role: 'fixture_app', environment: 'real-served-browser-postgresql-rls' } };
  } catch (error) { await close(); throw error; }
}
