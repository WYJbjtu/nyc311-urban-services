// @vitest-environment jsdom
import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { HousingResult } from '../src/api/housing';
import type { StudyResult } from '../src/api/weather';
import { alignedPeriods, PeriodComparison } from '../src/pages/PeriodComparison';

const weather = (day: string, mean: number): StudyResult => ({
  id: 'W' + day, query: { operation: 'summary', variable: 'TAVG', grain: 'day', start: day, end_inclusive: day, categories: [] },
  rows: [{ label: 'QUEENS', series: 0, lag: null, metrics: { daily_n: 1, daily_mean: mean } }],
  series: [{ label: 'QUEENS · station', method: 'proxy', members: [{ id: day, distance_km: null }], points: [] }],
  stations: [], notes: [],
});
const housing = (day: string, violations: number): HousingResult => ({
  id: 'H' + day, query: { start: day, end_inclusive: day, boroughs: ['QUEENS'], districts: [], group_by: [],
    classes: [], categories: [], orders: [], conditions: [], status: null, notice: null, compare_311: [], associate: null, top: null },
  rows: [{ label: 'QUEENS', borough: 'QUEENS', district: null, group: null, metrics: { violations } }],
  edition_sha256: 'a'.repeat(64), observed_at: '2026-04-01', notes: [],
});
const first = '2025-03-01', last = '2025-05-01';
const wx = [weather(last, 11.5), weather(first, -1.25)];
const hpd = [housing(first, 2), housing(last, 0)];

it('aligns complete periods by date, retains zero, labels proxies, and never supplies an absent 311 column', () => {
  const rows = alignedPeriods(wx, hpd)!;
  expect(rows.map(r => [r.from, r.mean, r.violations])).toEqual([[first, -1.25, 2], [last, 11.5, 0]]);
  const { container } = render(<PeriodComparison rows={rows} zh={false} />);
  expect(screen.getByText('Different stations across periods')).toBeTruthy();
  expect(container.querySelectorAll('th')).toHaveLength(3);
  expect(container.querySelector('tr:last-child td:last-child')?.textContent).toBe('0');
});

it('declines ambiguous, clipped, mismatched or missing comparisons', () => {
  for (const patch of [{ ...hpd[0], edition_sha256: 'b'.repeat(64) },
    ...[{ start: last }, { boroughs: ['BRONX'] }, { districts: [401] }, { classes: ['C'] },
      { conditions: ['mold'] }].map(query => ({ ...hpd[0], query: { ...hpd[0].query, ...query } }))])
    expect(alignedPeriods(wx, [patch, hpd[1]])).toBeUndefined();
  const incomplete = { ...wx[0], rows: [{ ...wx[0].rows[0], metrics: { daily_n: 0, daily_mean: null } }] };
  expect(alignedPeriods([incomplete, wx[1]], hpd)).toBeUndefined();
  expect(alignedPeriods([wx[1], wx[1]], hpd)).toBeUndefined();
  expect(alignedPeriods([wx[1], { ...wx[0], series: [{ ...wx[0].series[0], method: 'grid' }] }], hpd)).toBeUndefined();
});
