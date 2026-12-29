import { windowFor, type Coverage } from '../analysis/dates';
import { boroughs, districtCodes } from '../analysis/scope';
import { isObject } from './client';

export const acsShares: Record<string,string> = {
  vacant_share: 'Vacant',
  renter_share: 'Renter-occupied',
  owner_share: 'Owner-occupied',
  older_share: 'Built before 1960',
  multifamily_share: 'In structures of 2+ units',
  burden_share: 'Gross rent ≥30% of household income',
  severe_burden_share: 'Gross rent ≥50% of household income',
  male_share: 'Male',
  female_share: 'Female',
  under18_share: 'Under 18',
  working_age_share: 'Age 18–64',
  senior_share: 'Age 65+',
  age_pre1940: 'Built through 1939',
  age_1940_59: 'Built 1940–59',
  age_1960_79: 'Built 1960–79',
  age_1980_99: 'Built 1980–99',
  age_2000_19: 'Built 2000–19',
  age_2020_plus: 'Built since 2020',
  structure_single: '1 unit',
  structure_2_4: '2–4 units',
  structure_5_19: '5–19 units',
  structure_20_49: '20–49 units',
  structure_50_plus: '50+ units',
  structure_other: 'Mobile home, boat, RV, etc.',
  fuel_gas: 'Utility gas',
  fuel_bottled: 'Bottled or tank gas',
  fuel_electric: 'Electricity',
  fuel_oil: 'Fuel oil, kerosene, etc.',
  fuel_other: 'Coal, wood, solar or other fuel',
  fuel_none: 'No fuel',
};
export const rates = {
  housing_units: 'per_1000_units', population: 'per_1000_people',
  occupied: 'per_1000_occupied', renter_occupied: 'per_1000_renter',
} as const;
type Base = keyof typeof rates;

export interface HousingResult {
  survey?: 'acs1_2025' | 'acs5_2024' | null;
  survey_sha256?: string | null;
  id: string; edition_sha256: string; observed_at: string;
  query: {
    start: string; end_inclusive: string; boroughs: string[]; districts: number[]; group_by: string[];
    classes: string[]; categories: string[]; orders: string[]; conditions: string[];
    status: string | null; notice: string | null; compare_311: string[]; request_agencies?: string[]; top: number | null;
    associate: string | null;
    denominator?: Base | null;
    context_metric?: string | null;
  };
  rows: HousingRow[];
  notes: string[];
}
export interface HousingRow {
  context_label?: string | null;
  label: string; borough: string | null; district: number | null; group: string | null;
  metrics: Record<string, number | null>;
}

export const housingMetrics = ['violations', 'buildings', 'share_pct', 'base', 'requests', 'housing_units', 'per_1000_units',
  'requests_per_1000_units', 'raw_rank', 'rate_rank', 'covered', 'matched_violations', 'matched_buildings',
  'per_100_buildings', 'affected_pct', 'population', 'per_1000_people', 'requests_per_1000_people',
  'pre_1960_pct', 'n', 'pearson', 'spearman', 'occupied', 'renter_occupied', 'per_1000_occupied', 'per_1000_renter',
  'acs_pct', 'context_pct', 'residual', 'residual_rank', 'raw_pearson', 'raw_spearman', 'units_pearson', 'units_spearman'] as const;
export type HousingMetric = typeof housingMetrics[number];

const known = boroughs.map(b => b.toUpperCase());
const district = (d: number) => Number.isSafeInteger(d) && districtCodes(known[Math.floor(d / 100) - 1]).includes(String(d));
const text = (s: unknown) => typeof s === 'string' && !!s.trim();
const strings = (a: unknown) => Array.isArray(a) && a.every(text);
const integer = (v: number | null): v is number => v != null && Number.isSafeInteger(v) && v >= 0;
const groups = ['class', 'status', 'detail', 'month', 'category', 'order', 'notice'];

function validQuery(q: HousingResult['query'], bounds: Coverage) {
  if (!q || !windowFor({ from: q.start, through: q.end_inclusive }, bounds) ||
      !Object.keys(q).every(k => ['start', 'end_inclusive', 'boroughs', 'districts', 'group_by', 'classes', 'categories',
        'orders', 'conditions', 'status', 'notice', 'compare_311', 'request_agencies', 'associate', 'top', 'denominator', 'context_metric'].includes(k)) ||
      (q.request_agencies !== undefined && !strings(q.request_agencies)) ||
      ![q.boroughs, q.group_by, q.classes, q.categories, q.orders, q.conditions, q.compare_311].every(strings) ||
      !q.boroughs.every(b => known.includes(b)) || !Array.isArray(q.districts) || !q.districts.every(district) ||
      !q.classes.every(c => ['A', 'B', 'C', 'I'].includes(c)) || ![null, 'Original', 'Reissued'].includes(q.notice) ||
      ![null, 'Open', 'Close'].includes(q.status) || (q.top != null && (!integer(q.top) || !q.top)) ||
      (q.denominator != null && (!Object.hasOwn(rates, q.denominator) || q.districts.length || q.group_by.includes('district'))) ||
      (q.context_metric != null && (q.group_by.join() !== 'district' || !Object.hasOwn(acsShares, q.context_metric))) ||
      (q.associate !== null && (q.group_by.join() !== 'borough' || (!Object.hasOwn(acsShares, q.associate) &&
        (!['requests', 'requests_per_1000_units'].includes(q.associate) || !q.compare_311.length || q.denominator))))) return false;
  const rest = ['borough', 'district'].includes(q.group_by[0]) ? q.group_by.slice(1) : q.group_by;
  return rest.length === 0 || (rest.length === 1 && groups.includes(rest[0]));
}

function validRow(r: HousingRow, q: HousingResult['query']) {
  if (!r || !Object.keys(r).every(k => ['label', 'group', 'borough', 'district', 'metrics', 'context_label'].includes(k)) ||
      !text(r.label) || (r.group !== null && !text(r.group)) || !isObject(r.metrics) ||
      (r.borough !== null && !known.includes(r.borough)) || (r.district !== null && (!district(r.district) ||
        (r.borough && !districtCodes(r.borough).includes(String(r.district)))))) return false;
  const m = r.metrics;
  if (r.context_label != null && (!q.context_metric || !r.district || !text(r.context_label))) return false;
  if ((m.context_pct != null && !r.context_label) || (m.acs_pct != null && !q.associate)) return false;
  if (!Object.entries(m).every(([k, v]) => housingMetrics.some(f => f === k) && (v === null || (Number.isFinite(v) &&
      (k.endsWith('pearson') || k.endsWith('spearman') ? Math.abs(v) <= 1 + 1e-12 : k === 'residual' || v >= 0 && (!k.endsWith('_pct') || v <= 100)))))) return false;
  if (r.label === 'Across boroughs' || r.label === 'Across districts') {
    const local = r.label === 'Across districts';
    return (local ? !!q.context_metric : !!q.associate) && integer(m.n) && m.n <= (local ? 59 : known.length) &&
      (m.n >= 3 || (m.pearson == null && m.spearman == null)) && r.borough === null && r.district === null &&
      Object.keys(m).every(key => key === 'n' || key.endsWith('pearson') || key.endsWith('spearman'));
  }
  if ((q.group_by.includes('borough') && !r.borough) || (q.group_by.includes('district') && !r.district) ||
      (q.boroughs.length && r.borough && !q.boroughs.includes(r.borough)) || (q.districts.length && !q.districts.includes(r.district!))) return false;
  if (!integer(m.violations) || !integer(m.buildings) || !integer(m.matched_violations) || !integer(m.matched_buildings) ||
      !(m.covered === null || integer(m.covered)) || m.buildings > m.violations || m.matched_violations > m.violations ||
      m.matched_buildings > Math.min(m.covered ?? 0, m.matched_violations, m.buildings)) return false;
  if ((r.district || q.districts.length || q.group_by.includes('district')) &&
      [m.housing_units, m.per_1000_units, m.requests_per_1000_units, m.pre_1960_pct, m.population,
        m.per_1000_people, m.requests_per_1000_people, m.occupied, m.renter_occupied, m.per_1000_renter, m.per_1000_occupied, m.acs_pct].some(v => v != null)) return false;
  const rate = (v: number | null, count: number | null, base: number | null, scale: number) =>
    v == null || (integer(count) && integer(base) && base > 0 && Math.abs(v - scale * count / base) <= 1e-9 * Math.max(1, v));
  return (q.compare_311.length ? integer(m.requests) : m.requests == null) &&
    (m.housing_units == null || integer(m.housing_units)) && (m.population == null || integer(m.population)) &&
    (m.occupied == null || (q.denominator === 'occupied' && integer(m.occupied))) &&
    (m.renter_occupied == null || (q.denominator === 'renter_occupied' && integer(m.renter_occupied))) &&
    rate(m.per_1000_renter, m.violations, m.renter_occupied, 1000) && rate(m.per_1000_occupied, m.violations, m.occupied, 1000) &&
    rate(m.per_1000_people, m.violations, m.population, 1000) && rate(m.requests_per_1000_people, m.requests, m.population, 1000) &&
    rate(m.per_1000_units, m.violations, m.housing_units, 1000) && rate(m.requests_per_1000_units, m.requests, m.housing_units, 1000) &&
    rate(m.share_pct, m.violations, m.base, 100) && rate(m.affected_pct, m.matched_buildings, m.covered, 100) &&
    rate(m.per_100_buildings, m.matched_violations, m.covered, 100);
}

export function associationAxes(key: string, base?: Base | null): { x: HousingMetric; y: HousingMetric } {
  if (key === 'requests' || key === 'requests_per_1000_units') return { x: key, y: key === 'requests' ? 'violations' : 'per_1000_units' };
  return { x: key === 'older_share' ? 'pre_1960_pct' : 'acs_pct', y: rates[base ?? 'housing_units'] };
}

export function axes(q: HousingResult['query']): {x: HousingMetric; y: HousingMetric} | null {
  if (q.context_metric) return { x: 'context_pct', y: 'per_100_buildings' };
  return q.associate ? associationAxes(q.associate, q.denominator) : null;
}

function validFit(p: HousingResult, areas: HousingRow[]) {
  const pair = axes(p.query);
  if (!pair) return areas.every(r => r.metrics.residual == null && r.metrics.residual_rank == null);
  const { x, y } = pair;
  const local = !!p.query.context_metric;
  const rows = areas.filter(r => r.metrics[x] != null && r.metrics[y] != null &&
    (local || x === 'requests' || r.metrics.per_1000_units != null));
  const summary = p.rows.at(-1);
  if (summary?.label !== (local ? 'Across districts' : 'Across boroughs') || summary.metrics.n !== rows.length ||
      p.rows.length !== areas.length+1 || new Set(rows.map(r => local ? r.district : r.borough)).size !== rows.length) return false;
  if (!areas.some(r => r.metrics.residual != null || r.metrics.residual_rank != null)) return true;
  if (summary.metrics.pearson == null || rows.length < 3) return false;
  const average = (f: (r: HousingRow) => number) => rows.reduce((sum, r) => sum + f(r), 0) / rows.length;
  const x0 = average(r => r.metrics[x]!), y0 = average(r => r.metrics[y]!);
  const slope = average(r => (r.metrics[x]! - x0) * (r.metrics[y]! - y0)) / average(r => (r.metrics[x]! - x0)**2);
  return areas.every(r => {
    const m = r.metrics;
    if (!rows.includes(r)) return m.residual == null && m.residual_rank == null;
    return m.residual != null && Math.abs(m.residual - (m[y]! - y0 - slope*(m[x]! - x0))) <= 1e-8 * Math.max(1, y0) &&
      m.residual_rank === 1 + rows.filter(a => a.metrics.residual! > m.residual!).length;
  });
}

export function validHousing(results: HousingResult[], bounds: Coverage) {
  const seen = new Set<string>();
  if (!Array.isArray(results)) return false;
  for (const p of results) {
    if (!p || !/^H[1-9]\d*$/.test(p.id) || seen.has(p.id) || !/^[a-f0-9]{64}$/.test(p.edition_sha256) ||
        !Object.keys(p).every(k => ['id', 'edition_sha256', 'observed_at', 'query', 'rows', 'notes', 'survey', 'survey_sha256'].includes(k)) ||
        !text(p.observed_at) || !Number.isFinite(Date.parse(p.observed_at)) || !validQuery(p.query, bounds) || !strings(p.notes) ||
        ((p.survey != null || p.survey_sha256 != null) && (!p.survey || !['acs5_2024','acs1_2025'].includes(p.survey) ||
          !/^[a-f0-9]{64}$/.test(p.survey_sha256 ?? '') || (p.query.context_metric && p.survey !== 'acs5_2024'))) ||
        !Array.isArray(p.rows) || p.rows.length > 120 || !p.rows.every(row => validRow(row, p.query)) ||
        new Set(p.rows.map(r => r.label)).size !== p.rows.length) return false;
    const areas = p.rows.filter(r => !['Across boroughs','Across districts'].includes(r.label));
    if (!validFit(p, areas)) return false;
    for (const [rank, field] of [['raw_rank', 'violations'], ['rate_rank', 'per_1000_units']]) {
      if (areas.some(({ metrics: m }) => m[rank] != null && (m[field] == null || m[rank] !== 1 +
        areas.filter(r => r.metrics[field] != null && r.metrics[field]! > m[field]!).length))) return false;
    }
    seen.add(p.id);
  }
  return true;
}
