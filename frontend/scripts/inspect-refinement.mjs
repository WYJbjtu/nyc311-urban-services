// Real API + DB + Chromium. Only screenshots and counts enter the private output directory.
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';
const dir = fileURLToPath(new URL('../../.local/m4/refinement/screens/', import.meta.url));
await mkdir(dir, { recursive: true });
const browser = await chromium.launch({
  executablePath: process.env.CITYQUERY_BROWSER_PATH || undefined,
});
const results = [];
try {
  for (const [name, width, height] of [
    ['desktop', 1440, 980],
    ['laptop', 1280, 800],
    ['tablet', 820, 1180],
    ['mobile', 390, 844],
  ]) {
    const context = await browser.newContext({
        viewport: { width, height },
        reducedMotion: name === 'mobile' ? 'reduce' : 'no-preference',
      }),
      p = await context.newPage();
    p.setDefaultTimeout(18000);
    const errors = [],
      req = [];
    p.on('pageerror', (e) => errors.push(e.message));
    p.on('request', (r) => req.push(r.url()));
    async function shot(key, el) {
      await p.evaluate(() => document.fonts.ready);
      assert.ok(
        await p.evaluate(() => document.body.scrollWidth <= innerWidth),
        `${name} ${key} overflow`,
      );
      await (el ?? p).screenshot({ path: `${dir}${name}-${key}.png` });
    }
    async function clickRegion(label) {
      const region = p.getByRole('button', { name: `Explore ${label}`, exact: true });
      await region.scrollIntoViewIfNeeded();
      const coord = await region.evaluate((el) => {
        const r = el.getBoundingClientRect();
        for (let y = r.y + 2; y < r.bottom; y += 4)
          for (let x = r.x + 2; x < r.right; x += 4)
            if (document.elementFromPoint(x, y) === el) return { x, y };
      });
      assert.ok(coord);
      await p.mouse.move(coord.x, coord.y);
      await p.waitForTimeout(160);
      const transform = await region.evaluate((el) => getComputedStyle(el).transform);
      assert.ok(name === 'mobile' ? transform === 'none' : transform !== 'none');
      await p.mouse.click(coord.x, coord.y);
    }
    await p.goto('http://127.0.0.1:5173');
    await p.getByRole('slider', { name: 'Recent trend: inspect period' }).waitFor();
    await p.locator('.plate-region').first().waitFor();
    assert.equal(await p.locator('.plate-region').count(), 5);
    assert.equal(await p.locator('.landmark').count(), 7);
    await shot('city', p.locator('.map-layout'));
    await clickRegion('Bronx');
    await p.getByRole('heading', { name: 'Bronx', exact: true }).waitFor();
    await p.getByRole('button', { name: 'Explore District 1', exact: true }).waitFor();
    assert.equal(await p.locator('.plate-region').count(), 12);
    await p.locator('.regional .metric').waitFor();
    await shot('borough', p.locator('.atlas-plate'));
    assert.equal(req.filter((s) => s.includes('tile.openstreetmap.org')).length, 0);
    await clickRegion('District 1');
    const mark = p.getByRole('button', {
      name: /^District 1: [\d,]+ requests\. Open district summary$/,
    });
    await mark.waitFor();
    await p.waitForFunction(() => document.querySelectorAll('.leaflet-tile-loaded').length >= 2);
    const before = p.url();
    assert.equal(await p.getByRole('dialog', { name: 'District summary' }).count(), 0);
    await mark.click();
    const card = p.getByRole('dialog', { name: 'District summary' });
    await card.getByText(/Top problem/).waitFor();
    assert.equal(p.url(), before);
    assert.match(await card.innerText(), /3,889/);
    const search = await card.getByRole('link', { name: 'View requests' }).getAttribute('href');
    assert.match(search, /district=201/);
    await shot('local-card', p.locator('.local-sheet'));
    await p.keyboard.press('Escape');
    await card.waitFor({ state: 'hidden' });
    await mark.click();
    await card.getByRole('link', { name: 'Open in Quick Analysis' }).click();
    assert.match(p.url(), /district=201/);
    const snap = p.getByRole('region', { name: 'Trend snapshot' });
    await snap.getByRole('slider').waitFor();
    await snap.getByRole('button', { name: 'Weekly' }).click();
    await snap.getByText('Weekly · Monday start requests').waitFor();
    const slider = snap.getByRole('slider');
    await slider.focus();
    await p.keyboard.press('Home');
    assert.equal(await slider.getAttribute('aria-valuenow'), '1');
    await p.keyboard.press('ArrowRight');
    assert.equal(await slider.getAttribute('aria-valuenow'), '2');
    await shot('snapshot', snap);
    await p.evaluate(() => scrollTo(0, 0));
    await shot('analysis-page');
    await p.getByRole('button', { name: 'Reset', exact: true }).click();
    await p.waitForFunction(() => !location.hash.includes('district=201'));
    await p.getByText(/^Applied · All NYC/).waitFor();
    await p.getByLabel('Date range', { exact: true }).selectOption('all');
    await p.getByRole('button', { name: 'Apply filters' }).click();
    await p.waitForFunction(() => location.hash.includes('from=2025-01-01'));
    await p.getByRole('button', { name: 'Trends', exact: true }).click();
    await p.getByRole('button', { name: 'Chart', exact: true }).click();
    const report = p.locator('.report-sheet');
    await report.getByRole('slider').waitFor();
    assert.equal(await report.getByRole('slider').getAttribute('aria-valuemax'), '10');
    await shot('monthly', report);
    await p.getByRole('button', { name: 'Cross-tabulation', exact: true }).click();
    await p.getByLabel('Heatmap rows').getByRole('button', { name: 'Borough' }).click();
    await report.getByRole('table', { name: /Borough by problem/ }).waitFor();
    await shot('heatmap', report);
    assert.ok((await report.locator('.heat-4').count()) > 0);
    assert.equal(errors.length, 0);
    results.push({
      viewport: name,
      width,
      height,
      schematicTileRequests: 0,
      interactiveDistricts: 12,
      verifiedDistrictCount: 3889,
      monthlyBuckets: 10,
      uncaughtErrors: errors.length,
    });
    await context.close();
  }
  console.log(results);
} finally {
  await writeFile(dir + 'checks.json', JSON.stringify(results, null, 2) + '\n');
  await browser.close();
}
