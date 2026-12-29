import { windowFor, type Coverage } from '../analysis/dates';
import { boroughs, districtCodes } from '../analysis/scope';
import { isObject } from './client';
import { calendarDay } from './weather';

export interface ProfileResult {
  id: string;
  baseline_id?: string | null;
  edition_sha256: string;
  vintage?: 'acs1_2025' | 'acs5_2024';
  query: {
    vintage?: 'auto' | 'acs1_2025' | 'acs5_2024';
    metrics: string[]; boroughs: string[]; districts: number[]; citywide: boolean;
    denominator: string | null; scale: number; categories: string[]; exclude: string[]; agencies: string[];
    start: string; end_inclusive: string; associate: string | null;
    exposure: { variable: 'TAVG' | 'TMIN' | 'TMAX' | 'PRCP'; below: number | null; at_least: number | null; method: string; stations: string[] } | null;
  };
  definitions: Record<string, { label: string; unit: string; universe: string; source: string }>;
  rows: ProfileRow[];
  notes: string[];
}
export interface ProfileRow {
  label: string; borough: string | null; geography: string; metrics: Record<string, number | null>;
}

const named = (s: unknown) => typeof s === 'string' && !!s.trim();
const key = (s: string) => named(s) && /^[a-z][a-z0-9_]*$/.test(s);
const strings = (a: unknown) => Array.isArray(a) && a.every(named);
const natural = (n: number | null): n is number => n != null && Number.isSafeInteger(n) && n >= 0;
const known = boroughs.map(b => b.toUpperCase());
const districtIds = new Set(known.flatMap(districtCodes));
const close = (a: number | null, b: number) => a != null && Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(b));
const units = ['%', 'people', 'units', 'USD/month', 'USD/year'];

function validQuery(q: ProfileResult['query'], bounds: Coverage) {
  if (!q || !windowFor({ from: q.start, through: q.end_inclusive }, bounds) ||
      ![q.metrics, q.categories, q.exclude, q.agencies, q.boroughs].every(strings) || !q.metrics.every(key) ||
      !q.boroughs.every(b => known.includes(b)) || !Array.isArray(q.districts) ||
      !q.districts.every(d => Number.isSafeInteger(d) && districtIds.has(String(d))) ||
      typeof q.citywide !== 'boolean' || (q.citywide && (q.districts.length || q.boroughs.length)) ||
      (q.denominator !== null && (q.districts.length || !['population', 'housing_units', 'occupied', 'renter_occupied'].includes(q.denominator))) ||
      !natural(q.scale) || !q.scale || q.scale > 1_000_000 || (q.associate !== null && (!q.denominator || !key(q.associate)))) return false;
  const w = q.exposure;
  return w === null || (!!q.denominator && !!w && ['TAVG', 'TMIN', 'TMAX', 'PRCP'].includes(w.variable) &&
    ['auto', 'mean', 'nearest', 'idw', 'grid'].includes(w.method) && strings(w.stations) &&
    [w.below, w.at_least].every(t => t === null || Number.isFinite(t)) &&
    (w.below === null || w.at_least === null || w.at_least < w.below));
}

function validRow(row: ProfileRow, result: ProfileResult) {
  const { query: q, definitions } = result;
  if (!row || !named(row.label) || !named(row.geography) || !isObject(row.metrics) ||
      (row.borough !== null && !known.includes(row.borough))) return false;
  const m = row.metrics;
  if (!Object.entries(m).every(([k, v]) => key(k) && (v === null || (Number.isFinite(v) &&
      (!k.endsWith('_moe') || v >= 0) && (definitions[k]?.unit !== '%' || (v >= 0 && v <= 100)))))) return false;
  if (row.label === 'Across boroughs') return !!q.associate && row.borough === null && natural(m.n) && m.n < result.rows.length &&
    [m.pearson, m.spearman].every(v => v === null || (m.n! >= 3 && Math.abs(v) <= 1));
  for (const [k, d] of Object.entries(definitions)) {
    // District projections may return medians only at the parent county, separately from CDTA shares.
    if (q.districts.length && !Object.hasOwn(m, k)) continue;
    if (!Object.hasOwn(m, k + '_moe') || !Object.hasOwn(m, k)) return false;
    if (m[k] === null) continue;
    if (d.unit !== '%') {
      if (!natural(m[k])) return false;
    } else {
      const num = m[k + '_num'], base = m[k + '_base'];
      if (!natural(num) || !natural(base) || !base || num > base || !close(m[k], num / base * 100)) return false;
    }
  }
  if (!q.denominator) return m.rate == null && m.count == null;
  const denominator = m[q.denominator];
  if (!natural(denominator) || !denominator) return false;
  if (q.exposure && (!natural(m.selected_days) || !natural(m.weather_days) ||
    m.selected_days > m.weather_days || m.weather_days > calendarDay(q.end_inclusive) - calendarDay(q.start) + 1)) return false;
  if (q.exposure && m.selected_days === 0) return [m.count, m.rate, m.rate_rank, m.raw_rank, m.rate_per_day].every(v => v === null);
  return natural(m.count) && close(m.rate, q.scale * m.count / denominator) &&
    (!q.exposure || close(m.rate_per_day, m.rate! / m.selected_days!));
}

function matchedWindows(a: ProfileResult['query'], b: ProfileResult['query']) {
  const end = (q: ProfileResult['query']) => new Date((calendarDay(q.end_inclusive) + 1) * 86_400_000).toISOString().slice(0, 10);
  const year = (s: string) => Number(s.slice(0, 4));
  const month = (s: string) => year(s) * 12 + Number(s.slice(5, 7));
  const x = end(a), y = end(b);
  if (a.end_inclusive >= b.start) return false;
  if (a.start.slice(4) === b.start.slice(4) && x.slice(4) === y.slice(4) && year(b.start) - year(a.start) === year(y) - year(x)) return true;
  return x === b.start && (calendarDay(x) - calendarDay(a.start) === calendarDay(y) - calendarDay(b.start) ||
    ([a.start, x, y].every(s => s.endsWith('-01')) && month(x) - month(a.start) === month(y) - month(x)));
}

/** Only render verified numeric evidence, never inferred values from the assistant's prose. */
export function validProfiles(results: ProfileResult[], bounds: Coverage) {
  if (!Array.isArray(results)) return false;
  const seen = new Set<string>();
  for (const result of results) {
    if (!result || !/^A[1-9]\d*$/.test(result.id) || seen.has(result.id) || !/^[a-f0-9]{64}$/.test(result.edition_sha256) ||
        !validQuery(result.query, bounds) || !strings(result.notes) || !isObject(result.definitions) ||
        (result.vintage !== undefined && !['acs1_2025', 'acs5_2024'].includes(result.vintage)) ||
        (result.vintage === 'acs1_2025' && result.query.districts.length > 0) ||
        (result.query.vintage !== undefined && result.query.vintage !== 'auto' && result.query.vintage !== result.vintage) ||
        !Object.entries(result.definitions).every(([k, d]) => key(k) && d && units.includes(d.unit) && [d.label, d.source, d.universe].every(named)) ||
        !Array.isArray(result.rows) || !result.rows.every(r => validRow(r, result)) ||
        new Set(result.rows.map(r => r.label)).size !== result.rows.length) return false;
    const { query: q, rows, definitions } = result;
    if (q.associate && (!Object.hasOwn(definitions, q.associate) || rows.at(-1)?.label !== 'Across boroughs')) return false;
    if (!q.districts.length) {
      const areas = q.citywide ? ['NYC'] : q.boroughs.length ? q.boroughs : known;
      const data = rows.filter(r => r.label !== 'Across boroughs');
      if (data.length !== areas.length || !data.every(r => areas.includes(r.label) && r.borough === (q.citywide ? null : r.label))) return false;
      if (q.associate) {
        const x = q.associate, y = q.exposure ? 'rate_per_day' : 'rate';
        const pairs = data.filter(r => r.metrics[x] != null && r.metrics[y] != null);
        if (pairs.length !== rows.at(-1)!.metrics.n) return false;
      }
      if (q.denominator && (definitions[q.denominator]?.unit !== (q.denominator === 'population' ? 'people' : 'units') || data.some(({ metrics: m }) => {
        const rank = (k: string) => m[k] === null ? null : 1 + data.filter(r => r.metrics[k] != null && r.metrics[k]! > m[k]!).length;
        return m.rate_rank !== rank('rate') || m.raw_rank !== rank('count') ||
          (m.normalization_shift !== undefined && m.normalization_shift !== m.raw_rank! - m.rate_rank!);
      }))) return false;
    }
    seen.add(result.id);
  }
  // Paired changes must refer to a compatible rate, never just the previous row.
  return results.every(p => {
    if (!p.baseline_id) return p.rows.every(r => r.metrics.rate_delta == null && r.metrics.raw_delta == null && r.metrics.delta_rank_move == null);
    const prior = results.find(x => x.id === p.baseline_id), q = p.query;
    if (!prior || !q.denominator || q.exposure || q.associate || prior.query.exposure || prior.query.associate ||
        !matchedWindows(prior.query, q) || prior.vintage !== p.vintage || prior.edition_sha256 !== p.edition_sha256 ||
        prior.rows.length !== p.rows.length || prior.query.denominator !== q.denominator || prior.query.scale !== q.scale ||
        (['categories', 'agencies', 'exclude'] as const).some(k =>
          JSON.stringify([...q[k]].sort()) !== JSON.stringify([...prior.query[k]].sort()))) return false;
    const base = q.denominator;
    return p.rows.every(r => {
      const old = prior.rows.find(a => a.label === r.label && a.borough === r.borough)?.metrics, m = r.metrics;
      if (!old || old.count == null || m.count == null || !m[base] || old[base] !== m[base]) return false;
      const delta = m.count - old.count;
      const rank = (key: string) => 1 + p.rows.filter(a => a.metrics[key]! > m[key]!).length;
      return m.raw_delta === delta && close(m.rate_delta, q.scale * delta / m[base]!) &&
        (old.count ? close(m.change_pct, 100 * delta / old.count) : m.change_pct === null) &&
        m.raw_rank_move === old.raw_rank! - m.raw_rank! && m.rate_rank_move === old.rate_rank! - m.rate_rank! &&
        m.raw_delta_rank === rank('raw_delta') && m.rate_delta_rank === rank('rate_delta') &&
        (m.delta_rank_move === undefined || m.delta_rank_move === m.raw_delta_rank - m.rate_delta_rank);
    });
  });
}
