import type { Candidate, Comparison, Criteria, Offer } from '../api/areaComparison';
import type { TransitEvidence } from '../api/assistant';
import type { CompareRequest } from '../api/transit';
import { districtCodes } from './scope';

export const noiseShare = (r: Candidate) => r.noise == null || !r.requests ? null : r.noise * 100 / r.requests;
export const priority = {
  time: 'Shorter median commute', transfers: 'Fewer transfers', budget: 'Lower rent', noise: 'Lower district noise share',
  heat: 'Fewer district heat notices per 100 buildings', maintenance: 'Fewer district violations per 100 buildings',
};
const price = (o: Offer, c: Criteria) => c.budget_basis === 'household' ? o.asking : o.share;
const sorted = (n: number | null) => n ?? Infinity;

// Group by hard constraints first. Missing comparison metrics are not zeros
// and never eliminate an otherwise qualifying anchor. The tie-break is time.
export function compareCandidates(data: Comparison, order: string) {
  const c = data.criteria;
  return data.rows.map(row => {
    const offers = [...row.offers].sort((a, b) => sorted(price(a, c)) - sorted(price(b, c)));
    const least = offers[0];
    const cost = least ? price(least, c) : null;
    const budget = !c.rent || c.budget == null || c.soft_budget || offers.some(o => o.status === 'within');
    const travel = row.median != null && (row.within || c.soft_commute);
    const meets = budget && travel;
    const by = order === 'budget' ? cost : order === 'noise' ? noiseShare(row) :
      order === 'transfers' || order === 'heat' || order === 'maintenance' ? row[order] : row.median;
    return { row, meets, travel, cost, by };
  }).sort((a, b) => Number(b.meets) - Number(a.meets) || Number(b.travel) - Number(a.travel) ||
    // No affordable result: compare the smallest known gap first, under the same commute limit.
    (!a.meets && a.travel ? sorted(a.cost) - sorted(b.cost) : 0) ||
    Number(a.row.median == null) - Number(b.row.median == null) ||
    (!a.travel ? sorted(a.row.max) - sorted(b.row.max) : 0) || sorted(a.by) - sorted(b.by) ||
    sorted(a.row.median) - sorted(b.row.median));
}

export function districtLink(data: Comparison, r: Candidate, kind: 'noise' | 'heat' | 'maintenance') {
  const { start: from, end: through } = data;
  const { borough, district } = r.origin;
  if (!borough || !district || !districtCodes(borough).includes(String(district)) || !from || !through) return null;
  const params = new URLSearchParams({ borough, district: String(district), from, through });
  if (kind === 'noise') {
    params.set('metric', 'requests');
    params.set('category_label', 'Noise - Residential');
  } else {
    params.set('metric', 'per_100_buildings');
    if (kind === 'heat') params.set('category', 'HEAT AND HOT WATER');
  }
  return `#/quick-analysis?view=region&${params}`;
}

// Copy only public routing selectors, never a filtered list of affordable
// options. For an explicit origin comparison use the resolved timetable IDs.
export function timetable(card: TransitEvidence, data: Comparison): CompareRequest {
  const { modes, preference, max_transfers, walk_m, typical, time, limit_min, borough, origins, origin,
    districts, add_origins, remove_origins } = card.query;
  const fixed = origins?.length || origin || districts?.length || add_origins?.length || remove_origins?.length || data.criteria.soft_commute;
  return {
    destination: data.destination.id, date: card.date, time, modes, preference, max_transfers, walk_m,
    typical: typical ?? !card.query.date, limit_min,
    ...(fixed ? { origins: data.rows.map(r => r.origin.id) } : borough ? { borough } : {}),
  };
}
export function quickLink(body: CompareRequest) {
  const { origins, ...selectors } = body;
  const params = new URLSearchParams({ metric: 'transit' });
  for (const [key, value] of Object.entries(selectors)) if (value != null && String(value)) params.set(key, String(value));
  for (const origin of origins ?? []) params.append('origin', origin);
  return `#/quick-analysis?${params}`;
}

// One same-tab navigation, not browser history state or persistent storage.
// Never retain offers, cost comparisons, or market-dependent selections here.
export interface QuickSetup {
  hash: string; criteria: Criteria; edition: string; start: string | null; end: string | null;
  anchors: { id: string; area: string }[];
}
let pending: QuickSetup | null = null;
export function prepareQuick(hash: string, data: Comparison, edition: string) {
  const setup = { hash, criteria: data.criteria, edition, start: data.start, end: data.end,
    anchors: data.rows.map(r => ({ id: r.origin.id, area: r.area })) };
  pending = setup;
  // Expire if navigation was interrupted. The destination clears on mount.
  window.setTimeout(() => clearQuick(setup), 30000);
}
export function quickSetup() {
  return pending?.hash === location.hash ? pending : null;
}
export function clearQuick(setup: QuickSetup | null) {
  if (pending === setup) pending = null;
}
