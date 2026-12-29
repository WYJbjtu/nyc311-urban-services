// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { setLanguage } from '../src/i18n';
import { decode } from '../src/api/assistant';
import type { HousingResult } from '../src/api/housing';
import type { RentalResult, RentalRow } from '../src/api/rentals';
import { Findings } from '../src/pages/Findings';

const reply = {
  answer: 'Comparison', status: 'success', parent: null, evidence: [], references: [], views: [], visuals: ['R1'],
  execution: { run_id: 'test-run', attempts: [], timeline: [], basis: {}, recovery: [], objectives: [], unanswered: [], completed: [],
    db_ms: 0, model_ms: 0, elapsed_ms: 1, verification_ms: 0, model: 'test', policy: 'observe' },
};
const row = (period: string, n: number | null): RentalRow => ({
  label: 'Queens', borough: 'QUEENS', region_id: 'test:a', place: null, bedrooms: null,
  period, effective: null, end: null, revision: null, release: null, metrics: { zori: n },
});
const zori: RentalResult = {
  id: 'R1', query: { metric: 'zori', budget: null, people: null, rent: null }, definition: 'Synthetic example',
  observed_at: '2026-03-01T00:00:00Z', edition_sha256: 'a'.repeat(64), notes: [], attribution: 'Data Provided by Zillow Group.',
  rows: [row('2025-11', 2400), row('2025-12', 2456.56), row('2026-01', null), row('2026-02', 2520), row('2026-04', 2900)],
};
const safmr: RentalResult = {
  ...zori, attribution: 'HUD', query: { ...zori.query, metric: 'safmr', budget: 1500, people: 2 },
  rows: [1000, 1500, 2000, 2500, 3000].map((n, bedrooms) => ({
    ...row('FY2026', n), bedrooms, label: 'ZIP 11111', effective: '2025-10-01', end: '2026-09-30',
    revision: 'Initial', release: '2025-09-15', metrics: { safmr: n, budget: 1500, gap: n - 1500, share: n / 2, annual: n * 12 },
  })),
};
const read = (...rentals: RentalResult[]) => decode({ ...reply, rentals });
afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('checks source identity, dimensions, metadata, missing cells and monetary calculations before rendering', () => {
  expect(read(zori).rentals).toEqual([zori]);
  expect(decode({ ...reply, status: 'unsupported', rentals: [zori] }).rentals).toEqual([]);
  expect(() => read(zori, safmr)).toThrow();
  for (const patch of [{ attribution: '' }, { id: 'A1' }, { edition_sha256: 'abc' }, { observed_at: 'unknown' },
    { rows: [zori.rows[0], zori.rows[0]] }, { query: { ...zori.query, metric: 'asking' } }])
    expect(() => decode({ ...reply, rentals: [{ ...zori, ...patch }] })).toThrow();
  for (const patch of [{ period: '2025-13' }, { bedrooms: 0 }, { place: 0 }, { address: 'not allowed' }, { metrics: { zori: NaN } },
    { metrics: { zori: null, mom_pct: 0 } }, { metrics: { zori: 1000, asking: 1000 } }, { metrics: { safmr: 1000 } }])
    expect(() => decode({ ...reply, rentals: [{ ...zori, rows: [{ ...zori.rows[0], ...patch }] }] })).toThrow();
  const r = safmr.rows[0];
  for (const patch of [{ bedrooms: 5 }, { bedrooms: null }, { period: '2025-10' }, { release: '2025-02-30' }, { end: '2025-09-30' },
    ...[{ share: 300 }, { gap: 500 }, { annual: 1000 }, { budget: 1300 }].map(x => ({ metrics: { ...r.metrics, ...x } }))])
    expect(() => decode({ ...reply, rentals: [{ ...safmr, rows: [{ ...r, ...patch }] }] })).toThrow();
});

it('breaks a monthly series at both missing cells and omitted months, preserving source credit even with no chart', () => {
  const r = read(zori);
  const { container, rerender } = render(<Findings reply={r} snapshot={null} question="Chart the trend" />);
  const chart = screen.getByRole('img', { name: /ZORI/ });
  expect(chart.closest('details')).toBeNull();
  expect(chart.querySelectorAll('circle')).toHaveLength(4);
  expect(chart.querySelectorAll('g g line')).toHaveLength(1);
  expect(container.querySelector('.rent-details:not([open]) table')?.textContent).toContain('2456.56');
  expect(container.querySelector('.ai-sources button')).toBeNull();
  fireEvent.click(screen.getByText('Compare in table'));
  expect(container.querySelector('.rent-figure table')?.textContent).toContain('—');
  rerender(<Findings reply={{ ...r, answer: '租金走势 [R1.2.zori]', visuals: [] }} snapshot={null} />);
  expect(container.querySelector('.rent-figure')).toBeNull();
  expect(container.querySelector('.ai-inspector:not([open]) .rent-details')).toBeTruthy();
  expect(container.querySelector('.ai-answer')?.textContent).not.toContain('R1');
  rerender(<Findings reply={{ ...r, visuals: ['R1'], artifact_kind: 'line' }} question="租金走势，画图" snapshot={null} />);
  expect(container.querySelector('.ai-finding > .rent-figure')).toBeTruthy();
  rerender(<Findings reply={{ ...r, hide_study_charts: true }} snapshot={null} />);
  expect(container.querySelector('figure')).toBeNull();
  expect(container.querySelector('.ai-finding > .ai-rent-credit')?.textContent).toBe(zori.attribution);
});

it('keeps the bedroom benchmark scale fixed, uses the same budget scale and exposes dated HUD evidence', () => {
  setLanguage('zh-CN');
  const { container } = render(<Findings language="zh-CN" reply={{ ...read(safmr), answer: '看看不同户型的参考值。', study_references: ['R1.1.safmr'] }} snapshot={null} />);
  const bars = container.querySelector('.rent-bars')!;
  expect(bars.textContent).toContain('开间');
  expect(bars.textContent).toContain('4 卧');
  expect(parseFloat(bars.querySelectorAll('i')[2].style.width)).toBeCloseTo(200 / 3);
  expect(Array.from(bars.querySelectorAll('em'), el => el.style.left)).toEqual(Array(5).fill('50%'));
  expect(container.querySelector('.rent-details mark')?.textContent).toBe('US$1,000');
  expect(container.querySelector('.rent-details')?.textContent).toContain('2025-10-01 – 2026-09-30 · 初版');
  fireEvent.click(screen.getByText('看对比表'));
  expect(container.querySelector('.rent-figure tbody')?.textContent).toContain('+US$1,500');
});

it('separates counts and discount shares from asking rents and never prices unavailable cells at zero', () => {
  const asking: RentalResult = { ...zori, query: { ...zori.query, metric: 'asking' }, attribution: `StreetEasy · ${zori.attribution}`,
    rows: [null, 1750].map((n, bedrooms) => ({ ...row('2025-01', null), bedrooms, metrics: { asking: n, inventory: 41, discount_pct: 7.2 } })) };
  const inventory: RentalResult = { ...asking, id: 'R2', query: { ...asking.query, metric: 'inventory' },
    rows: asking.rows.map((r, i) => ({ ...r, metrics: { inventory: i * 5, discount_pct: i ? 20 : null } })) };
  const { container, rerender } = render(<Findings reply={read(asking, inventory)} snapshot={null} />);
  expect(container.querySelectorAll('figure')).toHaveLength(1);
  const cells = Array.from(container.querySelectorAll('.rent-details tbody tr:first-child td'), td => td.textContent);
  expect(cells).toContain('41');
  expect(cells).toContain('7.2%');
  expect(container.querySelector('.rent-bars b')?.textContent).toBe('—');
  expect(screen.queryByLabelText('Rental analysis')).toBeNull();
  rerender(<Findings reply={{ ...read(asking, inventory), visuals: ['R2'] }} snapshot={null} />);
  expect(container.querySelector('.rent-bars b')?.textContent).toBe('0');
  expect(container.querySelector('.rent-bars')?.textContent).not.toContain('$');
  asking.rows[0].metrics.discount_pct = 101;
  expect(() => read(asking)).toThrow();
});

it('joins only same-name whole borough rows to the matching historical rates and not to ZIP proxies', () => {
  const rates: HousingResult = {
    id: 'H1', edition_sha256: 'b'.repeat(64), observed_at: '2026-02-11T18:12:12Z', notes: [],
    query: { start: '2025-01-01', end_inclusive: '2025-10-31', boroughs: ['BRONX', 'QUEENS'], districts: [], group_by: ['borough'],
      classes: [], categories: [], orders: [], conditions: ['heat'], status: null, notice: null, compare_311: ['HEAT/HOT WATER'], top: null, associate: null },
    rows: ['BRONX', 'QUEENS'].map((borough, i) => ({ label: borough, borough, district: null, group: null, metrics: {
      buildings: 1, covered: 10, matched_violations: 1, matched_buildings: 1, violations: 10 + i, housing_units: 2000,
      per_1000_units: (10 + i) / 2, requests: 50 + i, requests_per_1000_units: (50 + i) / 2,
    } })),
  };
  const market = { ...zori, rows: [zori.rows[0], { ...row(zori.rows[0].period, 2100), region_id: 'test:b', label: 'Bronx', borough: 'BRONX' }] };
  const { container, rerender } = render(<Findings reply={decode({ ...reply, housing: [rates], rentals: [market] })} snapshot={null} />);
  expect(container.querySelector('.rent-figure tr:first-child td:last-child')?.textContent).toBe('25.50');
  expect(container.querySelector('.rent-figure')?.textContent).toContain('Historical context');
  market.rows[0].label = 'ZIP 11111';
  rerender(<Findings reply={decode({ ...reply, housing: [rates], rentals: [market] })} snapshot={null} />);
  expect(container.querySelector('.rent-figure')?.textContent).not.toContain('Historical context');
});

it('compares solo cost to a hypothetical two-bedroom split without changing the source values', () => {
  // Synthetic amounts exercise fractional shares and an exact 78% budget marker.
  const asking: RentalResult = { ...zori, query: { ...zori.query, metric: 'asking', budget: 1872, people: 2 },
    attribution: `StreetEasy · ${zori.attribution}`, rows: [2400, 3671].map((n, i) => ({ ...row('2025-01', null),
      bedrooms: i * 2, metrics: { asking: n, share: n / 2, share_gap: n / 2 - 1872 } })) };
  const { container } = render(<Findings reply={read(asking)} snapshot={null} />);
  const prices = () => Array.from(container.querySelectorAll('.rent-bars b'), el => el.textContent);
  expect(prices()).toEqual(['$2,400', '$3,671']);
  fireEvent.click(screen.getByRole('checkbox', { name: /Per person/ }));
  expect(prices()).toEqual(['$2,400', '$1,835.50']);
  expect(container.querySelector('.rent-bars em')?.getAttribute('style')).toContain('78%');
  expect(container.querySelector('.rent-details')?.textContent).toContain('$3,671');
});

it('projects only the public benchmarks and scenarios and never re-requests a commercial source', () => {
  const sent = vi.fn();
  vi.stubGlobal('fetch', sent);
  vi.stubGlobal('URL', { createObjectURL: vi.fn(), revokeObjectURL: vi.fn() });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  let data = '';
  vi.stubGlobal('Blob', class { constructor(parts: string[]) { data = parts.join(''); } });
  const split: RentalResult = { ...safmr, id: 'R3', observed_at: null, edition_sha256: null, attribution: 'User input',
    query: { ...safmr.query, budget: 2000, metric: 'split', rent: 3600 },
    rows: [{ ...row('scenario', null), label: 'Example', borough: null, metrics: {
      split: 1800, rent: 3600, budget: 2000, share: 1800, share_gap: -200, gap: 1600, annual_share: 21600, annual: 43200,
    } }] };
  const publicData = { ...safmr, id: 'R2' };
  const r = decode({ ...reply, rentals: [zori, { ...publicData, query: { ...safmr.query, lookup: 'not for export' } }, split] });
  render(<Findings reply={r} snapshot={null} />);
  expect(screen.getByText(/redistribution rights/)).toBeTruthy();
  fireEvent.click(screen.getByText('Download aggregates (JSON)'));
  expect(JSON.parse(data).rentals).toEqual([publicData, split]);
  expect(JSON.parse(data).excluded_sources).toEqual([zori.attribution]);
  expect(data).not.toContain('2456.56');
  expect(sent).not.toHaveBeenCalled();
  split.rows[0].metrics.split = 1900;
  expect(() => read(split)).toThrow();
});
