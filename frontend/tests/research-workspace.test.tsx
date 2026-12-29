// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { apiParams, defaults, partial } from '../src/analysis/scope';
import { extent, matchedRows, matchedYtd, priorPeriod, problemMix, reconciled } from '../src/analysis/research';
import { decodeSnapshot } from '../src/api/snapshot';
import { catalogue, projection, type Dataset, type MetricRow, type Projection } from '../src/api/research';
import { ResearchWorkspace } from '../src/pages/ResearchWorkspace';

// Synthetic coverage, values and labels. These tests never open a real research edition.
const d = (id: string, fields: Partial<Dataset> = {}): Dataset => ({
  id, edition: 'fixture', first: '2025-01-01', last: '2026-12-22', complete_through: '2026-12-21', notes: [], ...fields,
});
const datasets = [d('311'), d('acs1', { last: '2025-12-31', complete_through: '2025-12-31' }),
  d('hpd', { first: '2025-01-02', scoped_from: '2025-01-01' }),
  d('streeteasy', { last: '2026-11-30', complete_through: '2026-11-30' }),
  d('weather', { grid_last: '2026-11-10', grid_scaled_through: '2026-10-31',
    sources: { grid: { PRCP: { first: '2025-01-01', last: '2026-11-08' } } } }),
];
const row = (fields: Partial<MetricRow> = {}): MetricRow => ({ area: 'BRONX', period: '2026-01', series: 'requests', value: 120, ...fields });
const response = (rows: MetricRow[], metric = 'requests'): Projection => ({ metric, rows, notes: [], source: 'Synthetic provider', unit: 'units' });
const fixture = (route: string, project: (params: URLSearchParams) => Projection) => {
  window.history.replaceState(null, '', `#/${route}`);
  const calls: URLSearchParams[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    const url = new URL(path, location.href);
    if (url.pathname === '/api/v1/research/status') return Response.json({ datasets });
    if (url.pathname === '/api/v1/atlas/facets') return Response.json({ items: [] });
    if (url.pathname !== '/api/v1/research/metrics') throw Error('unexpected route');
    calls.push(url.searchParams);
    return Response.json(project(url.searchParams));
  }));
  render(<ResearchWorkspace page={route.split('?')[0]}><p>Original tool</p></ResearchWorkspace>);
  return calls;
};
afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });

it('reads two years only from an extended edition and detects interior coverage gaps', () => {
  const months = Array.from({ length: 23 }, (_, i) => new Date(Date.UTC(2025, i, 1)).toISOString().slice(0, 10));
  const s = decodeSnapshot({ source_key: 'nyc-open-data:erm2-nwe9', accepted_count: 9,
    min_created_at: '2025-01-01T00:00:02', max_created_at: '2026-12-22T03:00:00',
    coverage: { status: 'verified', complete_months: months, partial_months: ['2026-12-01'] } });
  expect(defaults(s).through).toBe('2026-11-30');
  const scope = { ...defaults(s), from: '2025-01-01', through: '2026-12-22' };
  expect(apiParams(scope, s)).toMatchObject({ start: '2025-01-01', end: '2026-12-23' });
  expect(partial(scope, s)).toBe(true);
  expect(partial({ ...scope, through: '2026-11-30' }, s)).toBe(false);
  months.splice(4, 1);
  expect(partial({ ...scope, through: '2026-11-30' }, s)).toBe(true);
  expect(apiParams({ ...scope, through: '2026-12-23' }, s)).toBeNull();
});

it('calculates matched windows from each source and its native product rather than global end dates', () => {
  expect(matchedYtd(extent('requests', datasets)!)).toEqual({ from: '2026-01-01', through: '2026-11-30' });
  expect(matchedYtd(extent('severity', datasets)!)).toEqual({ from: '2026-01-01', through: '2026-11-30' });
  expect(matchedYtd(extent('association', datasets)!)).toEqual({ from: '2026-01-01', through: '2026-10-31' });
  expect(extent('rain', datasets)?.through).toBe('2026-11-08');
  expect(extent('association', [d('311')])).toBeNull();
  expect(extent('requests', [d('311', { available: false })])).toBeNull();
  const incomplete = extent('mix', [d('311', { complete: ['2025-01-01', '2025-03-01'] })])!;
  expect(reconciled({ from: '2025-01-01', through: '2025-03-31' }, incomplete)).toBe(false);
  expect(reconciled({ from: '2025-03-01', through: '2025-03-31' }, incomplete)).toBe(true);
  expect(priorPeriod({ from: '2024-01-01', through: '2024-02-29' })).toBeNull();
  expect(priorPeriod({ from: '2025-10-01', through: '2026-01-31' })).toBeNull();
});

it('compares like series, protects zero and rates, and preserves structural changes', () => {
  const before = [row({ series: 'per_home', base: 100 }), row({ value: 0 }), row({ series: 'A', base: 31, value: 10 })];
  const after = [row({ series: 'A', base: 41, value: 15 }), row(), row({ series: 'per_home', base: 101 })];
  expect(matchedRows(before, after)).toMatchObject([{ delta: null }, { delta: 120, percent: null }, { delta: 5, percent: 50 }]);
  expect(matchedRows([row()], [row({ partial: true })])[0].delta).toBeNull();
  expect(matchedRows([row()], [])[0].delta).toBeNull();
  expect(matchedRows([row({ series: 'temperature', value: 2 })], [row({ series: 'temperature', value: -3 })])[0])
    .toMatchObject({ delta: -5, percent: null });
  const group = (label: string | null, count: number) => ({ label, count, district: null, secondary: null });
  const mix = problemMix([group('Old', 6), group(null, 4)], [group('New', 2), group(null, 2)]);
  expect(mix.totals).toEqual([10, 4]);
  expect(mix.rows[0]).toMatchObject({ label: 'Old', delta: -6, points: -60 });
  expect(mix.rows.find((r) => r.label === 'New')?.points).toBe(50);
  const recoded = problemMix([group('HEAT/HOT WATER', 10)], [group('Heat/Hot Water', 4), group('HEAT/HOT WATER', 8)]);
  const separate = problemMix([group('PLUMBING', 10)], [group('Plumbing', 8)]);
  expect(separate.rows).toHaveLength(2);
  expect(separate.totals).toEqual([10, 8]);
  expect(recoded.rows).toEqual([{ label: 'HEAT/HOT WATER', before: 10, after: 12, delta: 2, points: 0 }]);
});

it('rejects malformed date windows and duplicate or non-finite cells', () => {
  expect(() => catalogue({ datasets: [d('311', { first: '2025-02-29' })] })).toThrow();
  expect(() => projection(response([row(), row()]))).toThrow();
  expect(() => projection(response([row({ value: NaN })]))).toThrow();
  expect(() => projection(response([row({ area: 'ADDRESS' })]))).toThrow();
});

it('integrates the native 311 records without issuing a projection or falling back to an aggregate', () => {
  const calls = fixture('detailed-search?district=302&borough=BROOKLYN', () => response([]));
  expect(screen.getByText('Original tool')).toBeTruthy();
  expect((screen.getByLabelText('Dataset & metric') as HTMLSelectElement).value).toBe('records');
  expect(calls).toHaveLength(0);
});

it('rejects narrower unsupported search geographies rather than widening them', async () => {
  const calls = fixture('detailed-search?metric=asking&borough=QUEENS&district=401', () => response([]));
  expect(screen.getByRole('alert').textContent).toContain('supports boroughs only');
  expect(calls).toHaveLength(0);
});

it('requests equal, complete year-to-date periods and supports quarter selection', async () => {
  const calls = fixture('quick-analysis?metric=requests&borough=BRONX&category_label=Example', (params) =>
    response([row({ value: params.get('start')?.startsWith('2025') ? 80 : 120 })]));
  await screen.findByText('+40 units');
  expect(calls.map((p) => [p.get('start'), p.get('end')]).sort()).toEqual([
    ['2025-01-01', '2025-11-30'], ['2026-01-01', '2026-11-30'],
  ]);
  expect(calls.every((p) => p.get('category') === 'Example' && p.get('borough') === 'BRONX')).toBe(true);
  fireEvent.change(screen.getByLabelText('Through (inclusive)'), { target: { value: '2026-12-22' } });
  expect(screen.getByRole('alert')).toBeTruthy();
  expect(calls).toHaveLength(2);
  fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'month' } });
  fireEvent.change(screen.getByLabelText('Interval'), { target: { value: 'quarter' } });
  await waitFor(() => expect(calls.at(-1)?.get('grain')).toBe('quarter'));
  expect(calls.at(-1)?.get('start')).toBe('2025-01-01');
  expect(calls.at(-1)?.get('end')).toBe('2026-12-22');
});

it('preserves the selected borough, period and category between comparable 311 measures', async () => {
  const calls = fixture('quick-analysis?metric=requests&category_label=Example&grain=month', (params) =>
    response([row()], params.get('metric')!));
  await screen.findByText('Synthetic provider');
  fireEvent.change(screen.getByLabelText('Borough'), { target: { value: 'QUEENS' } });
  fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-04-01' } });
  fireEvent.change(screen.getByLabelText('Dataset & metric'), { target: { value: 'per_home' } });
  await waitFor(() => expect(calls.at(-1)?.get('metric')).toBe('per_home'));
  expect(['borough', 'start', 'category', 'grain'].map((key) => calls.at(-1)!.get(key)))
    .toEqual(['QUEENS', '2026-04-01', 'Example', 'month']);
});

it('paginates bounded HPD summaries, not buildings, with an independently filterable class', async () => {
  const calls = fixture('detailed-search?metric=severity', () => response(Array.from({ length: 18 }, (_, i) =>
    row({ period: `2025-0${Math.floor(i / 2) + 1}`, series: i % 2 ? 'A' : 'I', value: 1, base: 2 })), 'severity'));
  await screen.findByText('1–15 of 18');
  fireEvent.click(screen.getByRole('button', { name: 'Next' }));
  expect(screen.getByText('16–18 of 18')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Violation class'), { target: { value: 'I' } });
  expect(screen.getByText('9 aggregate rows')).toBeTruthy();
  expect(screen.getAllByText('50%')).toHaveLength(9);
  expect(calls).toHaveLength(1);
  expect(calls[0].get('start')).toBe('2025-01-01');
});

it('uses published month controls and keeps restricted values out of links and downloads', async () => {
  const calls = fixture('detailed-search?metric=asking', () => response([row({ series: 'asking', value: 1234 })], 'asking'));
  await screen.findByText('1,234');
  expect(screen.getByLabelText('From').getAttribute('type')).toBe('month');
  expect(screen.getByLabelText('Through (inclusive)').getAttribute('max')).toBe('2026-11');
  fireEvent.change(screen.getByLabelText('Through (inclusive)'), { target: { value: '2026-02' } });
  await waitFor(() => expect(calls.at(-1)?.get('end')).toBe('2026-02-28'));
  expect(screen.queryByText(/export|download/i)).toBeNull();
  expect(screen.getAllByRole('link').every((a) => !a.getAttribute('href')?.includes('1234'))).toBe(true);
});

it('labels a static ACS survey and shows uncertainty without event controls', async () => {
  const calls = fixture('quick-analysis?metric=population', () => response([row({ series: 'population', moe: 4 })], 'population'));
  await screen.findByText('±4', { selector: '.research-bar span' });
  expect(screen.getByText(/Static survey estimate/)).toBeTruthy();
  expect(screen.queryByLabelText('From')).toBeNull();
  expect(calls[0].get('grain')).toBe('borough');
});
