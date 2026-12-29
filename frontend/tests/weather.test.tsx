// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { setLanguage } from '../src/i18n';
import { ask, decode, type Reply } from '../src/api/assistant';
import type { Facts, Series, Station, StudyResult } from '../src/api/weather';
import { Findings } from '../src/pages/Findings';
import WeatherViews, { monthly } from '../src/pages/WeatherViews';

const station: Station = {
  id: 'USW00000001', name: 'Sample station', lat: 40.8, lon: -73.93, distance_km: 0, borough: 'BRONX',
  days: { TAVG: 3, TMAX: 2, TMIN: 2, SNOW: 0, SNWD: 0, PRCP: 4 }, derived: 1,
};
const external: Station = { ...station, id: 'USW00000002', lat: 40.4, name: 'Outside sample', borough: null, distance_km: 12 };
const series: Series = {
  label: 'Bronx weather', method: 'proxy', members: [{ id: station.id, distance_km: 2.35 }],
  points: [3, null, 0, -1].map((value, i) => ({ date: `2025-01-0${i + 1}`, value, count: i,
    contributors: value === null ? 0 : 1, derived: +(i === 2), ids: value === null ? [] : [station.id] })),
};
const study: StudyResult = {
  id: 'W1', query: { operation: 'association', variable: 'TAVG', categories: ['HEAT/HOT WATER'],
    start: '2025-01-01', end_inclusive: '2025-01-04', grain: 'day' },
  stations: [station], series: [series], notes: ['Synthetic values'],
  rows: [0, 1].map(lag => ({ label: series.label, series: 0, lag, metrics: { n: 3 - lag, pearson: lag ? null : -.85, spearman: lag ? null : -.9 } })),
};
const body = {
  status: 'success', answer: 'Daily comparison', studies: [study], parent: null, references: [], evidence: [], views: [],
  execution: { run_id: 'r', attempts: [], timeline: [], basis: {}, recovery: [], objectives: [], unanswered: [], completed: [],
    db_ms: 0, model_ms: 0, elapsed_ms: 1, verification_ms: 0, model: 'test', policy: 'observe' },
};
const parsed = (patch: Partial<StudyResult>) => decode({ ...body, studies: [{ ...study, ...patch }] });
const localMap = () => vi.stubGlobal('fetch', vi.fn());
afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); });

it('rejects invalid station identities, unsupported geography, units and impossible coverage', () => {
  expect(parsed({}).studies).toEqual([study]);
  for (const patch of [{ id: 'unknown' }, { borough: 'OTHER' }, { distance_km: 3 }, { lat: 41e5 }, { lon: null },
    { derived: 4 }, { days: { ...station.days, PRCP: 5 } }, { days: { TAVG: 4 } }]) {
    expect(() => parsed({ stations: [{ ...station, ...patch } as Station] })).toThrow();
  }
  expect(() => parsed({ stations: [station, station] })).toThrow();
  expect(() => decode({ ...body, studies: [study, study] })).toThrow();
  expect(() => decode({ ...body, hide_study_charts: 'no' })).toThrow();
  expect(() => parsed({ query: { ...study.query, variable: 'F' as 'TAVG' } })).toThrow();
  expect(() => parsed({ query: { ...study.query, start: '2024-12-31' } })).toThrow();
  expect(() => parsed({ query: { ...study.query, variable: 'PRCP' } })).toThrow();
  expect(decode({ ...body, status: 'unsupported' }).studies).toEqual([]);
});

it('rejects missing calendar buckets, ambiguous members, negative counts and unbound metrics', () => {
  for (const patch of [{ members: [] }, { members: [...series.members, ...series.members] },
    { members: [{ id: external.id, distance_km: 4 }] }, { method: 'area' }, { points: series.points.slice(1) },
    { points: [...series.points].reverse() }]) {
    expect(() => parsed({ series: [{ ...series, ...patch } as Series] })).toThrow();
  }
  for (const patch of [{ count: -1 }, { value: Infinity }, { ids: [external.id] }, { contributors: 0 },
    { date: series.points[1].date }, { derived: 2 }]) {
    const points = [{ ...series.points[0], ...patch }, ...series.points.slice(1)];
    expect(() => parsed({ series: [{ ...series, points }] })).toThrow();
  }
  const invalidRows: Partial<Facts>[] = [{ metrics: { n: -1 } }, { metrics: { pearson: 1.01 } }, { metrics: { spearman: NaN } },
    { series: 2 }, { lag: 1.5 }];
  for (const patch of invalidRows) {
    expect(() => parsed({ rows: [{ ...study.rows[0], ...patch }] })).toThrow();
  }
});

it('keeps contributor identities when a panel falls below the daily estimate threshold', () => {
  const panel: Series = { ...series, method: 'mean', members: [...series.members, { id: external.id, distance_km: 12 }],
    points: series.points.map(p => p.value === null ? { ...p, ids: [station.id], contributors: 1 } :
      { ...p, ids: [station.id, external.id], contributors: 2 }) };
  const response = parsed({ series: [panel], stations: [station, external] });
  expect(response.studies![0].series[0].points[1]).toMatchObject({ value: null, contributors: 1, ids: [station.id], count: 1 });
});

it('supports complete Monday labels, keeping partial edge weeks null and counting derived station-days', () => {
  const missing = { value: null, count: null, contributors: 0, derived: 0, ids: [] };
  const points = [{ ...missing, date: '2024-12-30' },
    { date: '2025-01-06', value: 1, count: 10, contributors: 1, derived: 2, ids: [station.id] },
    { ...missing, date: '2025-01-13' }];
  const weekly = { query: { ...study.query, grain: 'week' as const, end_inclusive: '2025-01-13' },
    stations: [{ ...station, days: { ...station.days, TAVG: 7 }, derived: 2 }], series: [{ ...series, points }] };
  expect(parsed(weekly).studies![0].series[0].points[1].derived).toBe(2);
  expect(() => parsed({ ...weekly, series: [{ ...series, points: points.slice(1) }] })).toThrow();
});

it('renders only verified chart data, preserves zero pairs and breaks both sides of missing readings', async () => {
  localMap();
  const reply: Reply = parsed({});
  render(<WeatherViews zh={false} study={reply.studies![0]} />);
  const trend = await screen.findByRole('img', { name: /TAVG.*by day/ });
  expect(trend.querySelector('path')!.getAttribute('d')!.match(/[ML]/g)).toEqual(['M', 'M', 'L']);
  expect(trend.querySelectorAll('circle[fill="white"]')).toHaveLength(1);
  expect(screen.getByRole('img', { name: /Same-period pairs.*n = 3/ }).querySelectorAll('circle')).toHaveLength(3);
  expect(screen.getByRole('img', { name: /Correlation by lag/ }).querySelectorAll('circle')).toHaveLength(2);
  expect(screen.getByText(/Positive lag/).textContent).toContain('not causation');
  expect(screen.getByText(/2.35 km/)).toBeTruthy();
  expect(screen.getByText(/Synthetic values/)).toBeTruthy();
  fireEvent.click(screen.getByRole('checkbox'));
  expect(screen.queryByRole('img', { name: /TAVG.*by day/ })).toBeNull();
});

it('pairs by calendar lag, respecting common-date exclusions without deleting timeline values', () => {
  localMap();
  const comparison = { ...study, series: [{ ...series, fit_excluded_dates: ['2025-01-01'] }],
    rows: study.rows.map(r => ({ ...r, metrics: { ...r.metrics, n: r.lag ? 1 : 2 } })) };
  expect(() => parsed({ series: [{ ...series, fit_excluded_dates: ['2025-01-02'] }] })).toThrow();
  render(<WeatherViews zh={false} study={comparison} />);
  expect(screen.getByRole('img', { name: /by day/ }).querySelectorAll('circle')).toHaveLength(3);
  expect(screen.getByRole('img', { name: /Same-period pairs.*n = 2/ }).querySelectorAll('circle')).toHaveLength(2);
  fireEvent.change(screen.getByLabelText(/Scatter lag/), { target: { value: '1' } });
  const scatter = screen.getByRole('img', { name: /Lag 1 .*n = 1/ });
  expect(scatter.querySelector('circle title')?.textContent).toContain('2025-01-03 · 0 °C → 2025-01-04 · 3');
});

it('keeps observed, proxy and regional estimates distinct, including missing-only and text-only views', () => {
  localMap();
  const many = { ...study, series: [series, { ...series, label: 'Mean', method: 'mean' as const },
    { ...series, label: 'IDW', method: 'idw' as const }] };
  setLanguage('zh-CN');
  const { rerender } = render(<WeatherViews zh study={many} hideCharts />);
  expect(screen.queryByRole('img')).toBeNull();
  expect(screen.getByText(/站点代理 ·/)).toBeTruthy();
  expect(screen.getByText(/多站均值估计 ·/)).toBeTruthy();
  expect(screen.getByText(/距离加权估计 ·/)).toBeTruthy();
  expect(fetch).not.toHaveBeenCalled();
  rerender(<WeatherViews zh study={{ ...study, stations: [], rows: [], series: [], notes: ['不可用'] }} />);
  expect(screen.getByText('不可用')).toBeTruthy();
  expect(screen.queryByRole('img')).toBeNull();
});

it('labels external references and lets users inspect all variables without a map', () => {
  localMap();
  const coverage = parsed({ query: { ...study.query, operation: 'coverage', categories: [] }, stations: [station, external],
    rows: [{ label: 'BRONX', lag: null, series: null, metrics: { stations: 1, TAVG_stations: 1, TAVG_days: 3, PRCP_days: 4 } }], series: [] });
  render(<WeatherViews study={coverage.studies![0]} zh={false} />);
  expect(screen.queryByRole('img', { name: 'Weather station locations' })).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(/Station coverage · usable days by variable/));
  expect(screen.getByText(external.id)).toBeTruthy();
  expect(screen.getByText(/12 km to NYC boundary/)).toBeTruthy();
  const byArea = screen.getByRole('table', { name: /availability by area/ });
  expect(byArea.querySelector('tbody td:last-child')?.textContent).toBe('3');
  fireEvent.change(screen.getByLabelText('Coverage variable'), { target: { value: 'PRCP' } });
  expect(byArea.querySelector('tbody td:last-child')?.textContent).toBe('4');
});

it('uses full calendar months only, averaging temperature but summing precipitation and retaining zero days', () => {
  const points = Array.from({ length: 60 }, (_, i) => ({ ...series.points[0],
    date: new Date(Date.UTC(2025, 0, 1 + i)).toISOString().slice(0, 10), value: i === 0 ? null : i === 31 ? 0 : 2 }));
  const values = { ...series, points };
  expect(monthly(values, true)).toEqual([
    { month: '2025-01', value: null }, { month: '2025-02', value: 54 }, { month: '2025-03', value: null },
  ]);
  expect(monthly(values, false)[1].value).toBe(54 / 28);
});

it('submits a blocked question only as an explicit local revalidation input', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(body) + '\n')));
  const call = (prior?: string) => ask('不属于个人信息', null, new AbortController().signal,
    { session: 's', conversation: 'c' }, () => {}, 'fast', prior);
  await call(); await call('公园附近的投诉');
  const calls = vi.mocked(fetch).mock.calls;
  expect(JSON.parse(calls[0][1]!.body as string)).not.toHaveProperty('previous_blocked');
  expect(JSON.parse(calls[1][1]!.body as string).previous_blocked).toBe('公园附近的投诉');
  expect(calls[1][0]).toBe('/api/v1/ai/chat');
});

it('uses only selected weather evidence and switches views without mounting the workspace', () => {
  const reply = { ...parsed({}), visuals: ['W1'] };
  const { container, rerender } = render(<Findings reply={{ ...reply, artifact_kind: 'scatter' }} snapshot={null} />);
  expect(screen.getByRole('img', { name: /n = 3/ }).querySelectorAll('circle')).toHaveLength(3);
  expect(container.querySelectorAll('select, input')).toHaveLength(0);
  expect(container.querySelector('.ai-inspector:not([open]) .wx-study')).toBeTruthy();
  rerender(<Findings reply={{ ...reply, artifact_kind: 'line' }} snapshot={null} />);
  const chart = screen.getByRole('img', { name: /by day/ });
  expect(chart.querySelector('path')?.getAttribute('d')?.match(/[ML]/g)).toEqual(['M', 'M', 'L']);
  rerender(<Findings reply={{ ...reply, artifact_kind: 'bar' }} snapshot={null} />);
  expect(screen.getByRole('img').querySelectorAll('rect')).toHaveLength(3);
  rerender(<Findings reply={{ ...reply, visuals: [] }} snapshot={null} />);
  expect(container.querySelector('.ai-weather, svg')).toBeNull();
  expect(container.querySelector('.ai-inspector:not([open]) .wx-study')).toBeTruthy();
  rerender(<Findings question="每天的温度，给表格" reply={{ ...reply, artifact_kind: 'table' }} snapshot={null} />);
  expect(container.querySelectorAll('.ai-weather details[open] tbody tr')).toHaveLength(4);
});
