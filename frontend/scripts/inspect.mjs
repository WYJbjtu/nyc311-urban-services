// Local real-browser checks. Private screenshots can contain approved record identifiers.
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
const production = process.argv.includes('--production');
const origin = production ? 'http://127.0.0.1:18731' : 'http://127.0.0.1:5173';
const dir = fileURLToPath(
  new URL(
    production ? '../../.local/deployment/screens/' : '../../.local/m4/refinement/regression/',
    import.meta.url,
  ),
);
await mkdir(dir, { recursive: true });
const b = await chromium.launch({
  headless: true,
  executablePath: process.env.CITYQUERY_BROWSER_PATH || undefined,
});
const ctx = await b.newContext({ viewport: { width: 1440, height: 980 }, reducedMotion: 'reduce' });
const p = await ctx.newPage();
p.setDefaultTimeout(18000);
const errors = [];
p.on('pageerror', (e) => errors.push(e.name));
const checks = { screens: [], geometry: 0, tiles: 0, overflow: {}, fonts: [], errors };
const nav = (name) =>
  p.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name, exact: true });
async function shot(name) {
  await p.waitForFunction(
    () =>
      !document.body.innerText.includes('Loading snapshot…') &&
      !document.body.innerText.includes('Filter values loading…'),
  );
  await p.evaluate(() => document.fonts.ready);
  await p.screenshot({ path: `${dir}${name}.png` });
  checks.screens.push(name);
  checks.overflow[name] = await p.evaluate(() => document.body.scrollWidth > innerWidth);
}
async function press(name) {
  await p.getByRole('button', { name, exact: true }).click();
}
try {
  await p.goto(origin);
  await p.getByRole('link', { name: 'View requests' }).waitFor();
  await p.locator('.regional .bar-row').first().waitFor();
  checks.geometry = await p.locator('.plate-region').count();
  assert.equal(checks.geometry, 5);
  await p.waitForTimeout(650);
  checks.tiles = await p.locator('.leaflet-tile-loaded').count();
  assert.equal(checks.tiles, 0);
  checks.fonts = await p.evaluate(() =>
    ['Source Sans 3', 'Source Serif 4'].map((f) => document.fonts.check(`16px "${f}"`)),
  );
  await shot('desktop-explore');
  const bronx = p.getByRole('button', { name: 'Explore Bronx', exact: true });
  await bronx.focus();
  await p.keyboard.press('Enter');
  await p.getByRole('heading', { name: 'Bronx', exact: true }).waitFor();
  await p.getByLabel('Go to district').selectOption('201');
  await p.getByRole('heading', { name: 'Matching requests' }).waitFor();
  await p.getByLabel('Map layer').selectOption('Median closure');
  await p.locator('.leaflet-control-zoom-in').click();
  await p.waitForFunction(() =>
    Array.from(document.querySelectorAll('.leaflet-tile')).some(
      (t) => t.classList.contains('leaflet-tile-loaded') && /\/(15|16|17|18)\//.test(t.src),
    ),
  );
  await shot('district');
  await press('Regional statistics panel');
  assert.equal(await p.getByRole('heading', { name: 'Matching requests' }).count(), 0);
  await press('Regional statistics panel');
  await p.getByRole('link', { name: 'View requests' }).click();
  await p.getByRole('table', { name: 'Select an identifier for details' }).waitFor();
  assert.match(p.url(), /district=201/);
  await shot('desktop-search');
  const first = await p.locator('tbody .link-btn').first().innerText();
  await press('Next');
  await p.getByText(/Page 2 ·/).waitFor();
  assert.notEqual(await p.locator('tbody .link-btn').first().innerText(), first);
  await p.locator('tbody .link-btn').first().click();
  await p.getByRole('dialog').getByText('Request identifier').waitFor();
  await shot('detail');
  await p.keyboard.press('Escape');
  assert.equal(await p.getByRole('dialog').count(), 0);
  await p.goBack();
  await p.getByRole('heading', { name: 'Matching requests' }).waitFor();
  await nav('Quick Analysis').click();
  await p.getByRole('table', { name: 'Problems', exact: true }).waitFor();
  await p.getByLabel('Borough', { exact: true }).selectOption('BROOKLYN');
  await p.getByLabel('Problem category: All problems').click();
  await p.getByLabel('Find category').fill('Noise - Residential');
  await p.getByRole('button', { name: /Noise - Residential/ }).click();
  assert.doesNotMatch(p.url(), /BROOKLYN/);
  await press('Apply filters');
  await p.getByRole('table', { name: 'Problems', exact: true }).waitFor();
  for (const view of ['Agencies', 'Areas', 'Closure time', 'Trends', 'Cross-tabulation']) {
    await press(view);
    await p.locator('.report-sheet table').waitFor();
  }
  await shot('cross-tab');
  await press('Reset');
  await press('Problems');
  await press('Chart');
  await p.locator('.report-sheet figure').waitFor();
  await shot('desktop-analysis');
  await press('Table');
  await p.getByRole('button', { name: 'Requests', exact: true }).click();
  assert.equal(await p.locator('th[aria-sort]').getAttribute('aria-sort'), 'descending');
  await p.getByRole('button', { name: 'Requests', exact: true }).click();
  assert.equal(await p.locator('th[aria-sort]').getAttribute('aria-sort'), 'ascending');
  const dl = p.waitForEvent('download');
  await press('Export CSV');
  assert.match((await dl).suggestedFilename(), /problems\.csv$/);
  await nav('Database Lab').click();
  await p.getByLabel('Experiment cohort').waitFor();
  await p.getByLabel('Index configuration').selectOption('candidate');
  await p.getByLabel('Read case').selectOption('q1_broad_agency');
  await p.getByText('Representative plan and buffers').click();
  await p.getByRole('table', { name: 'Median server run, redacted plan tree order' }).waitFor();
  await p.evaluate(() => scrollTo(0, 0));
  await shot('desktop-lab');
  for (const [name, w, h] of [
    ['laptop', 1280, 800],
    ['tablet', 820, 1180],
    ['mobile', 390, 844],
  ]) {
    await p.setViewportSize({ width: w, height: h });
    await nav('Explore').click();
    await p.getByRole('link', { name: 'View requests' }).waitFor();
    await shot(`${name}-explore`);
    if (name === 'mobile') {
      for (const [tab, target] of [
        ['Quick Analysis', '.report-sheet table'],
        ['Detailed Search', 'tbody .link-btn'],
        ['Database Lab', '.pipeline'],
      ]) {
        await nav(tab).click();
        await p.locator(target).first().waitFor();
        await shot('mobile-' + tab.replaceAll(' ', '-').toLowerCase());
      }
    }
  }
  await p.route('**/geography/nyc-districts.geojson', (r) => r.abort());
  await nav('Explore').click();
  await p.getByRole('button', { name: 'Retry boundaries' }).waitFor();
  await p.unroute('**/geography/nyc-districts.geojson');
  await press('Retry boundaries');
  await p.getByRole('button', { name: 'Explore Queens' }).waitFor();
  await p.route('**/api/v1/atlas/summary?**', (r) =>
    r.fulfill({ status: 503, json: { detail: 'query_timeout' } }),
  );
  await nav('Quick Analysis').click();
  await p.getByText(/five-second limit/).waitFor();
  assert.equal(errors.length, 0);
  assert.ok(Object.values(checks.overflow).every((x) => !x));
  console.log(JSON.stringify(checks));
} finally {
  await writeFile(dir + 'checks.json', JSON.stringify(checks, null, 2));
  await b.close();
}
