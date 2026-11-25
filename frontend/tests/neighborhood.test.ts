import { describe, expect, it } from 'vitest';
import { labelPositions, supportedMonth, tractZoom } from '../src/analysis/neighborhood';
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
  it('admits just one verified whole district month, all categories', () => {
    expect(supportedMonth(v, [v.from])).toBe(true);
    for (const change of [
      { category_label: 'Noise' },
      { from: '2025-09-30' },
      { through: '2025-11-01' },
      { status: 'Closed' },
      { district: '' },
    ])
      expect(supportedMonth({ ...v, ...change }, [v.from])).toBe(false);
    expect(supportedMonth(v, [])).toBe(false);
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
