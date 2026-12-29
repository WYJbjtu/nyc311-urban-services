// Read-only browser acceptance for the research atlas. No chat, live feeds or remote tiles.
// Run with CITYQUERY_BROWSER_PATH set to the local Chromium executable.
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright-core';

process.umask(0o077);
const origin = 'http://127.0.0.1:18733';
const dir = fileURLToPath(new URL(`../../.local/ai/explore-recovery/browser-${Date.now()}`, import.meta.url));
await mkdir(dir, { recursive: true });
console.log(dir);
const browser = await chromium.launch({ executablePath: process.env.CITYQUERY_BROWSER_PATH });
const report = { browser: browser.version(), screens: [], checks: [], errors: [], requests: {}, vectors: [] };
const save = () => writeFile(`${dir}/report.json`, JSON.stringify(report, null, 2));
const names = ['NYC 311', 'HPD housing', 'ACS census', 'Rental market', 'Weather'];
const families = ['311', 'hpd', 'acs', 'rental', 'weather'];
const retired = ['.transit-toggle', '.transit-views', '.transit-plate', '.transit-filters', '.transit-browser',
  '.transit-key', '.transit-point', '[data-stop]', '.journey-form', '.journey-jump', '.transit-itinerary',
  '.pin-station', '.pin-interchange', '.pin-bus', '.pin-entrance', '.pin-endpoint', '.ai-route-map',
  '.leaflet-connections-pane', '.leaflet-itinerary-pane', '.ai-demand-map', '.station-demand'].join(',');
const dates = 'from=2026-11-01&through=2026-11-30';
const bookmarks = [
  [`borough=BROOKLYN&district=302&${dates}`, 'requests'],
  [`metric=per_100_buildings&severity=C&category=HEAT+AND+HOT+WATER&borough=BROOKLYN&district=302&${dates}`, 'per_100_buildings'],
  ['metric=population&vintage=acs5_2024&unit=cdta&borough=BROOKLYN&district=302', 'population'],
  [`metric=asking&borough=MANHATTAN&${dates}`, 'asking'],
  ['metric=temperature&weather=station&borough=BROOKLYN&district=302', 'temperature'],
];

async function run(width) {
  const page = await browser.newPage({ viewport: { width, height: width > 768 ? 900 : 844 },
    locale: 'en-US', timezoneId: 'America/New_York', serviceWorkers: 'block', hasTouch: width < 768 });
  page.setDefaultTimeout(15000);
  let step = 'home', exploring = false;
  const reads = [];
  const issue = (...details) => report.errors.push([width, step, ...details]);
  const check = name => { step = name; report.checks.push([width, step]); };
  const el = selector => page.locator(selector).first();
  const wait = selector => el(selector).waitFor();
  const lang = value => el('.language-select').selectOption(value);
  const settle = async () => {
    await page.evaluate(async () => {
      await document.fonts.ready;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });
  };
  const go = async (hash, selector) => {
    await page.goto(`${origin}/#/${hash}`);
    await wait(selector);
    await settle();
  };
  page.on('pageerror', error => issue('exception', error.name));
  page.on('response', async response => {
    const path = new URL(response.url()).pathname;
    if (response.status() >= 400) issue(path, response.status());
    if (path === '/api/v1/research/basemap') {
      const data = await response.json().catch(() => null); // A moving map cancels superseded reads.
      if (data) report.vectors.push({ width, roads: data.roads.length, parks: data.parks.length, buildings: data.buildings.length });
    }
  });
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname;
    if (url.origin !== origin || req.method() !== 'GET' || /\/ai\/chat|\/transit\/(map|flows|live)|journeymap|demandmap/i.test(path) ||
        (exploring && path.includes('/transit/'))) {
      issue('unexpected request', path);
      return route.abort();
    }
    if (path.startsWith('/api/') || path.endsWith('.geojson')) {
      reads.push(path);
      report.requests[path] = (report.requests[path] ?? 0) + 1;
    }
    return route.continue();
  });
  const ready = async (family, level) => {
    await wait(`.urban-atlas .atlas-${family}`);
    await wait('.atlas-summary .atlas-ranking button');
    await wait('.atlas-legend strong');
    await page.waitForFunction(level => document.querySelector('.plate-number')?.textContent.endsWith(`0${level}`), level);
    if (level === 3) await page.waitForFunction(() => Number(document.querySelector('.street-drawing')?.dataset.roads) > 0 &&
      !/Loading|Drawing|unavailable|正在|暂不可用/.test(document.querySelector('.base-status')?.textContent ?? ''));
    else await wait('.plate-region');
    await settle();
  };
  const choose = async (family, level = 1) => {
    const index = families.indexOf(family);
    if (await el('.atlas-sources select').isVisible()) await el('.atlas-sources select').selectOption(family);
    else await page.locator('.atlas-sources button').nth(index).click();
    await ready(family, level);
  };
  const state = () => page.evaluate(() => {
    const atlas = document.querySelector('.urban-atlas');
    const drawing = atlas.querySelector('.street-drawing');
    return {
      hash: location.hash, controls: [...atlas.querySelectorAll('input,select')].map(e => e.value),
      source: getComputedStyle(atlas).getPropertyValue('--source-ink'),
      selection: [...atlas.querySelectorAll('.atlas-index-list button')].findIndex(e => e.hasAttribute('aria-current')),
      chart: atlas.querySelector('[role=slider]')?.getAttribute('aria-valuenow'),
      disclosures: atlas.querySelectorAll('.atlas-summary details[open]').length,
      viewport: drawing && [drawing.dataset.zoom, drawing.dataset.roads, drawing.dataset.buildings,
        atlas.querySelector('.leaflet-map-pane').style.transform, drawing.style.transform],
    };
  });
  // Capture real city data locally. On the rental plate omit prices and rankings;
  // use its navigation-only district geometry, never a provider-area choropleth.
  const snap = async (name, family, level, capture = true) => {
    step = name;
    await ready(family, level);
    await page.mouse.move(1, 1);
    await page.evaluate(() => scrollTo(0, 0));
    await settle();
    const before = await state();
    const canvas = level === 3 ? await el('.street-drawing').elementHandle() : null;
    const initial = reads.length;
    for (const language of ['en', 'zh-CN']) {
      if (language !== 'en') await lang(language);
      await settle();
      assert.deepEqual(await state(), before, 'language switch changed analytical state');
      if (canvas) assert.ok(await canvas.evaluate(e => e.isConnected), 'street map remounted');
      assert.equal(await page.locator(retired).count(), 0);
      const checks = await page.evaluate(() => {
        const atlas = document.querySelector('.urban-atlas');
        const panels = [...atlas.querySelectorAll('.atlas-filters,.atlas-navigation,.atlas-stage,.atlas-inspection,.atlas-summary,.atlas-local-index')];
        const swatches = [...atlas.querySelectorAll('.atlas-legend i')].map(e => getComputedStyle(e).backgroundColor);
        const fills = [...atlas.querySelectorAll('.plate-region')].map(e => getComputedStyle(e).fill);
        const colorsMatch = fills.every(color => color.startsWith('url(') || swatches.includes(color));
        const rows = atlas.querySelectorAll('.atlas-ranking button').length;
        return { language: document.documentElement.lang, title: document.querySelector('h1').textContent,
          overflow: document.documentElement.scrollWidth - innerWidth,
          clipped: panels.filter(e => e.scrollWidth > e.clientWidth + 2).map(e => e.className),
          alert: !!atlas.querySelector('[role=alert],.message'), invalid: /Map Stops|Transit overlay|Transportation view|公共交通|叠加交通线网|\{\w+\}|\[object Object\]/.test(atlas.innerText),
          legend: swatches.length, colorsMatch, rows, areas: fills.length, landmarks: atlas.querySelectorAll('.landmark').length };
      });
      assert.equal(checks.language, language);
      assert.equal(checks.title, language === 'en' ? 'Explore' : '探索地图');
      if (checks.overflow > 1 || checks.clipped.length || checks.invalid || checks.alert || !checks.colorsMatch ||
        !checks.rows || !checks.legend || (level === 1 && checks.areas !== 5) || (level === 2 && checks.areas !== 18)) issue('layout or map', checks);
      const file = `${name}-${language}-${width}.png`;
      if (capture) {
        const rental = family === 'rental';
        await page.screenshot({ path: `${dir}/${file}`, fullPage: true, animations: 'disabled',
          mask: rental ? [page.locator('.atlas-measure strong,.atlas-index-list,.atlas-lookup p')] : [],
          maskColor: '#d6d1db', style: rental ? '.atlas-legend span:not(:has(.unmapped,.selected)) {color:transparent}' : '' });
      }
      report.screens.push({ width, name, family, level, file: capture ? file : null, tone: before.source, ...checks });
    }
    await lang('en');
    await settle();
    assert.deepEqual(await state(), before, 'returning to English changed analytical state');
    if (reads.length !== initial) issue('unexpected data read on language switch', reads.slice(initial));
    return before;
  };
  const selectLocalArea = async () => {
    // panTo loads a new viewport at moveend. Don't attribute a late pan response
    // to the next language switch or test the previous viewport's drawing.
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/research/basemap'),
      el('.atlas-local-index select').selectOption({ index: 1 }),
    ]);
    await response.finished();
    await settle();
  };
  const city = async family => {
    await el('.atlas-crumbs a').click();
    await ready(family, 1);
  };
  const borough = async family => {
    await el('.atlas-jump select').selectOption('BROOKLYN');
    await ready(family, 2);
  };
  const street = async family => {
    await page.locator('.atlas-jump select').nth(1).selectOption('302');
    await ready(family, 3);
  };
  try {
    await page.goto(origin + '/');
    await wait('#ai-message');
    assert.deepEqual(await page.locator('.primary-nav a').allTextContents(), ['AI Assistant', 'Explore', 'Quick Analysis', 'Detailed Search']);
    assert.equal(await el('.ai-profile select').inputValue(), 'fast');
    assert.equal(await page.locator('.ai-profile option').count(), 4);
    assert.equal(await page.locator('.technical-menu a').count(), 2);
    exploring = true;
    check('navigation');
    await el('.primary-nav a[href="#/explore"]').click();
    await ready('311', 1);
    assert.equal(new URL(page.url()).hash, '#/explore');
    assert.deepEqual(await page.locator('.atlas-sources button').allTextContents(), names);
    assert.deepEqual(await page.locator('.atlas-sources option').allTextContents(), names);
    const tones = new Set();
    tones.add((await snap('311-city', '311', 1)).source);
    check('all five boroughs and 59 community districts');
    for (const [area, count] of [['MANHATTAN', 12], ['BRONX', 12], ['BROOKLYN', 18], ['QUEENS', 14], ['STATEN ISLAND', 3]]) {
      await el('.atlas-jump select').selectOption(area);
      await ready('311', 2);
      assert.equal(await page.locator('.plate-region').count(), count);
      assert.equal(await page.locator('.atlas-index-list button').count(), count);
      await city('311');
    }
    check('region selection, category, dates and interactive chart');
    await el('.plate-region[aria-label="Explore Brooklyn"]').click();
    await ready('311', 2);
    await snap('311-borough', '311', 2);
    await el('.atlas-filters input[type=date]').fill('2026-10-01');
    await el('.picker summary').click();
    await el('.picker-menu button[title]').click();
    await page.waitForFunction(() => location.hash.includes('category_label=') && location.hash.includes('from=2026-10-01'));
    await ready('311', 2);
    await el('.atlas-summary details summary').click();
    await wait('.atlas-summary .bar-row');
    await el('.atlas-summary svg[role=slider]').press('Home');
    const chart = await snap('311-chart', '311', 2);
    assert.equal(chart.chart, '1');
    await el('.atlas-reset').click();
    await ready('311', 2);
    await el('.plate-region[aria-label="Explore District 2"]').press('Enter');
    await ready('311', 3);
    check('local vector geometry, building detail, NTA review');
    await wait('.atlas-local-index select');
    await snap('311-street', '311', 3);
    await page.getByRole('button', { name: 'Street detail' }).click();
    await page.waitForFunction(() => +document.querySelector('.street-drawing')?.dataset.buildings > 0);
    const detail = await snap('311-buildings', '311', 3);
    assert.ok(Number(detail.viewport[0]) >= 16);
    await selectLocalArea();
    await wait('.area-analysis .card-total');
    await snap('311-neighborhood', '311', 3, false);
    await page.getByRole('button', { name: 'Fit area' }).click();
    await page.waitForFunction(() => +document.querySelector('.street-drawing')?.dataset.zoom < 16);
    check('no neighborhood review for other metrics or more than 366 days');
    await page.getByLabel('Metric', { exact: true }).selectOption('closed');
    await ready('311', 3);
    assert.equal(await page.locator('.atlas-local-index,.area-analysis,.pin-label').count(), 0);
    await page.getByLabel('Date range').selectOption('full');
    await page.getByLabel('Metric', { exact: true }).selectOption('requests');
    await ready('311', 3);
    assert.equal(await page.locator('.atlas-local-index,.area-analysis,.pin-label').count(), 0);
    await el('.atlas-reset').click();
    await wait('.atlas-local-index select');
    await city('311');

    check('HPD class and geographic comparison');
    await choose('hpd');
    await page.getByLabel('Violation class').selectOption('C');
    tones.add((await snap('hpd-city', 'hpd', 1)).source);
    await el('.atlas-summary button[title="Brooklyn"]').click();
    await snap('hpd-districts', 'hpd', 2);
    await street('hpd');
    await snap('hpd-street', 'hpd', 3, false);
    await city('hpd');

    check('ACS editions, district tabulation areas and census tracts');
    await choose('acs');
    assert.equal(await page.locator('.atlas-filters input[type=date]').count(), 0);
    tones.add((await snap('acs-city', 'acs', 1)).source);
    await page.getByLabel('Statistical edition').selectOption('acs5_2024');
    await page.getByLabel('Metric', { exact: true }).selectOption('units');
    await borough('acs');
    await wait('.plate-region[aria-label*="BK02"]');
    await snap('acs-cdta', 'acs', 2);
    await street('acs');
    await page.getByRole('button', { name: 'Show census tracts' }).click();
    await selectLocalArea();
    await wait('.atlas-local-index p');
    await snap('acs-tracts', 'acs', 3);
    await city('acs');

    check('rental series, monthly dates, provider areas and navigation-only boundaries');
    await choose('rental');
    await page.getByLabel('Bedrooms').selectOption('1');
    await el('.atlas-filters input[type=month]').fill('2026-10');
    await page.waitForFunction(() => location.hash.includes('through=2026-10-31'));
    tones.add((await snap('rental-city', 'rental', 1, false)).source);
    await borough('rental');
    await el('.atlas-lookup select').selectOption({ index: 1 });
    await wait('.atlas-lookup p');
    assert.equal(await page.locator('.plate-region[fill="url(#reference)"]').count(), 18);
    await snap('rental-borough', 'rental', 2);
    await street('rental');
    await snap('rental-street', 'rental', 3, false);
    await page.getByLabel('Market series').selectOption('zori');
    await wait('.atlas-lookup select');
    assert.equal(await el('.atlas-filters select').inputValue(), 'zori');
    await city('rental');

    check('weather grid, observed stations and selected point');
    await choose('weather');
    tones.add((await snap('weather-grid', 'weather', 1)).source);
    assert.equal(tones.size, 5);
    await page.getByLabel('Observation type').selectOption('station');
    await wait('.station-point');
    await el('.station-point[aria-pressed=false]').press('Enter');
    await snap('weather-stations', 'weather', 1);
    await borough('weather');
    await snap('weather-borough', 'weather', 2, false);
    await street('weather');
    await page.getByLabel('Metric', { exact: true }).selectOption('rain');
    await snap('weather-street', 'weather', 3);
    await lang('zh-CN');
    await page.reload();
    await ready('weather', 3);
    assert.equal(await el('.language-select').inputValue(), 'zh-CN');
    assert.equal(await el('.atlas-filters select').inputValue(), 'rain');
    await lang('en');

    check('bookmarks and aliases');
    for (const [i, [search, metric]] of bookmarks.entries()) {
      await go(`explore?${search}`, `.atlas-${families[i]}`);
      await ready(families[i], i === 3 ? 2 : 3);
      assert.equal(new URL(page.url()).hash, '#/explore?' + search);
      assert.equal(await el('.atlas-filters select').inputValue(), metric);
      assert.equal(await page.locator(retired).count(), 0);
    }
    await go('explore?metric=units&overlay=transit&route=7&borough=QUEENS', '.atlas-acs');
    assert.equal(new URL(page.url()).hash, '#/explore?metric=units&borough=QUEENS');
    await ready('acs', 2);
    assert.equal(await page.locator(retired).count(), 0);
    await go('map?metric=class_c&borough=QUEENS', '.atlas-hpd');
    assert.equal(new URL(page.url()).hash, '#/explore?metric=class_c&borough=QUEENS');
    assert.equal(await page.getByLabel('Violation class').inputValue(), 'C');
    exploring = false;
    check('legacy transit handoffs without map or live requests');
    for (const [hash, path, selector] of [
      ['transit-map?route=B41&mode=bus', 'detailed-search', '.transit-research table tbody tr'],
      ['explore?metric=transit&view=ridership&route=B41&mode=bus', 'quick-analysis', '.transit-series table tbody tr'],
      ['explore?metric=transit&view=reliability&route=7&mode=subway', 'quick-analysis', '.transit-series .intel-bars button'],
      ['explore?metric=transit&view=ridership&mode=subway', 'quick-analysis', '.transit-series .research-highlight'],
      ['detailed-search?metric=transit&view=history&kind=reliability&route=7', 'detailed-search', '.transit-series table:has(caption:text("Route performance")) tbody tr'],
      ['explore?metric=transit&view=live&route=7', 'quick-analysis', '.transit-research .transit-run:enabled'],
    ]) {
      step = `handoff ${hash}`;
      await go(hash, selector);
      assert.ok(new URL(page.url()).hash.startsWith(`#/${path}?metric=transit`));
      if (hash.includes('mode=bus')) assert.match(await el('.transit-research table tbody').innerText(), /B41/);
      assert.equal(await page.locator(`${retired},.urban-atlas,.leaflet-container,.schematic`).count(), 0);
    }
    check('regional comparison chart and return to Explore');
    exploring = true;
    await go('explore?metric=violations&severity=C&' + dates, '.atlas-hpd');
    await ready('hpd', 1);
    await el('.atlas-summary a[href*="grain=borough"]').click();
    await wait('.research-results figure');
    await page.screenshot({ path: `${dir}/hpd-comparison-en-${width}.png`, fullPage: true, animations: 'disabled' });
    await el('.research-results a[href^="#/explore"]').click();
    await ready('hpd', 1);
    assert.equal(await page.getByLabel('Violation class').inputValue(), 'C');
    check('regional overview hands off compatible filters only');
    await go(`quick-analysis?view=region&metric=violations&severity=C&borough=BROOKLYN&district=302&${dates}`, '.region-review .atlas-summary');
    await el('.region-review a[href^="#/explore"]').click();
    await ready('hpd', 3);
    assert.equal(new URL(page.url()).hash, `#/explore?metric=violations&borough=BROOKLYN&district=302&${dates}&severity=C`);
    assert.ok(report.vectors.some(v => v.width === width && v.roads && v.parks && v.buildings));
    console.log(width, 'complete, issues:', report.errors.length);
  } catch (error) {
    // Do not write page values, market data or response bodies to the log.
    issue(error.name, error.stack?.match(/explore-acceptance.mjs:\d+/)?.[0]);
    console.log(width, step, report.errors.at(-1));
  } finally {
    await page.close();
    await save();
  }
}
try {
  const widths = process.argv.slice(2).map(Number);
  for (const width of widths.length ? widths : [1366, 768, 390, 320]) await run(width);
} finally { await browser.close(); }
if (report.errors.length) process.exitCode = 1;
