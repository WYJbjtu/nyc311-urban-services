// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { decode } from '../src/api/assistant';
import type { HousingResult, HousingRow } from '../src/api/housing';
import { Findings } from '../src/pages/Findings';
import { setLanguage } from '../src/i18n';

const reply = {
  status: 'success', answer: 'Comparison', parent: null, references: [], evidence: [], views: [], visuals: ['H1'],
  study_references: ['H1.1.per_1000_units'],
  execution: { run_id: 'test-run', attempts: [], timeline: [], basis: {}, recovery: [], objectives: [], unanswered: [], completed: [],
    db_ms: 0, model_ms: 0, elapsed_ms: 1, verification_ms: 0, model: 'test', policy: 'observe' },
};
const row = (borough: string, n: number): HousingRow => ({ label: borough, borough, district: null, group: null,
  metrics: { violations: n, buildings: 4, matched_violations: n - 1, matched_buildings: 3, covered: 10,
    per_100_buildings: (n - 1) * 10, affected_pct: 30, housing_units: 3000, per_1000_units: n / 3,
    requests: n * 2, requests_per_1000_units: n * 2 / 3 } });
const result: HousingResult = {
  id: 'H1', edition_sha256: 'b'.repeat(64), observed_at: '2026-02-11T18:12:12Z', notes: ['Synthetic data only.'],
  query: { start: '2025-01-01', end_inclusive: '2025-10-31', boroughs: ['QUEENS', 'BRONX'], districts: [], group_by: ['borough'],
    classes: ['C'], categories: ['HEAT AND HOT WATER'], conditions: [], orders: [], status: null, notice: null,
    compare_311: ['HEAT/HOT WATER'], associate: null, top: null },
  rows: [row('BRONX', 20), row('QUEENS', 10)],
};
const read = (p = result) => decode({ ...reply, housing: [p] });
afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it('checks the issue window, district compatibility, counts and matched numerators before display or export', () => {
  expect(read().housing).toEqual([result]);
  expect(decode({ ...reply, housing: [result], status: 'unsupported' }).housing).toEqual([]);
  expect(() => decode({ ...reply, housing: [result, result] })).toThrow();
  expect(() => decode({ ...reply, housing: [{ ...result, rows: [{ ...result.rows[0], buildingid: 111 }] }] })).toThrow();
  for (const change of [{ id: 'A1' }, { observed_at: 'invalid' }, { edition_sha256: 'unknown' }, { rows: [result.rows[0], result.rows[0]] }])
    expect(() => read({ ...result, ...change })).toThrow();
  for (const change of [{ classes: ['D'] }, { end_inclusive: '2025-11-01' }, { districts: [204] }, { group_by: ['buildingid'] }])
    expect(() => read({ ...result, query: { ...result.query, ...change } })).toThrow();
  const patches: HousingRow['metrics'][] = [{ violations: -1 }, { buildings: 21 }, { matched_buildings: 5 }, { covered: 0 },
    { per_100_buildings: 200 }, { affected_pct: 40 }, { requests: 5 }, { housing_units: 0 }, { per_1000_units: Infinity }, { buildingid: 111 }];
  for (const patch of patches) {
    const p = structuredClone(result);
    Object.assign(p.rows[0].metrics, patch);
    expect(() => read(p)).toThrow();
  }
});

it('compares 311 and HPD on one scale, selects only the requested inventory and keeps exact values folded', () => {
  const paired = read({ ...result, query: { ...result.query, request_agencies: ['HPD'] } });
  const { container, rerender } = render(<Findings reply={paired} snapshot={null} />);
  expect(container.querySelector('.hpd-figure')?.textContent).toContain('311 agencies: HPD');
  expect(container.querySelectorAll('figure')).toHaveLength(1);
  expect(container.querySelector('.hpd-figure')?.textContent).toContain('HEAT AND HOT WATER');
  const widths = () => Array.from(container.querySelectorAll<HTMLElement>('.hpd-bars i'), n => n.style.width);
  expect(widths()).toEqual(['50%', '100%', '25%', '50%']);
  expect(screen.queryByLabelText('HPD measure')).toBeNull();
  rerender(<Findings reply={paired} snapshot={null} question="per 100 buildings" />);
  expect(widths()).toHaveLength(2);
  expect(container.querySelector('.hpd-bars b')?.textContent).toBe('190');
  expect(container.querySelector('.hpd-figure')?.textContent).toContain('not historical stock');
  rerender(<Findings reply={paired} snapshot={null} question="share of buildings" />);
  expect(widths()).toEqual(['30%', '30%']);
  const data = container.querySelector('.hpd-details:not([open])');
  expect(data?.textContent).toContain('including reissues');
  expect(data?.textContent).toContain('Status as collected');
  expect(data?.querySelector('mark')?.textContent).toBe(String(20 / 3));
  rerender(<Findings reply={{ ...read(), visuals: [], answer: 'No valid citation [ H1.1.violations ]' }} snapshot={null} />);
  expect(container.querySelector('figure')).toBeNull();
  expect(container.querySelector('.ai-answer')?.textContent).not.toContain('H1');
  rerender(<Findings reply={{ ...read(), hide_study_charts: true }} snapshot={null} />);
  expect(container.querySelector('figure')).toBeNull();
  expect(container.querySelector('.hpd-details')).toBeTruthy();
});

it('keeps HPD selections, order references and method dates when switching the language', () => {
  const notes = ['Union of selected dictionary orders (no double counting): heat: 123, 456. Official categories: HEAT AND HOT WATER',
    'Issuance after 2025-10-31 is provisional; latest observed notice date 2025-11-02. Do not compare a partial month to a full prior month.'];
  const parsed = read({ ...result, notes });
  const { container, rerender } = render(<Findings language="en" reply={parsed} snapshot={null} />);
  expect(screen.queryByLabelText('HPD measure')).toBeNull();
  setLanguage('zh-CN');
  rerender(<Findings language="zh-CN" reply={parsed} snapshot={null} />);
  expect(container.querySelector('.hpd-figure select')).toBeNull();
  const text = container.querySelector('.hpd-details')?.textContent;
  expect(text).toContain('合并去重');
  expect(text).toContain('123, 456');
  expect(text).toContain('2025年10月31日');
  expect(text).not.toContain('Issuance after');
  expect(parsed.housing?.[0].notes).toEqual(notes);
});

it('labels class I separately, preserves missing district rates and keeps the table when no chart is useful', () => {
  const p: HousingResult = { ...result,
    query: { ...result.query, classes: [], categories: [], compare_311: [], group_by: ['class'], boroughs: ['BRONX'], districts: [204] },
    rows: ['C', 'I'].map((group, i) => ({ group, label: group, borough: 'BRONX', district: 204, metrics: {
      violations: i ? 1 : 9, buildings: 1, base: 10, share_pct: i ? 10 : 90, covered: null, matched_violations: 0, matched_buildings: 0,
      affected_pct: null, per_100_buildings: null, per_1000_units: null,
    } })),
  };
  setLanguage('zh-CN');
  const { container, rerender } = render(<Findings language="zh-CN" reply={{ ...read(p), answer: '等级构成' }} snapshot={null} />);
  const bars = container.querySelector('.hpd-bars');
  expect(bars?.textContent).toContain('布朗克斯 · 社区辖区 4');
  expect(bars?.textContent).toContain('告知性命令或通知');
  expect(bars?.textContent).toContain('10%');
  expect(container.querySelector('.hpd-details td:last-child')?.textContent).toBe('—');
  rerender(<Findings reply={read({ ...p, rows: p.rows.slice(0, 1) })} snapshot={null} />);
  expect(container.querySelector('figure')).toBeNull();
  expect(container.querySelector('.hpd-details table')).toBeTruthy();
});

it('switches between selected topics without stacking repeated views or treating a monthly zero as missing', () => {
  const monthly: HousingResult = { ...result, id: 'H2',
    query: { ...result.query, start: '2025-09-01', group_by: ['month'], compare_311: [], boroughs: [], categories: [], conditions: ['heat_hot_water'] },
    rows: ['2025-09', '2025-10'].map((group, i) => ({ label: `NYC · ${group}`, group, borough: null, district: null,
      metrics: { violations: i, buildings: i, covered: 20, matched_violations: i, matched_buildings: i,
        base: 1, share_pct: i * 100, affected_pct: i * 5, per_100_buildings: i * 5 } })),
  };
  const { rerender } = render(<Findings reply={decode({ ...reply, housing: [result, monthly], visuals: ['H2', 'H1'] })} snapshot={null} />);
  expect(document.querySelectorAll('.hpd-figure')).toHaveLength(1);
  expect(document.querySelector('.hpd-figure figcaption')?.textContent).toContain('Order group: Heat & hot water');
  expect(document.querySelector('.hpd-bars b')?.textContent).toBe('0');
  expect(screen.queryByLabelText('Housing analysis')).toBeNull();
  rerender(<Findings reply={decode({ ...reply, housing: [result, monthly], visuals: ['H1'] })} snapshot={null} />);
  expect(document.querySelector('.hpd-figure figcaption')?.textContent).toContain('HEAT AND HOT WATER');
  monthly.rows[0].metrics.share_pct = 100;
  expect(() => read(monthly)).toThrow();
});

it('uses just the borough pairs for associations and retains population denominators and rank identities', () => {
  const p: HousingResult = { ...result,
    query: { ...result.query, boroughs: [], associate: 'older_share' },
    rows: ['BRONX', 'QUEENS', 'BROOKLYN'].map((b, i) => {
      const record = row(b, 30 - 10 * i);
      Object.assign(record.metrics, { population: 1000, per_1000_people: record.metrics.violations,
        requests_per_1000_people: record.metrics.requests, raw_rank: i + 1, rate_rank: i + 1, pre_1960_pct: 60 - 10 * i });
      return record;
    }),
  };
  p.rows.push({ label: 'Across boroughs', borough: null, district: null, group: null, metrics: { n: 3, pearson: 1, spearman: 1 } });
  const { rerender } = render(<Findings reply={read(p)} snapshot={null} />);
  expect(screen.getByRole('img', { name: /Housing built before 1960/ }).querySelectorAll('circle')).toHaveLength(3);
  rerender(<Findings reply={{ ...read(p), artifact_kind: 'table' }} snapshot={null} />);
  expect(screen.queryByRole('img')).toBeNull();
  expect(document.querySelector('.hpd-figure table')?.textContent).toContain('Housing built before 1960');
  p.rows[0].metrics.rate_rank = 2;
  expect(() => read(p)).toThrow();
  p.rows[0].metrics.rate_rank = 1;
  p.rows[3].metrics.n = 4;
  expect(() => read(p)).toThrow();
});

it('downloads returned aggregates only, without a new request or conversation metadata', () => {
  const post = vi.fn(), create = vi.fn();
  vi.stubGlobal('fetch', post);
  vi.stubGlobal('URL', { createObjectURL: create, revokeObjectURL: vi.fn() });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  let data = '';
  vi.stubGlobal('Blob', class { constructor(parts: string[]) { data = parts.join(''); } });
  render(<Findings reply={read()} snapshot={null} />);
  fireEvent.click(screen.getByText('Download aggregates (JSON)'));
  expect(create).toHaveBeenCalledTimes(1);
  expect(JSON.parse(data)).toEqual({ evidence: [], profiles: [], studies: [], calculations: [], housing: [result] });
  expect(post).not.toHaveBeenCalled();
});

it('grounds renter-based scatter axes and verifies signed residuals and rates', () => {
  const p: HousingResult = {
    ...result, survey: 'acs1_2025', survey_sha256: 'a'.repeat(64),
    query: { ...result.query, boroughs: [], associate: 'age_pre1940', denominator: 'renter_occupied' },
    rows: ['BRONX', 'BROOKLYN', 'QUEENS'].map((borough, i) => {
      const r = row(borough, [10, 15, 50][i]);
      Object.assign(r.metrics, { acs_pct: (i+1)*20, renter_occupied: 1000,
        per_1000_renter: r.metrics.violations, residual: [5,-10,5][i], residual_rank: [1,3,1][i] });
      return r;
    }),
  };
  p.rows.push({ label: 'Across boroughs', borough: null, district: null, group: null, metrics: { n: 3, pearson: .91766, spearman: 1 } });
  render(<Findings reply={read(p)} snapshot={null} />);
  expect(screen.getByRole('img', { name: /Built through 1939.*renter-occupied/ }).querySelectorAll('circle')).toHaveLength(3);
  p.rows[1].metrics.residual = -9;
  expect(() => read(p)).toThrow();
  p.rows[1].metrics.residual = -10;
  p.rows[0].metrics.per_1000_renter = 20;
  expect(() => read(p)).toThrow();
});

it('keeps CDTA context separate from district denominators and renders Chinese comparison rows', () => {
  const p: HousingResult = {
    ...result, survey: 'acs5_2024', survey_sha256: 'a'.repeat(64),
    query: { ...result.query, boroughs: [], group_by: ['district'], context_metric: 'older_share', compare_311: [] },
    rows: [201,202,203].map((district, i) => ({ label: 'CD ' + (i+1), district, borough: 'BRONX', group: null,
      context_label: 'BX0' + (i+1) + ' Test',
      metrics: { violations: 10 + 10*i, buildings: 3, matched_violations: 10 + 10*i,
        matched_buildings: 3, covered: 100, per_100_buildings: 10 + 10*i, context_pct: 20 + 20*i,
        residual: 0, residual_rank: 1 } })),
  };
  p.rows.push({ label: 'Across districts', borough: null, district: null, group: null, metrics: { n: 3, pearson: 1, spearman: 1 } });
  render(<Findings language="zh-CN" reply={read(p)} snapshot={null} />);
  const visible = document.querySelector('.hpd-figure');
  expect(visible?.textContent).toContain('1960 年前建成');
  expect(visible?.textContent).toContain('边界不同');
  expect(visible?.querySelectorAll('tbody tr')).toHaveLength(3);
  p.query.denominator = 'renter_occupied';
  expect(() => read(p)).toThrow();
});
