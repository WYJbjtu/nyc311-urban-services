// Built local review origin only. Private screenshots, never request-level payloads.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
const origin = 'http://127.0.0.1:18732';
const dir = fileURLToPath(new URL('../../.local/neighborhood/screens/', import.meta.url));
await mkdir(dir, { recursive: true });
const browser = await chromium.launch({
  executablePath: process.env.CITYQUERY_BROWSER_PATH || undefined,
});
try {
  for (const [name, width, height] of [
    ['desktop', 1440, 980],
    ['laptop', 1280, 800],
    ['tablet', 820, 1180],
    ['mobile', 390, 844],
  ]) {
    const page = await browser.newPage({ viewport: { width, height } });
    const errors = [],
      requests = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('request', (r) => requests.push(r.url()));
    page.setDefaultTimeout(20000);
    const shot = async (key, el) => {
      await page.evaluate(() => document.fonts.ready);
      if (await page.locator('.leaflet-container').count()) {
        await page.waitForFunction(() =>
          [...document.querySelectorAll('.leaflet-tile')].every((img) => img.complete),
        );
        await page.waitForTimeout(300);
      }
      assert.ok(await page.evaluate(() => document.body.scrollWidth <= innerWidth));
      await el.screenshot({ path: `${dir}${name}-${key}.png` });
    };
    await page.goto(origin);
    await page.getByRole('slider', { name: 'Recent trend: inspect period' }).waitFor();
    assert.equal(await page.locator('.plate-region').count(), 5);
    await shot('city', page.locator('.atlas-plate'));
    await page.getByLabel('Go to borough').selectOption('BROOKLYN');
    await page.getByRole('button', { name: 'Explore District 2', exact: true }).waitFor();
    assert.equal(await page.locator('.plate-region').count(), 18);
    await shot('borough', page.locator('.atlas-plate'));
    assert.equal(requests.filter((r) => r.includes('tile.openstreetmap.org')).length, 0);
    await page.getByLabel('Go to district').selectOption('302');
    const index = page.getByLabel('Neighborhood index');
    await index.waitFor();
    assert.equal(await index.locator('option').count(), 7);
    const marks = page.locator('.nta-count');
    assert.ok((await marks.count()) > 1);
    const boxes = await marks.evaluateAll((ms) =>
      ms.map((m) => {
        const r = m.getBoundingClientRect();
        return [r.x, r.y, r.width, r.height];
      }),
    );
    boxes.forEach(([x, y, w, h], i) =>
      boxes
        .slice(i + 1)
        .forEach(([a, b, c, d]) => assert.ok(x + w <= a || a + c <= x || y + h <= b || b + d <= y)),
    );
    const mark = page.locator('[data-area="BK0202"]');
    const title = await mark.getAttribute('title');
    let label = await mark.innerText();
    assert.match(label, /^[\d,]+$/);
    assert.ok(title.endsWith(`${label} requests`));
    await page.waitForFunction(() => document.querySelectorAll('.leaflet-tile-loaded').length >= 2);
    await shot('neighborhoods', page.locator('.local-sheet'));
    const route = page.url();
    const transform = await page.locator('.leaflet-map-pane').getAttribute('style');
    await mark.click();
    const card = page.getByRole('dialog', { name: 'Neighborhood summary' });
    await card.getByText(label, { exact: false }).waitFor();
    assert.equal(page.url(), route);
    assert.equal(await page.locator('.leaflet-map-pane').getAttribute('style'), transform);
    assert.ok(await page.locator('path[stroke="#285e55"]').count());
    let search = await card.getByText('View district requests').getAttribute('href');
    assert.match(search, /district=302/);
    assert.doesNotMatch(search, /area=/);
    await shot('card', page.locator('.local-sheet'));
    await card.getByLabel('Close neighborhood summary').click();
    await index.selectOption('BK0202');
    // Exercise a user zoom, then retain the exact Leaflet instance, projected outline,
    // zoom level and pan transform through applied dates and hash history changes.
    await page.getByRole('button', { name: 'Zoom in' }).click();
    await page.waitForTimeout(450);
    await page.locator('.leaflet-container').press('ArrowRight');
    await page.waitForTimeout(400);
    const outline = page.locator('path[stroke="#285e55"]');
    const pane = await page.locator('.leaflet-map-pane').elementHandle();
    const outlinePath = await outline.getAttribute('d');
    const pan = await pane.getAttribute('style');
    const dates = async (from, through) => {
      await page.getByLabel('Date range').selectOption('custom');
      await page.getByLabel('From', { exact: true }).fill(from);
      await page.getByLabel('Through (inclusive)').fill(through);
      await page.getByText('Apply filters').click();
    };
    // Keep reviewed values in the local run, not as small-area fixtures in Git.
    const released = async (from, through) => {
      const end = new Date(Date.parse(through + 'T00:00:00Z') + 86400000).toISOString().slice(0, 10);
      const params = { start: from, end, borough: 'BROOKLYN', district: '302' };
      const res = await page.request.get(origin + '/api/v1/neighborhood/areas', { params });
      assert.ok(res.ok());
      const { items, coverage } = await res.json();
      return { total: items.find(m => m.code === 'BK0202').count.toLocaleString('en-US'), coverage };
    };
    const week = await released('2025-10-10', '2025-10-16');
    if (name === 'desktop') {
      let total;
      for (const [from, through] of [
        ['2025-10-10', '2025-10-20'],
        ['2025-09-20', '2025-10-10'],
        ['2025-03-12', '2025-06-18'],
        ['2025-01-01', '2025-10-31'],
      ]) {
        ({ total } = await released(from, through));
        await dates(from, through);
        await card.getByText(`${total} requests`).waitFor();
        await index.waitFor();
        assert.equal(await mark.innerText(), total);
      }
      await page.getByLabel('Date range').selectOption('custom');
      await page.getByLabel('From', { exact: true }).fill('2025-11-01');
      assert.ok(await page.getByText('Apply filters').isDisabled());
      assert.ok(await card.getByText(`${total} requests`).isVisible());
      // Simulate transport errors only here; retries read real records.
      for (const path of ['areas', 'areas/BK0202']) {
        await page.route(
          `**/neighborhood/${path}?start=2025-10-11&**`,
          (r) => r.fulfill({ status: 500, body: '{}' }),
          { times: 1 },
        );
      }
      await dates('2025-10-11', '2025-10-20');
      await card.getByText('Could not read the snapshot.').waitFor();
      const mapError = page.locator('.neighborhood-sheet > .message');
      await mapError.getByText('Could not read the snapshot.').waitFor();
      assert.equal(await marks.count(), 0);
      assert.equal(await card.locator('.card-total').count(), 0);
      assert.equal(await outline.getAttribute('d'), outlinePath);
      await mapError.getByRole('button', { name: 'Retry' }).click();
      await card.getByRole('button', { name: 'Retry' }).click();
      await card.locator('.card-total').waitFor();
      await index.waitFor();
    }
    // Hold an obsolete real map response while another window is applied.
    let held, resume;
    const waiting = new Promise((r) => {
      held = r;
    });
    const gate = new Promise((r) => {
      resume = r;
    });
    await page.route(
      '**/neighborhood/areas?start=2025-10-09&**',
      async (route) => {
        const response = await route.fetch();
        held();
        await gate;
        await route.fulfill({ response }).catch(() => {});
      },
      { times: 1 },
    );
    await dates('2025-10-09', '2025-10-16');
    await waiting;
    assert.equal(await marks.count(), 0);
    assert.equal(await outline.getAttribute('d'), outlinePath);
    await dates('2025-10-10', '2025-10-16');
    await card.getByText(`${week.total} requests`).waitFor();
    resume();
    await index.waitFor();
    label = await mark.innerText();
    assert.equal(label, week.total);
    const districtTotal = week.coverage.district_total.toLocaleString('en-US');
    await page.locator('.area-index').getByText(`${week.coverage.published.toLocaleString('en-US')} of ${districtTotal}`, { exact: false }).waitFor();
    await page.locator('.regional .metric').getByText(districtTotal).waitFor();
    const slider = page.getByRole('slider', { name: 'Recent trend: inspect period' });
    await slider.waitFor();
    assert.equal(await slider.getAttribute('aria-valuemax'), '7');
    // A valid single day may have no disclosable cells; it is not a zero neighborhood.
    await dates('2025-10-15', '2025-10-15');
    await card.getByText(/Absent and withheld/).waitFor();
    await page
      .locator('.area-index')
      .getByText(/No publishable neighborhood counts/)
      .waitFor();
    assert.equal(await card.locator('.card-total').count(), 0);
    await dates('2025-11-01', '2025-11-07');
    await card.getByText(/No verified coverage/).waitFor();
    await page
      .locator('.area-index')
      .getByText(/No verified coverage/)
      .waitFor();
    await dates('2024-12-31', '2025-01-10');
    await card.getByText(/Partial coverage/).waitFor();
    await page
      .locator('.area-index')
      .getByText(/Partial coverage/)
      .waitFor();
    await page.goBack();
    await card.getByText(/No verified coverage/).waitFor();
    await page.goBack();
    await card.getByText(/Absent and withheld/).waitFor();
    await page.goForward();
    await card.getByText(/No verified coverage/).waitFor();
    await dates('2025-10-10', '2025-10-16');
    await card.getByText(`${week.total} requests`).waitFor();
    assert.equal(await pane.evaluate((p) => p === document.querySelector('.leaflet-map-pane')), true);
    assert.equal(await pane.getAttribute('style'), pan);
    assert.equal(await outline.getAttribute('d'), outlinePath);
    search = await card.getByText('View district requests').getAttribute('href');
    assert.match(search, /from=2025-10-10&through=2025-10-16&borough=BROOKLYN&district=302$/);
    await shot('custom-card', page.locator('.local-sheet'));
    await card.getByText('Open in Quick Analysis').click();
    await page.getByRole('heading', { name: 'Quick Analysis', exact: true }).waitFor();
    await page.locator('.area-analysis .card-total').waitFor();
    assert.ok((await page.locator('.area-analysis .card-total').innerText()).includes(label));
    assert.match(
      page.url(),
      /from=2025-10-10&through=2025-10-16&borough=BROOKLYN&district=302&area=BK0202/,
    );
    assert.equal(await page.getByText('Export CSV', { exact: true }).count(), 0);
    await shot('analysis', page.locator('.area-analysis'));
    await page.getByText('Analyze the whole reported district instead').click();
    const snapshot = page.getByRole('region', { name: 'Trend snapshot' });
    await snapshot.getByRole('slider').waitFor();
    await snapshot.getByRole('button', { name: 'Weekly' }).click();
    await snapshot.getByText('Weekly · Monday start requests').waitFor();
    await page.getByRole('button', { name: 'Trends', exact: true }).click();
    await page.getByRole('button', { name: 'Chart', exact: true }).click();
    await page.locator('.report-sheet').getByRole('slider').waitFor();
    await page.getByRole('button', { name: 'Cross-tabulation', exact: true }).click();
    await page.locator('.report-sheet .heat-4').first().waitFor();
    await page.goto(route);
    await index.waitFor();
    for (let i = 0; i < 4 && !(await page.getByText(/Dashed lines: census tracts/).count()); i++) {
      await page.getByRole('button', { name: 'Zoom in' }).click();
      await page.waitForTimeout(500);
    }
    await page.getByText(/Dashed lines: census tracts/).waitFor();
    await shot('tract-context', page.locator('.local-sheet'));
    await page.goto(origin + '/' + search);
    await page.getByRole('heading', { name: 'Detailed Search', exact: true }).waitFor();
    assert.match(page.url(), /district=302/);
    await page.getByRole('table', { name: 'Select an identifier for details' }).waitFor();
    await page.goto(route + '&status=Closed');
    await page.getByText(/Unsupported district map filters/).waitFor();
    assert.equal(await page.locator('.nta-count').count(), 0);
    assert.deepEqual(errors, []);
    await page.close();
    console.log(name, 'passed');
  }
} finally {
  await browser.close();
}
