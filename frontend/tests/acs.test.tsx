// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { setLanguage } from '../src/i18n';
import type { ProfileResult, ProfileRow } from '../src/api/acs';
import { decode, type Evidence } from '../src/api/assistant';
import { Graphic, Grid, scope } from '../src/pages/AnalyticalViews';
import { Findings } from '../src/pages/Findings';
import { compact, exact } from '../src/pages/numbers';

const response = {
  status: 'success', answer: 'Example', parent: null, references: [], evidence: [], views: [],
  execution: { run_id: 'r', attempts: [], timeline: [], basis: {}, recovery: [], objectives: [], unanswered: [], completed: [],
    db_ms: 0, model_ms: 0, elapsed_ms: 1, verification_ms: 0, model: 'test', policy: 'observe' },
};
const place = (borough: string, metrics: ProfileRow['metrics']) => ({ borough, label: borough, geography: 'County / borough', metrics });
const result: ProfileResult = {
  id: 'A1', edition_sha256: 'c'.repeat(64), notes: ['Synthetic demonstration'],
  query: { start: '2025-01-01', end_inclusive: '2025-10-31', scale: 1000, denominator: 'population', boroughs: ['BRONX', 'BROOKLYN', 'QUEENS'],
    metrics: [], districts: [], categories: [], agencies: [], exclude: [], citywide: false, associate: null, exposure: null },
  definitions: { population: { label: 'Residents', source: 'B01003_001', unit: 'people', universe: 'Total population' } },
  rows: [place('BRONX', { population: 1000, population_moe: 16, count: 30, raw_rank: 2, rate_rank: 1, rate: 30 }),
    place('BROOKLYN', { population: 4000, population_moe: null, count: 40, raw_rank: 1, rate_rank: 3, rate: 10 }),
    place('QUEENS', { population: 1000, population_moe: 2, count: 20, raw_rank: 3, rate_rank: 2, rate: 20 })],
};
const read = (p: ProfileResult = result) => decode({ ...response, profiles: [p] });
const percent = { label: 'Owner', unit: '%', source: 'B25003', universe: 'Occupied housing units' };
const tenure = {
  owner_share: 40, owner_share_moe: 2, owner_share_num: 80, owner_share_base: 200,
  renter_share: 60, renter_share_moe: 2, renter_share_num: 120, renter_share_base: 200,
};
afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); });

it('rejects wrong dataset identity, mismatched ranks, duplicates, unsafe denominators and normalized reported districts', () => {
  expect(read().profiles).toEqual([result]);
  expect(decode({ ...response, status: 'unsupported', profiles: [result] }).profiles).toEqual([]);
  expect(() => decode({ ...response, profiles: [result, result] })).toThrow();
  for (const change of [{ edition_sha256: 'no' }, { id: 'W1' }, { rows: result.rows.slice(1) }, { rows: [...result.rows, result.rows[0]] }])
    expect(() => read({ ...result, ...change })).toThrow();
  for (const change of [{ districts: [204] }, { scale: 0 }, { denominator: 'income' }, { end_inclusive: '2025-11-01' }])
    expect(() => read({ ...result, query: { ...result.query, ...change } })).toThrow();
  const patches: ProfileRow['metrics'][] = [{ count: -2 }, { rate: Infinity }, { rate: 31 }, { population: 0 }, { population_moe: -1 }, { raw_rank: 1 }, { rate_rank: 4 }];
  for (const patch of patches)
    expect(() => read({ ...result, rows: [place('BRONX', { ...result.rows[0].metrics, ...patch }), ...result.rows.slice(1)] })).toThrow();
});

it('rechecks matched windows, bases, deltas and rank changes, and shows a bilingual increase table', () => {
  const earlier = { ...result, query: { ...result.query, end_inclusive: '2025-01-31' } };
  const later = { ...result, id: 'A2', baseline_id: 'A1', query: { ...result.query, start: '2025-02-01', end_inclusive: '2025-02-28' },
    rows: result.rows.map((r, i) => {
      const d = [4, 8, -2][i], delta = d * 1000 / r.metrics.population!;
      return place(r.label, { ...r.metrics, count: r.metrics.count! + d, rate: r.metrics.rate! + delta,
        raw_delta: d, rate_delta: delta, change_pct: 100 * d / r.metrics.count!, raw_rank_move: 0, rate_rank_move: 0,
        raw_delta_rank: [2, 1, 3][i], rate_delta_rank: i + 1 });
    }) };
  const paired = (p: ProfileResult) => decode({ ...response, profiles: [p, earlier] });
  const patches: ProfileRow['metrics'][] = [{ raw_delta: 11 }, { rate_rank_move: 3 }, { rate_delta: 1 }, { rate_delta_rank: 2 }, { change_pct: 4 }];
  for (const patch of patches)
    expect(() => paired({ ...later, rows: [place('BRONX', { ...later.rows[0].metrics, ...patch }), ...later.rows.slice(1)] })).toThrow();
  expect(() => paired({ ...later, query: { ...later.query, start: '2025-02-02' } })).toThrow();
  const reply = paired(later);
  const { rerender } = render(<Findings reply={reply} snapshot={null} />);
  expect(screen.getByRole('table', { name: 'Change in requests vs change in rate' }).textContent).toContain('2 → 1');
  setLanguage('zh-CN');
  rerender(<Findings reply={reply} language="zh-CN" snapshot={null} />);
  expect(screen.getByRole('table', { name: '请求量与标准化数值的变化' }).textContent).toContain('布朗克斯');
});

it('shows a normalized ranking with explicit uncertainty and no borough geometry', () => {
  vi.stubGlobal('fetch', vi.fn());
  const { rerender } = render(<Findings reply={read()} snapshot={null} />);
  expect(screen.getByRole('table', { name: 'Raw vs normalized' }).textContent).toContain('2 → 1');
  expect(document.querySelector('.acs-details')?.textContent).toContain('1,000 ± 16');
  expect(document.querySelector('.acs-details')?.textContent).toContain('4,000 *');
  expect(document.querySelector('.acs-details')?.textContent).toContain('not exact headcounts');
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.queryByLabelText('Borough map')).toBeNull();
  rerender(<Findings reply={{ ...read(), hide_study_charts: true }} snapshot={null} />);
  expect(document.querySelector('.acs-views figure')).toBeNull();
  expect(document.querySelector('.acs-details')).toBeTruthy();
});

it('distinguishes CDTA composition from historical county rent, preserves ratio inputs and hides the map', () => {
  const local: ProfileResult = { ...result,
    query: { ...result.query, metrics: ['tenure', 'rent'], boroughs: ['BRONX'], denominator: null, districts: [204] },
    definitions: { owner_share: percent, renter_share: { ...percent, label: 'Renter' },
      rent: { label: 'Historical rent', source: 'B25064', unit: 'USD/month', universe: 'Cash rent' } },
    rows: [{ borough: null, label: 'CDTA context', geography: 'Approximate', metrics: tenure }, place('BRONX', { rent: 1500, rent_moe: 12 })],
  };
  setLanguage('zh-CN');
  render(<Findings language="zh-CN" reply={{ ...read(local), answer: '住房概况' }} snapshot={null} />);
  expect(document.querySelectorAll('.acs-composition .ai-stack i')).toHaveLength(2);
  expect(screen.queryByRole('checkbox')).toBeNull();
  const text = document.querySelector('.acs-details')?.textContent;
  expect(text).toContain('县级中位数不代表当地');
  expect(text).toContain('1,500 ± 12');
  expect(text).toContain('80 / 200');
  expect(text).toContain('布朗克斯');
  expect(text).toContain('不是当前挂牌价');
  const tampered = structuredClone(local);
  tampered.rows[0].metrics.owner_share = 30;
  expect(() => read(tampered)).toThrow();
});

const mixed: ProfileResult = {
  ...result, query: { ...result.query, metrics: ['tenure', 'rent'], denominator: null },
  definitions: { owner_share: percent, renter_share: { ...percent, label: 'Renter' },
    rent: { label: 'Historical rent', source: 'B25064', unit: 'USD/month', universe: 'Cash rent' } },
  rows: result.rows.map((r, i) => place(r.borough!, { ...tenure, rent: 1500 + i * 200, rent_moe: 12 })),
};

it('keeps exact evidence available and treats an empty primary selection differently from legacy fallback', () => {
  const reply = { ...read(mixed), details: 'Method\nTest scope', answer: 'Compare rent [ A1.1.renter_share ]%' };
  const { rerender } = render(<Findings question="Compare rent" reply={reply} snapshot={null} />);
  expect(document.querySelector('.acs-measure')?.textContent).toContain('1,500');
  expect(document.querySelector('.ai-answer')?.textContent).not.toContain('A1');
  expect(document.querySelector('.ai-scope:not([open]) p')?.textContent).toContain('Method\nTest scope');
  rerender(<Findings question="Compare rent" reply={{ ...reply, visuals: [] }} snapshot={null} />);
  expect(document.querySelector('.acs-views > figure')).toBeNull();
  expect(document.querySelector('.acs-measure')).toBeNull();
  expect(document.querySelector('.ai-inspector:not([open]) .acs-details')).toBeTruthy();
  expect(document.querySelector('.acs-details')?.textContent).toContain('1,500 ± 12');
  rerender(<Findings question="Compare rent" reply={{ ...reply, visuals: ['A9'] }} snapshot={null} />);
  expect(document.querySelector('.acs-views > figure')).toBeNull();
  expect(() => decode({ ...reply, visuals: ['A1', 1] })).toThrow();
  expect(() => decode({ ...reply, details: {} })).toThrow();
});

it('lets a keyboard or touch user compare exact values and never stacks incompatible row denominators', () => {
  const view = (p: ProfileResult) => <Findings question="Compare renter shares" reply={{ ...read(p), visuals: ['A1'] }} snapshot={null} />;
  const { rerender } = render(view(mixed));
  const buttons = screen.getAllByRole('button', { name: 'Renter · 60% (120 / 200)' });
  fireEvent.focus(buttons[1]);
  expect(document.querySelector('output')?.textContent).toContain('120 / 200');
  fireEvent.click(screen.getByRole('button', { name: 'Renter' }));
  expect(document.querySelectorAll('.acs-exact p')).toHaveLength(3);
  for (const patch of [{ renter_share_num: 60, renter_share_base: 100 }, { renter_share_num: 100, renter_share: 50 }]) {
    const p = structuredClone(mixed);
    Object.assign(p.rows[1].metrics, patch);
    rerender(view(p));
    expect(document.querySelector('.acs-composition')).toBeNull();
  }
});

it('rounds chart labels only, preserving tiny shares, meaningful differences and original values', () => {
  expect(compact(14.8957)).toBe('15');
  expect(compact(62.69)).toBe('63');
  expect(compact(.46633)).toBe('0.5');
  expect(compact(.0000072)).not.toBe('0');
  expect(compact(99.99997)).not.toBe('100');
  expect(compact(14.91, [14.92])).not.toBe(compact(14.92, [14.91]));
  expect(exact(62.69121813031161)).toBe('62.69121813031161');
});

it('plots one point per borough, not one point per exposure day', () => {
  const p: ProfileResult = { ...result, query: { ...result.query, associate: 'older_share', categories: ['HEAT/HOT WATER'],
    exposure: { variable: 'TAVG', below: 10, at_least: null, method: 'grid', stations: [] } },
    definitions: { ...result.definitions, older_share: { ...percent, label: 'Built before 1960' } },
    rows: result.rows.map((r, i) => ({ ...r, metrics: { ...r.metrics, weather_days: 304, selected_days: 10, weather_mean: 3,
      older_share: r.metrics.rate, older_share_moe: 2, older_share_num: r.metrics.rate, older_share_base: 100,
      rate_per_day: r.metrics.rate! / 10 } })),
  };
  p.rows.push({ label: 'Across boroughs', geography: 'Distinct boroughs', borough: null, metrics: { n: 3, pearson: 1, spearman: 1 } });
  render(<Findings reply={read(p)} snapshot={null} />);
  expect(screen.getByRole('img', { name: /Normalized \/ selected day/ }).querySelectorAll('circle')).toHaveLength(3);
  expect(document.querySelector('figure')?.textContent).toContain('Heat and hot water');
  expect(p.query.categories).toEqual(['HEAT/HOT WATER']);
  expect(document.querySelector('figure')?.textContent).toContain('n=3');
  expect(document.querySelector('figure')?.textContent).toContain('NOAA county gridded estimate');
  p.rows.at(-1)!.metrics.n = 304;
  expect(() => read(p)).toThrow();
  p.rows.at(-1)!.metrics.n = 3;
  p.rows[1].metrics.selected_days = 305;
  expect(() => read(p)).toThrow();
});

it('formats reported codes as actual borough and community district ordinals in scope, tables and charts', () => {
  const e = { id: 'E1', coverage: 'complete', query: { ...result.query, boroughs: ['BRONX'], districts: [204], group_by: ['district'] },
    rows: [{ labels: ['204'], count: 30 }] } as unknown as Evidence;
  expect(scope(e, true)).toContain('Bronx Community District 4');
  expect(scope(e, true)).not.toContain('204');
  const { rerender } = render(<Graphic e={e} view={{ kind: 'bar', metric: 'count', source: e.id }} />);
  expect(screen.getByText('Bronx Community District 4')).toBeTruthy();
  setLanguage('zh-CN');
  expect(scope(e, true, true)).toContain('布朗克斯 · 社区辖区 4');
  rerender(<><Grid e={e} zh /><Graphic e={e} zh view={{ kind: 'bar', metric: 'count', source: e.id }} /></>);
  expect(screen.getAllByText('布朗克斯 · 社区辖区 4')).toHaveLength(2);
});
