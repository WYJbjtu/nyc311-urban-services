import { describe, expect, it } from 'vitest';
import {
  apiParams,
  defaults,
  districtCodes,
  fromLink,
  fullMonth,
  href,
  partial,
} from '../src/analysis/scope';
import { groupRows, page, stats } from '../src/api/atlas';
import { decodeSnapshot } from '../src/api/snapshot';

const edition = decodeSnapshot({
  source_key: 'nyc-open-data:erm2-nwe9',
  accepted_count: 42,
  min_created_at: '2024-12-31T22:00:00',
  max_created_at: '2025-02-28T23:10:42',
  coverage: {
    status: 'verified',
    complete_months: ['2025-01-01', '2025-02-01'],
    partial_months: ['2024-12-01'],
    version: 'test',
  },
});
describe('verified edition navigation', () => {
  it('defaults to the latest complete historical month and sends a half-open window', () => {
    const v = defaults(edition);
    expect(v.from).toBe('2025-02-01');
    expect(v.through).toBe('2025-02-28');
    expect(apiParams(v, edition)?.end).toBe('2025-03-01');
    expect(fullMonth(v.from, v, edition)).toBe(true);
    expect(fullMonth(v.from, { ...v, from: '2025-02-02' }, edition)).toBe(false);
    expect(partial({ ...v, from: '2024-12-31' }, edition)).toBe(true);
  });
  it('preserves exact category text in a cross-link and rejects a mismatched district', () => {
    const v = { ...defaults(edition), category_label: 'A & B + C', borough: 'BRONX', district: '201' };
    expect(fromLink(edition, href('detailed-search', v).split('?')[1])).toEqual(v);
    expect(apiParams({ ...v, borough: 'QUEENS' }, edition)).toBeNull();
    expect(districtCodes('STATEN ISLAND')).toEqual(['501', '502', '503']);
    expect(districtCodes('QUEENS')).not.toContain('481');
  });
  it('refuses impossible windows rather than querying data outside the edition', () => {
    expect(apiParams({ ...defaults(edition), through: '2025-03-02' }, edition)).toBeNull();
    expect(defaults({ accepted: 0, coverage: null }).from).toBe('');
  });
});
it('rejects incomplete grouped responses, malformed cursors and impossible totals', () => {
  expect(() => groupRows({ items: [{ count: 2 }] })).toThrow();
  expect(() => page({ items: [], next_cursor: 123 })).toThrow();
  expect(() =>
    stats({
      count: 2,
      closed: 1,
      eligible: 2,
      negative: 0,
      missing_close: 0,
      over_year: 0,
      other_status: 1,
      hours: 1,
      closed_percent: 50,
    }),
  ).toThrow();
});
