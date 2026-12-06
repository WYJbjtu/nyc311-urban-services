import { describe, expect, it } from 'vitest';
import { labelPositions, supportedFilters, tractZoom } from '../src/analysis/neighborhood';
import { windowFor } from '../src/analysis/dates';
import { href, type Scope } from '../src/analysis/scope';
const v: Scope = {
  from: '2025-10-01',
  through: '2025-10-31',
  borough: 'BROOKLYN',
  district: '302',
  category_label: '',
  agency_code: '',
  status: '',
  channel: '',
};
describe('neighborhood review', () => {
  it.each([
    ['2025-10-15', '2025-10-15', '2025-10-16'],
    ['2025-10-10', '2025-10-16', '2025-10-17'],
    ['2025-10-10', '2025-10-20', '2025-10-21'],
    ['2025-09-20', '2025-10-10', '2025-10-11'],
    ['2025-03-12', '2025-06-18', '2025-06-19'],
    ['2025-01-01', '2025-10-31', '2025-11-01'],
  ])('uses the exact applied interval %s through %s', (from, through, end) => {
    const scope = { ...v, from, through };
    expect(supportedFilters(scope)).toBe(true);
    expect(windowFor(scope)).toEqual({ start: from, end });
  });
  it('preserves the approved district and all-problems restrictions', () => {
    for (const change of [{ category_label: 'Noise' }, { status: 'Closed' }, { district: '' }])
      expect(supportedFilters({ ...v, ...change })).toBe(false);
  });
  it('keeps selected labels first and separated as screen space changes', () => {
    const pts = [
      { x: 4, y: 3 },
      { x: 14, y: 1 },
      { x: 5, y: 37 },
    ];
    expect(labelPositions(pts)).toEqual([pts[0], pts[2]]);
  });
  it('does not flicker near the tract context threshold', () => {
    expect(
      [15.75, 16, 15.75, 15, 14.75].reduce<boolean[]>(
        (a, z) => [...a, tractZoom(z, a.at(-1) ?? false)],
        [],
      ),
    ).toEqual([false, true, true, true, false]);
  });
  it('carries the exact date and district, no area on the district record link', () => {
    expect(href('detailed-search', v)).toBe(
      '#/detailed-search?from=2025-10-01&through=2025-10-31&borough=BROOKLYN&district=302',
    );
  });
});
