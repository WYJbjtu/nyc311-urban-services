import { validDay } from '../analysis/dates';
import { districtCodes } from '../analysis/scope';
import { MODES, type CommuteRow, type Place } from './transit';

// Delivered in the loopback response only. Never include this projection in
// downloads, prompts, follow-up requests, analytics, persistent storage or URLs.
export interface Criteria {
  rent: boolean; budget: number | null; bedrooms: number[]; people: number; solo: boolean;
  budget_basis: 'person' | 'household'; soft_budget: boolean; soft_commute: boolean;
  noise: boolean; heat: boolean; maintenance: boolean; heat_requests: boolean;
  order: 'time' | 'transfers' | 'budget' | 'noise' | 'heat' | 'maintenance';
  start: string | null; end: string | null; month: string | null;
}
export interface Offer {
  market: string | null; bedrooms: number | null; people: number; asking: number | null;
  share: number | null; gap: number | null; status: 'within' | 'over' | 'unknown' | 'unpriced';
}
export interface Candidate extends CommuteRow {
  sample_walk_min: (number | null)[]; sample_wait_min: (number | null)[];
  sample_transfers: (number | null)[]; sample_routes: string[][];
  noise: number | null; requests: number | null; heat_requests: number | null;
  heat: number | null; maintenance: number | null; offers: Offer[];
}
export interface Comparison {
  criteria: Criteria; destination: Place; checked: number; complete_samples: number;
  start: string | null; end: string | null; month: string | null;
  missing: string[]; rows: Candidate[];
}
const strings = (a: unknown) => Array.isArray(a) && a.every(v => typeof v === 'string');
const count = (n: number) => Number.isSafeInteger(n) && n >= 0;
const measure = (n: number | null) => n === null || (Number.isFinite(n) && n >= 0);
const close = (n: number | null, expected: number) => n != null && Number.isFinite(n) && Math.abs(n - expected) < 1e-6;
const bedrooms = (n: number) => count(n) && n <= 4;
const place = (p: Place) => !!p && typeof p.name === 'string' && typeof p.id === 'string' && !!p.id &&
  Number.isFinite(p.lat) && Number.isFinite(p.lon) && (p.mode === 'place' || Object.hasOwn(MODES, p.mode)) &&
  (p.borough == null || typeof p.borough === 'string') && (p.district == null || count(p.district));

function validOffer(o: Offer, c: Criteria) {
  if (!o || (o.market !== null && typeof o.market !== 'string') || (o.bedrooms !== null && !bedrooms(o.bedrooms)) ||
      !count(o.people) || o.people < 1 || (o.people !== c.people && !(c.solo && o.people === 1))) return false;
  const requested = c.bedrooms.length ? c.bedrooms : [c.people > 1 ? 2 : null];
  if (o.people === c.people ? !requested.some(b => b === o.bedrooms) : o.bedrooms !== 0) return false;
  if (o.asking === null) return o.share === null && o.gap === null && o.status === 'unknown';
  if (!o.market || !measure(o.asking) || !close(o.share, o.asking / o.people)) return false;
  if (c.budget === null) return o.gap === null && o.status === 'unpriced';
  const cost = c.budget_basis === 'person' ? o.asking / o.people : o.asking;
  return close(o.gap, cost - c.budget) && o.status === (o.gap! > 0 ? 'over' : 'within');
}

export function validComparison(data: Comparison, limit: number, maxTransfers: number | undefined) {
  const c = data?.criteria;
  if (!c || !place(data.destination) || !count(data.checked) || !count(data.complete_samples) ||
      data.complete_samples > data.checked || !strings(data.missing) || !Array.isArray(data.rows) || data.rows.length > data.checked ||
      !data.missing.every(key => ['heat', 'heat_requests', 'noise', 'maintenance', 'rent'].includes(key)) ||
      ![c.heat, c.heat_requests, c.noise, c.maintenance, c.solo, c.rent, c.soft_budget, c.soft_commute].every(b => typeof b === 'boolean') ||
      !['person', 'household'].includes(c.budget_basis) || !count(c.people) || c.people < 1 || c.people > 100 ||
      !measure(c.budget) || !Array.isArray(c.bedrooms) || !c.bedrooms.every(bedrooms) ||
      ![data.start, data.end].every(v => v === null || validDay(v)) || (data.month !== null && !validDay(`${data.month}-01`)) ||
      !count(limit) || maxTransfers == null || !count(maxTransfers)) return false;
  return data.rows.every(r => {
    if (!r || !place(r.origin) || typeof r.area !== 'string' || !strings(r.routes) ||
        ![r.min, r.median, r.max, r.transfers, r.heat, r.maintenance].every(measure) ||
        ![r.noise, r.requests, r.heat_requests].every(n => n === null || count(n)) ||
        ((r.noise !== null || r.heat_requests !== null) && (!r.requests || (r.noise ?? 0) + (r.heat_requests ?? 0) > r.requests)) ||
        ![r.samples, r.sample_walk_min, r.sample_wait_min, r.sample_transfers].every(a => Array.isArray(a) && a.length === 3 && a.every(measure)) ||
        !Array.isArray(r.sample_routes) || r.sample_routes.length !== 3 || !r.sample_routes.every(strings) ||
        !Array.isArray(r.offers) || !r.offers.every(o => validOffer(o, c))) return false;
    if ([r.heat, r.maintenance, r.noise, r.heat_requests].some(n => n !== null) &&
        !districtCodes(r.origin.borough ?? '').includes(String(r.origin.district))) return false;
    const samples = r.samples.filter(n => n !== null).sort((a, b) => a - b);
    const transfers = r.sample_transfers.filter(n => n !== null);
    return r.transfers === (transfers.length ? Math.max(...transfers) : null) && r.within === (samples.length === 3 && samples[2] <= limit) &&
      r.median === (samples.length === 3 ? samples[1] : null) &&
      r.min === (samples.at(0) ?? null) && r.max === (samples.at(-1) ?? null) &&
      r.sample_transfers.every(n => n === null || (count(n) && n <= maxTransfers));
  });
}
