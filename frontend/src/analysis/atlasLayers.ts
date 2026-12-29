import { extent, metrics, type Metric } from './research';
import { boroughs, districtCodes, defaults, lastDay, type Scope } from './scope';
import { RESEARCH_DAYS, validDay, windowFor, type DayRange } from './dates';
import type { Snapshot } from '../api/snapshot';
import type { Dataset } from '../api/research';

// Native statistics and the three navigable plates are deliberately separate.
// A borough-only metric can still use all three plates, never a district value.
export const families = {
  '311': { name: 'NYC 311', metrics: ['requests', 'closed', 'hours', 'per_person', 'per_home'],
    clock: 'created', geography: 'Reported borough / community district',
    disclosure: 'Reported areas, not incident locations. Borough totals include special and unmatched boards. Neighborhood review: all problems, ≤366 days, unique matches, minimum 100 plus complementary suppression. No local records or export.' },
  hpd: { name: 'HPD housing', metrics: ['violations', 'buildings', 'per_100_buildings'],
    clock: 'issued', geography: 'Borough / HPD inventory district',
    disclosure: 'Issuance date, including reissues. District from the building inventory. Aggregates only; no building IDs, addresses or point locations.' },
  acs: { name: 'ACS census', metrics: ['population', 'units', 'acs_rent'],
    clock: 'edition', geography: 'County / DCP community district tabulation area (CDTA)',
    disclosure: 'Survey estimates, not projections. Only additive five-year measures use whole-tract CDTA sums. These are not community board areas. Never sum medians.' },
  rental: { name: 'Rental market', metrics: ['asking', 'zori'],
    clock: 'month', geography: 'Borough / provider neighborhood or ZIP',
    disclosure: 'Published borough series. Provider neighborhoods and ZIPs are listed separately, never painted onto district boundaries. Local display only; no export.' },
  weather: { name: 'Weather', metrics: ['temperature', 'rain'],
    clock: 'observed', geography: 'County grid estimate / station point',
    disclosure: 'Daily mean temperature averaged over observed days or precipitation summed over those days. Station readings describe points, not districts or individual streets.' },
} as const;
export type Family = keyof typeof families;
export type MapMetric = (typeof families)[Family]['metrics'][number];
export const sources = Object.keys(families) as Family[];
export const sourceOf = (m: string) => sources.find(s => (families[s].metrics as readonly string[]).includes(m));
const special = { closed: 'Currently closed (%)', hours: 'Median closure time', buildings: 'Distinct buildings', per_100_buildings: 'Violations per 100 buildings' };
export function metricName(m: MapMetric) {
  return Object.hasOwn(special, m) ? special[m as keyof typeof special] : metrics[m as Metric][1];
}
export type View = Scope & {
  metric: MapMetric; severity: string; category: string; bedrooms: string;
  vintage: 'acs1_2025' | 'acs5_2024'; unit: 'county' | 'cdta'; weather: 'grid' | 'station';
};
export const isCdta = (v: View) => sourceOf(v.metric) === 'acs' && v.vintage === 'acs5_2024' && v.metric !== 'acs_rent' && v.unit === 'cdta';
export const isStation = (v: View) => sourceOf(v.metric) === 'weather' && v.weather === 'station';
export function resolution(v: View) {
  if (isStation(v)) return 'station';
  if (!v.borough) return 'borough';
  if (isCdta(v)) return 'cdta';
  if (sourceOf(v.metric) === 'hpd' || ['requests', 'closed', 'hours'].includes(v.metric)) return 'district';
  return 'borough';
}
export function localReview(v: View) {
  return !!v.district && v.metric === 'requests' && !v.category_label && !!windowFor(v);
}
export function boundsFor(v: View, datasets: Dataset[]) {
  if (isStation(v)) {
    const d = datasets.find(s => s.id === 'weather' && s.available !== false);
    const daily = (d?.sources as { ghcnd?: { PRCP?: { last: string } } })?.ghcnd;
    const through = v.metric === 'rain' ? daily?.PRCP?.last ?? d?.last : d?.last;
    return d?.first && through ? { from: d.first, through, complete: d.grid_scaled_through ?? null } : null;
  }
  const source = sourceOf(v.metric);
  if (source === 'acs') {
    const survey = datasets.find(s => s.id === (v.vintage === 'acs1_2025' ? 'acs1' : 'acs5') && s.available !== false);
    return survey?.first && survey.last ? { from: survey.first, through: survey.last, complete: survey.last } : null;
  }
  return extent(source === 'hpd' ? 'violations' : source === '311' ? 'requests' : v.metric as Metric, datasets);
}
export function readView(search: URLSearchParams, snapshot: Snapshot): View | null {
  const value = (name: string) => search.get(name) ?? '';
  const raw = value('metric') || 'requests';
  const metric = raw === 'class_c' ? 'violations' : raw as MapMetric;
  const family = sourceOf(metric);
  const scope = defaults(snapshot);
  const vintage = value('vintage') || 'acs1_2025';
  const unit = value('unit') || (vintage === 'acs5_2024' && metric !== 'acs_rent' ? 'cdta' : 'county');
  const weather = value('weather') || 'grid';
  const bedrooms = value('bedrooms'), severity = raw === 'class_c' ? 'C' : value('severity');
  const borough = value('borough'), district = value('district');
  const allowed = ['metric', 'borough', 'district', 'from', 'through', 'grain',
    ...(family === '311' ? ['category_label'] : family === 'hpd' ? ['severity', 'category'] :
      family === 'acs' ? ['vintage', 'unit'] : family === 'rental' ? ['bedrooms'] : ['weather'])];
  let invalid = false;
  search.forEach((s, k) => { if ((s && !allowed.includes(k)) || search.getAll(k).length !== 1) invalid = true; });
  if (invalid || !family ||
    (borough && !boroughs.some(b => b.toUpperCase() === borough)) ||
    (district && !districtCodes(borough).includes(district)) || (weather !== 'grid' && weather !== 'station') ||
    (vintage !== 'acs1_2025' && vintage !== 'acs5_2024') || (unit !== 'county' && unit !== 'cdta') ||
    (unit === 'cdta' && (vintage !== 'acs5_2024' || metric === 'acs_rent')) ||
    (bedrooms && (metric !== 'asking' || !['0', '1', '2'].includes(bedrooms))) ||
    (severity && !['A', 'B', 'C', 'I'].includes(severity)) || (raw === 'class_c' && value('severity') && value('severity') !== 'C')) return null;
  return { ...scope, metric, borough, district, category_label: value('category_label'),
    from: search.get('from') ?? scope.from, through: search.get('through') ?? scope.through,
    category: value('category'), severity, vintage, unit, weather, bedrooms };
}

export function scopeOf(v: View): Scope {
  const { from, through, borough, district, category_label } = v;
  return { from, through, borough, district, category_label, status: '', agency_code: '', channel: '' };
}
export function atlasLink(v: View) {
  const source = sourceOf(v.metric);
  const p = new URLSearchParams();
  if (v.metric !== 'requests') p.set('metric', v.metric);
  if (v.borough) p.set('borough', v.borough);
  if (v.district) p.set('district', v.district);
  if (source === 'acs') {
    p.set('vintage', v.vintage);
    p.set('unit', v.unit);
  } else {
    p.set('from', v.from); p.set('through', v.through);
    if (source === '311' && v.category_label) p.set('category_label', v.category_label);
    if (source === 'hpd') {
      if (v.severity) p.set('severity', v.severity);
      if (v.category) p.set('category', v.category);
    }
    if (v.metric === 'asking' && v.bedrooms) p.set('bedrooms', v.bedrooms);
    if (isStation(v)) p.set('weather', 'station');
  }
  return `#/explore?${p}`;
}
export function latest(b: DayRange & { complete: string | null }) {
  const through = b.complete || b.through;
  return { from: through.slice(0, 7) + '-01', through };
}
export function fitPeriod(v: View, datasets: Dataset[]): { range: DayRange; note: string } {
  const b = boundsFor(v, datasets);
  let { from, through } = v;
  if (sourceOf(v.metric) === 'acs' || !b) return { range: { from, through }, note: '' };
  if (!windowFor(v, undefined, RESEARCH_DAYS) || from > b.through || through < b.from)
    return { range: latest(b), note: 'The previous dates are outside this series. Showing its latest complete month.' };
  if (from < b.from) from = b.from;
  if (through > b.through) through = b.through;
  if (sourceOf(v.metric) === 'rental') {
    from = from.slice(0, 7) + '-01';
    through = lastDay(through.slice(0, 7) + '-01');
    if (v.bedrooms) from = through.slice(0, 7) + '-01';
  }
  // The current dates are shown in the controls; keep a message key, not localized state.
  return { range: { from, through }, note: from === v.from && through === v.through ? '' :
    sourceOf(v.metric) === 'rental' ? 'Adjusted the dates to published market months.' : 'Adjusted the dates to this source’s coverage.' };
}
export function validPeriod(v: View, datasets: Dataset[]) {
  const b = boundsFor(v, datasets);
  if (!b) return false;
  if (sourceOf(v.metric) === 'acs') return true;
  if (!windowFor(v, { first: b.from, last: b.through }, RESEARCH_DAYS)) return false;
  return sourceOf(v.metric) !== 'rental' || (v.from.endsWith('-01') && validDay(v.through) &&
    lastDay(v.through.slice(0, 7) + '-01') === v.through && (!v.bedrooms || v.from.slice(0, 7) === v.through.slice(0, 7)));
}
export const periodLabel = (v: View) => sourceOf(v.metric) === 'acs' ? (v.vintage === 'acs1_2025' ? '2025 · one-year estimate' : '2020–2024 · five-year estimate') :
  sourceOf(v.metric) === 'rental' ? [...new Set([v.from.slice(0, 7), v.through.slice(0, 7)])].join(' – ') : `${v.from} – ${v.through}`;
