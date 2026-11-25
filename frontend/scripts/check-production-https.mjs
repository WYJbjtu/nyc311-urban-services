// TLS-terminating loopback smoke test. No ngrok, public listener, system CA, or database writes.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash, X509Certificate } from 'node:crypto';
import { mkdir, mkdtemp, readFile, rm } from 'node:fs/promises';
import { request } from 'node:http';
import { createServer } from 'node:https';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

const dir = fileURLToPath(new URL('../../.local/deployment/', import.meta.url));
await mkdir(dir, { recursive: true, mode: 0o700 });
const tmp = await mkdtemp(join(dir, 'tls-test-'));
let proxy, browser;
try {
  const key = join(tmp, 'local.key'),
    cert = join(tmp, 'local.crt');
  execFileSync(
    'openssl',
    [
      'req',
      '-x509',
      '-newkey',
      'rsa:2048',
      '-nodes',
      '-days',
      '1',
      '-subj',
      '/CN=127.0.0.1',
      '-addext',
      'subjectAltName=IP:127.0.0.1',
      '-keyout',
      key,
      '-out',
      cert,
    ],
    { stdio: 'ignore' },
  );
  const pem = await readFile(cert);
  const pin = createHash('sha256')
    .update(new X509Certificate(pem).publicKey.export({ type: 'spki', format: 'der' }))
    .digest('base64');
  proxy = createServer({ key: await readFile(key), cert: pem }, (req, res) => {
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      res.writeHead(405).end();
      return;
    }
    const upstream = request(
      {
        host: '127.0.0.1',
        port: 18731,
        method: req.method,
        path: req.url,
        headers: { host: '127.0.0.1:18731' },
      },
      (r) => {
        res.writeHead(r.statusCode, r.headers);
        r.pipe(res);
      },
    );
    upstream.on('error', () => res.writeHead(502).end());
    upstream.end();
  });
  await new Promise((resolve, reject) => proxy.once('error', reject).listen(0, '127.0.0.1', resolve));
  const origin = `https://127.0.0.1:${proxy.address().port}`;
  browser = await chromium.launch({
    executablePath: process.env.CITYQUERY_BROWSER_PATH || undefined,
    args: [`--ignore-certificate-errors-spki-list=${pin}`],
  });
  const page = await browser.newPage();
  page.setDefaultTimeout(15000);
  const network = [],
    errors = [];
  page.on('response', (r) => network.push({ url: r.url(), status: r.status() }));
  page.on('pageerror', () => errors.push('pageerror'));
  await page.addInitScript(() => {
    window.blockedPolicies = [];
    document.addEventListener('securitypolicyviolation', (e) =>
      window.blockedPolicies.push(e.violatedDirective),
    );
  });
  await page.goto(origin + '/#/explore');
  await page.locator('.plate-region').first().waitFor();
  await page.getByLabel('Go to borough').selectOption('BRONX');
  await page.getByLabel('Go to district').selectOption('201');
  await page.locator('.district-count.current').waitFor();
  await page.waitForFunction(() => document.querySelectorAll('.leaflet-tile-loaded').length >= 2);
  const security = await page.evaluate(async () => {
    await document.fonts.ready;
    const info = await (await fetch('/api/v1/dataset')).json();
    return {
      secure: isSecureContext,
      accepted: info.accepted_count,
      coverage: info.coverage.status,
      violations: window.blockedPolicies,
    };
  });
  assert.deepEqual(security, { secure: true, accepted: 3022059, coverage: 'verified', violations: [] });
  assert.deepEqual(errors, []);
  assert.ok(
    network.every(
      (r) =>
        new URL(r.url).protocol === 'https:' &&
        (new URL(r.url).origin === origin || new URL(r.url).hostname === 'tile.openstreetmap.org'),
    ),
  );
  for (const ext of ['.js', '.css', '.woff2', '.geojson'])
    assert.ok(
      network.some((r) => r.url.startsWith(origin + '/') && r.url.endsWith(ext) && r.status === 200),
      ext,
    );
  const tiles = network.filter(
    (r) => r.url.startsWith('https://tile.openstreetmap.org/') && r.status === 200,
  ).length;
  assert.ok(tiles > 0);
  // External-facing paths through the TLS proxy. Never print the body of an unexpected response.
  const paths = [
    '/.env',
    '/.git/config',
    '/backend/app/main.py',
    '/src/main.tsx',
    '/frontend/src/App.tsx',
    '/data/',
    '/.local/scale-2025/acquisition.sqlite3',
    '/docs/evidence/scale-ingestion-v1.json',
    '/etl/',
    '/.vite/manifest.json',
    '/docs',
    '/redoc',
    '/openapi.json',
    '/assets/',
    '/api/v1/unknown',
  ];
  for (const path of paths) {
    const status = await page.evaluate(async (path) => (await fetch(path)).status, path);
    assert.equal(status, 404, path);
  }
  console.log(
    JSON.stringify({ ...security, httpsTileResponses: tiles, unpublishedPaths404: paths.length }),
  );
} finally {
  await browser?.close();
  if (proxy?.listening) {
    proxy.closeAllConnections();
    await new Promise((resolve) => proxy.close(resolve));
  }
  await rm(tmp, { recursive: true, force: true });
}
