// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { catalogue, DataStatus, ResearchLab } from '../src/pages/DataStatus';
import { setLanguage } from '../src/i18n';

const source = (id: string, extra: Record<string, unknown> = {}) => ({
  id, edition: `test-${id}`, count: 50, first: '2025-01-01', last: '2025-11-30',
  complete_through: '2025-11-30', published: null, acquired: '2025-12-01', last_refresh: '2025-12-01',
  metrics: [], geographies: [], notes: [], partial: [], missing: [], available: true, ...extra,
});
const datasets = [
  source('311', { partial: ['2025-11-01'] }), source('hpd', { sqlite_bytes: 1048576 }),
  source('buildings', { first: null, last: null, complete_through: null }),
  source('acs1', { published: '2026-10-29' }), source('acs5', { published: '2026-01-29' }),
  source('weather', { stations: 4, grid_scaled_through: '2025-10-31', missing: ['grid TAVG: 1 day'],
    sources: { grid: { TAVG: { count: 24, first: '2025-01-01', last: '2025-11-29', days: 13 } } } }),
  source('streeteasy', { missing_cells: 4 }), source('zori'),
  source('hud', { last: '2026-09-30', complete_through: '2026-09-30', missing: ['FY2027'] }), source('fmr'),
  source('geography', { first: null, last: null, complete_through: null }),
];
const lab = {
  pages: 6, transfer_bytes: 100, storage_bytes: 2097152,
  baseline: { matched: 10, changed: 2, added_before_cutoff: 1, missing_from_scope: 0 },
  spatial: { nta_unique: 42, joined: 50, unique_ids: 50, missing: 6, district_disagreements: 8,
    district_comparable: 41, boundary: 'sample' },
  measured: [{ label: 'Synthetic read', median_ms: 1.234, runs: 1, ms: [1.234] }],
};
const stub = () => {
  const routes: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = new URL(url, location.href).pathname;
    routes.push(path);
    if (path === '/api/v1/research/status') return Response.json({ datasets, lab });
    if (path === '/api/v1/transit/history/status') return Response.json({ available: true, edition: 'historic-test',
      static_edition: 'fixture', sources: [], matching: [], queries: 0, last_ms: null });
    if (path === '/api/v1/transit/live/status') return Response.json({ feeds: [] });
    if (path === '/api/v1/transit/status') return Response.json({
      edition: 'fixture', default_date: '2025-11-17', graph: { algorithm: 'Reverse scan', build_seconds: 7 },
      feeds: [{ feed: 'subway', name: 'Subway regular', acquired: '2025-11-11T05:40:00Z', version: 'test-v1',
        start: '2025-11-01', end: '2025-11-30', trips: 122, stops: 12, stop_times: 1400, routes: 3, available: true },
      { feed: 'ferry', name: 'Ferry', available: false, note: 'No usable source' }],
    });
    // Test that the historical archive has an independent fetch and failure boundary.
    if (path === '/api/v1/lab') return new Promise<Response>(() => {});
    throw Error('unexpected request');
  }));
  return routes;
};
afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); });

it('groups editions without treating a HUD validity date as a monthly price or a survey year as a release', async () => {
  stub();
  const { container } = render(<DataStatus />);
  await screen.findByText('Rental Market');
  expect(container.querySelectorAll('.data-family')).toHaveLength(7);
  await screen.findByText('Subway regular');
  expect(container.querySelectorAll('article.data-entry')).toHaveLength(13);
  expect(container.querySelectorAll('details[open]')).toHaveLength(0);
  expect(screen.getByText('Released 2026-10-29')).toBeTruthy();
  expect(screen.getByText('Market · 2025-11')).toBeTruthy();
  const family = screen.getByText('Rental Market').closest('details')!;
  fireEvent.click(family.querySelector('summary')!);
  expect(family.open).toBe(true);
  expect(family.querySelectorAll('article')).toHaveLength(4);
  expect(family.textContent).toContain('4 local series gaps · not zero');
  expect(family.textContent).toContain('Not available: FY2027');
  expect(screen.getByText('County grid')).toBeTruthy();
  expect(screen.getByText('Provisional period')).toBeTruthy();
});

it('shows individual transit receipts, effective dates and missing feeds separately', async () => {
  stub();
  render(<DataStatus />);
  const family = (await screen.findByText('Transportation')).closest('details')!;
  fireEvent.click(family.querySelector('summary')!);
  await screen.findByText('Subway regular');
  expect(family.querySelectorAll('article')).toHaveLength(2);
  expect(family.textContent).toContain('Service 2025-11-01 – 2025-11-30');
  expect(family.textContent).toContain('Acquired · 2025-11-11 05:40 UTC');
  expect(family.textContent).toContain('Version · test-v1');
  expect(family.textContent).toContain('No usable source');
});

it('keeps PostgreSQL evidence separate and loads it only on demand', async () => {
  const routes = stub();
  render(<ResearchLab />);
  await screen.findByRole('cell', { name: 'Synthetic read' });
  expect([...routes].sort()).toEqual(['/api/v1/research/status', '/api/v1/transit/status']);
  expect(await screen.findByText('Reverse scan')).toBeTruthy();
  expect(screen.getByText('42 · 84%')).toBeTruthy();
  expect(screen.getByText('1.234')).toBeTruthy();
  expect(screen.getByText('Shared')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /Academic archive/ }));
  expect(screen.queryByText('Synthetic read')).toBeNull();
  expect(screen.queryByText('Reverse scan')).toBeNull();
  expect(screen.getByText('Application architecture & relational model')).toBeTruthy();
  expect(routes.at(-1)).toBe('/api/v1/lab');
  fireEvent.click(screen.getByRole('button', { name: 'Current research' }));
  expect(screen.getByRole('cell', { name: 'Synthetic read' })).toBeTruthy();
});

it('opens the translated historical and provider inventory without polling upstream service', async () => {
  setLanguage('zh-CN');
  const routes = stub();
  render(<DataStatus />);
  fireEvent.click(await screen.findByText('公共交通'));
  expect(await screen.findByText('服务期 2025-11-01 – 2025-11-30')).toBeTruthy();
  expect(routes).not.toContain('/api/v1/transit/live/status');
  fireEvent.click(screen.getByText('客流、运营可靠性与实时数据源'));
  expect(await screen.findByText(/historic-test/)).toBeTruthy();
  expect(routes).toContain('/api/v1/transit/live/status');
  expect(routes).not.toContain('/api/v1/transit/live');
  expect(screen.getByText('版本 · test-v1')).toBeTruthy();
});

it('rejects duplicate editions and malformed counts instead of silently combining them', () => {
  expect(() => catalogue({ datasets: [...datasets, source('311')], lab })).toThrow();
  expect(() => catalogue({ datasets: [source('311', { count: -1 })], lab })).toThrow();
});
