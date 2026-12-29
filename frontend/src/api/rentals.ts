import { validDay } from '../analysis/dates';
import { boroughs } from '../analysis/scope';
import { isObject } from './client';

const metrics = ['zori', 'safmr', 'asking', 'inventory', 'split'] as const;
export type RentalMetric = typeof metrics[number];
export interface RentalRow {
  label: string; region_id: string; borough: string | null; place: string | null;
  period: string; bedrooms: number | null; effective: string | null; end: string | null;
  release: string | null; revision: string | null; metrics: Record<string, number | null>;
}
export interface RentalResult {
  id: string; edition_sha256: string | null; observed_at: string | null;
  query: { metric: RentalMetric; budget: number | null; people: number | null; rent: number | null };
  attribution: string; definition: string; notes: string[]; rows: RentalRow[];
}

const commercialMonth = (metric: RentalMetric) => ['zori', 'asking', 'inventory'].includes(metric);
export const commercial = (p: RentalResult) => commercialMonth(p.query.metric);
const areas = boroughs.map(b => b.toUpperCase());
const text = (s: unknown) => typeof s === 'string' && !!s.trim();
const amount = (v: number | null): v is number => v !== null && Number.isFinite(v) && v > 0;
const near = (a: number, b: number) => Math.abs(a - b) < .011;
const changes = ['mom_pct', 'yoy_pct', 'mom_delta', 'yoy_delta', 'vs_first'];
const costs = ['budget', 'gap', 'share', 'share_gap', 'annual', 'annual_share'];

function validRow(r: RentalRow, q: RentalResult['query']) {
  if (!isObject(r) || !Object.keys(r).every(k => ['label', 'region_id', 'borough', 'place', 'period', 'bedrooms',
    'effective', 'end', 'release', 'revision', 'metrics'].includes(k)) || !text(r.label) || !text(r.region_id) ||
      (r.place !== null && !text(r.place)) || (r.borough !== null && !areas.includes(r.borough)) ||
      (r.bedrooms !== null && (!Number.isInteger(r.bedrooms) || r.bedrooms < 0 || r.bedrooms > 4)) ||
      ![r.effective, r.end, r.release].every(d => d === null || validDay(d)) ||
      (r.effective && r.end && r.effective > r.end) || (r.revision !== null && !text(r.revision)) || !isObject(r.metrics)) return false;
  const m = r.metrics, n = m[q.metric];
  if (!Object.hasOwn(m, q.metric) || !Object.entries(m).every(([key, v]) =>
    (key === q.metric || (q.metric !== 'inventory' && costs.includes(key)) || (q.metric === 'split' && key === 'rent') ||
      (commercialMonth(q.metric) && changes.includes(key)) || (q.metric === 'asking' && key === 'inventory') ||
      (['asking', 'inventory'].includes(q.metric) && key === 'discount_pct')) && (v === null || Number.isFinite(v)))) return false;
  if ((m.inventory != null && (!Number.isSafeInteger(m.inventory) || m.inventory < 0)) ||
      (m.discount_pct != null && (m.discount_pct < 0 || m.discount_pct > 100))) return false;
  if (q.metric === 'split') {
    if (r.period !== 'scenario' || r.bedrooms !== null || n === null || !q.rent || !q.people ||
        (m.rent != null && m.rent !== q.rent) || !near(n, q.rent / q.people)) return false;
  } else if (q.metric === 'safmr') {
    if (!/^FY\d{4}$/.test(r.period) || r.bedrooms === null || (n !== null && !Number.isSafeInteger(n))) return false;
  } else if (!/^\d{4}-(?:0[1-9]|1[0-2])$/.test(r.period) || r.period < '2025-01' ||
      (r.bedrooms !== null && (q.metric === 'zori' || r.bedrooms > 2))) return false;
  if (m.budget != null && m.budget !== q.budget) return false;
  if (n == null) return Object.entries(m).every(([k, v]) => ['budget', 'inventory', 'discount_pct'].includes(k) || v === null);
  const unit = q.metric === 'split' ? q.rent! : n;
  return (q.metric === 'inventory' ? n >= 0 : amount(n)) &&
    (m.annual == null || near(m.annual, unit * 12)) &&
    (m.share == null || (!!q.people && near(m.share, unit / q.people))) &&
    (m.annual_share == null || (!!q.people && near(m.annual_share, unit * 12 / q.people))) &&
    (m.gap == null || (q.budget != null && near(m.gap, unit - q.budget))) &&
    (m.share_gap == null || (q.budget != null && !!q.people && near(m.share_gap, unit / q.people - q.budget)));
}

export function validRentals(results: RentalResult[]) {
  const ids = new Set<string>();
  if (!Array.isArray(results)) return false;
  for (const p of results) {
    if (!isObject(p) || !Object.keys(p).every(k => ['id', 'edition_sha256', 'observed_at', 'query', 'attribution',
      'definition', 'notes', 'rows'].includes(k)) || !/^R[1-9]\d*$/.test(p.id) || ids.has(p.id) ||
        (p.edition_sha256 !== null && !/^[a-f0-9]{64}$/.test(p.edition_sha256)) ||
        (p.observed_at !== null && (!text(p.observed_at) || !Number.isFinite(Date.parse(p.observed_at)))) ||
        !text(p.attribution) || !text(p.definition) || !Array.isArray(p.notes) || !p.notes.every(text) ||
        !Array.isArray(p.rows) || p.rows.length > 240 || !isObject(p.query)) return false;
    const q = p.query;
    if (!metrics.includes(q.metric) || (q.budget !== null && !amount(q.budget)) ||
        (q.people !== null && (!Number.isSafeInteger(q.people) || q.people < 1)) ||
        (q.metric === 'split' ? (!amount(q.rent) || !q.people || p.rows.length !== 1) : q.rent !== null) ||
        (q.metric === 'inventory' && (q.budget !== null || q.people !== null)) ||
        (commercial(p) && !p.attribution.includes('Data Provided by Zillow Group.')) ||
        (['asking', 'inventory'].includes(q.metric) && !p.attribution.includes('StreetEasy')) ||
        !p.rows.every(row => validRow(row, q))) return false;
    const keys = p.rows.map(r => JSON.stringify([r.region_id, r.place, r.period, r.bedrooms, r.effective]));
    if (new Set(keys).size !== keys.length) return false;
    ids.add(p.id);
  }
  return true;
}

// Only export the public benchmark and scenario fields checked here, never provider data,
// geography lookups or arbitrary planning parameters from the original query.
export function rentalExport(results: RentalResult[]) {
  const rentals = results.filter(p => !commercial(p)).map(p => {
    const { metric, budget, people, rent } = p.query;
    return { ...p, query: { metric, budget, people, rent } };
  });
  const excluded = [...new Set(results.filter(commercial).map(p => p.attribution))];
  return { ...(rentals.length ? { rentals } : {}), ...(excluded.length ? { excluded_sources: excluded } : {}) };
}
