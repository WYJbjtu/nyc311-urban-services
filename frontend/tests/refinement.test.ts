import { expect, it } from 'vitest';
import { drawing, interior, placeLabel, type Area, type Box } from '../src/analysis/cartography';
import { buckets, preferredGrain } from '../src/analysis/timeSeries';
import { defaults } from '../src/analysis/scope';
import type { Snapshot } from '../src/api/snapshot';
const snapshot: Snapshot = {
  accepted: 20,
  coverage: null,
  edition: {
    verified: true,
    months: ['2025-01-01', '2025-02-01'],
    partial: ['2024-12-01'],
    version: 'test',
  },
};
const v = { ...defaults(snapshot), from: '2024-12-31', through: '2025-01-09' };
const row = (label: string, count: number) => ({ label, count, district: null, secondary: null });
it('keeps missing partial days unknown and zeroes only verified covered days', () => {
  const d = buckets([row('2025-01-02', 4)], 'daily', v, snapshot);
  expect(d).toHaveLength(10);
  expect(d.slice(0, 3).map((b) => [b.count, b.partial])).toEqual([
    [null, true],
    [0, false],
    [4, false],
  ]);
});
it('aligns Monday weeks before clipping to selected dates, including cross-year weeks', () => {
  const w = buckets([row('2024-12-30', 3)], 'weekly', v, snapshot);
  expect(w).toEqual([
    { start: '2024-12-30', from: '2024-12-31', through: '2025-01-05', count: 3, partial: true },
    { start: '2025-01-06', from: '2025-01-06', through: '2025-01-09', count: 0, partial: true },
  ]);
  expect(preferredGrain(v)).toBe('daily');
  expect(preferredGrain({ ...v, through: '2025-02-28' })).toBe('weekly');
});
it('distinguishes a clipped month from a complete zero month', () => {
  const s = buckets([], 'monthly', { ...v, from: '2025-01-05', through: '2025-02-28' }, snapshot);
  expect(s.map((r) => [r.count, r.partial])).toEqual([
    [0, true],
    [0, false],
  ]);
});
it('keeps district label points out of holes and inside the largest public polygon', () => {
  const f: Area = {
    type: 'Feature',
    properties: { borough: 'TEST', district: 1 },
    geometry: {
      type: 'MultiPolygon',
      coordinates: [
        [
          [
            [0, 0],
            [1, 0],
            [1, 1],
            [0, 1],
            [0, 0],
          ],
        ],
        [
          [
            [2, 2],
            [12, 2],
            [12, 12],
            [2, 12],
            [2, 2],
          ],
          [
            [4, 4],
            [10, 4],
            [10, 10],
            [4, 10],
            [4, 4],
          ],
        ],
      ],
    },
  };
  const [x, y] = interior(f);
  expect(y).toBe(7);
  expect((x > 2 && x < 4) || (x > 10 && x < 12)).toBe(true);
  const d = drawing([f], 360, 360);
  expect(d.project([2, 12])[1]).toBeLessThan(d.project([12, 2])[1]);
  expect(d.path(f)).not.toMatch(/NaN|Infinity/);
});
it('hides labels without room and never overlaps a reserved symbol', () => {
  const taken: Box[] = [{ x: 15, y: 15, w: 10, h: 10 }];
  const a = placeLabel(20, 20, 40, 14, 100, 60, taken, false);
  expect(a).not.toBeNull();
  expect(a!.x).toBeGreaterThan(25);
  expect(placeLabel(20, 20, 140, 14, 100, 60, taken, false)).toBeNull();
});
