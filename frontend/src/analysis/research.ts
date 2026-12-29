import type { Dataset, MetricRow } from '../api/research';
import type { Group } from '../api/atlas';
import { currentLanguage, dateLabel, labelsFor, t } from '../i18n';
import { validDay, type DayRange } from './dates';
import { lastDay } from './scope';

export const metrics = {
  requests: ['311', 'Requests', '311'],
  per_person: ['311', 'Requests per 1,000 people', '311'],
  per_home: ['311', 'Requests per 1,000 homes', '311'],
  mix: ['311', 'Change in problem mix', '311'],
  violations: ['HPD', 'Violations issued', 'hpd'],
  class_c: ['HPD', 'Class C violations', 'hpd'],
  severity: ['HPD', 'Violations by class', 'hpd'],
  population: ['ACS', 'Population', 'acs1'],
  units: ['ACS', 'Housing units', 'acs1'],
  acs_rent: ['ACS', 'Median gross rent', 'acs1'],
  asking: ['Rental market', 'StreetEasy asking rent', 'streeteasy'],
  zori: ['Rental market', 'Zillow rent index', 'zori'],
  temperature: ['Weather', 'Average temperature', 'weather'],
  rain: ['Weather', 'Precipitation', 'weather'],
  association: ['Weather', 'Temperature & 311', 'weather'],
} as const;
export type Metric = keyof typeof metrics;
export type Grain = 'borough' | 'month' | 'quarter' | 'week' | 'year' | 'matched';
export const monthly = (m: Metric) => metrics[m][0] === 'Rental market';
export const staticMetric = (m: Metric) => metrics[m][0] === 'ACS';
export const withRequests = (m: Metric) => ['requests', 'per_person', 'per_home', 'association'].includes(m);
export const nameOf = (area: string) => area.toLowerCase().replace(/\b\w/g, (s) => s.toUpperCase());

// Presentation only. Keep nameOf, period keys and source labels stable in the API cache.
export function violationLabel(category: string) {
  return currentLanguage() === 'en' ? nameOf(category) : t(category);
}
export function periodText(period: string) {
  if (currentLanguage() === 'en') return period.replace('/', ' – ');
  const quarter = /^(\d{4})-Q([1-4])$/.exec(period);
  if (quarter) return t('{year} Q{quarter}', { year: quarter[1], quarter: quarter[2] });
  return period.split(/\/| – /).map(day => dateLabel(day)).join(' – ');
}

// Older projections return complete English source notes, some with varying dates.
// Match only known formats; a new note or identifier must remain visible verbatim.
export function researchText(text: string, language = currentLanguage()) {
  const { t } = labelsFor(language);
  if (language === 'en') return text;
  const district = /^District (\d+)$/.exec(text);
  if (district) return t('District {number}', { number: district[1] });
  const cdta = /^([A-Z]{2}\d{2} .+) \(CD (\d+) (Equivalent|Approximation)\)$/.exec(text);
  if (cdta) return t(cdta[3] === 'Equivalent' ? '{area} (CD {number} Equivalent)' : '{area} (CD {number} Approximation)',
    { area: cdta[1], number: cdta[2] });
  const cases = /^Exact 311 label only\. Excluded case variants: (.+)\.$/.exec(text);
  if (cases) return t('Exact 311 label only. Excluded case variants: {labels}.', { labels: cases[1] });
  const dates: Record<string, string> = {};
  const template = text.replace(/\b\d{4}-\d{2}-\d{2}\b/g, day => {
    const key = `date${Object.keys(dates).length + 1}`;
    dates[key] = dateLabel(day, language);
    return `{${key}}`;
  }).replace(/^Partial: fewer than (\d+) days/, (_, count) => {
    dates.count = count;
    return 'Partial: fewer than {count} days';
  });
  if (t(template) !== template) return t(template, dates);
  return text.split(' + ').map(source => t(source)).join(' + ');
}

export interface Extent extends DayRange {
  complete: string | null;
  sources: Dataset[];
}

export function extent(metric: Metric, datasets: Dataset[]): Extent | null {
  const find = (id: string) => datasets.find((d) => d.id === id && d.available !== false && d.first && d.last);
  let primary = find(metrics[metric][2]) ?? (staticMetric(metric) ? find('acs5') : undefined);
  if (primary?.id === 'weather') {
    // These workspaces use the county grid, not whichever station reported last.
    const grid = primary.sources?.grid?.[metric === 'rain' ? 'PRCP' : 'TAVG'];
    primary = { ...primary, first: grid?.first ?? primary.first,
      last: grid?.last ?? primary.grid_last ?? primary.last,
      complete_through: primary.grid_scaled_through ?? primary.complete_through };
  }
  const sources = metric === 'association' ? [primary, find('311')] : [primary];
  const loaded = sources.filter((d): d is Dataset => !!d);
  if (loaded.length !== sources.length) return null;
  const from = loaded.map((d) => d.scoped_from || d.first!).sort().at(-1)!;
  const through = loaded.map((d) => d.last!).sort()[0];
  const cutoff = loaded.map((d) => d.complete_through ?? '').concat(through).sort()[0];
  // Compare full calendar months by default, even if some later days are present.
  const previous = cutoff && new Date(`${cutoff}T00:00:00Z`);
  if (previous) previous.setUTCDate(0);
  const end = previous && (lastDay(cutoff.slice(0, 7) + '-01') === cutoff
    ? cutoff : previous.toISOString().slice(0, 10));
  return from > through ? null : { from, through, complete: end && end >= from ? end : null, sources: loaded };
}

export function priorPeriod(range: DayRange): DayRange | null {
  const prior = (s: string) => String(Number(s.slice(0, 4)) - 1).padStart(4, '0') + s.slice(4);
  const from = prior(range.from), through = prior(range.through);
  // Do not move 29 February to March or compare overlapping periods.
  if (range.from.slice(0, 4) !== range.through.slice(0, 4) || !validDay(from) || !validDay(through) || from > through)
    return null;
  return { from, through };
}

export function matchedYtd(bounds: Extent): DayRange | null {
  if (!bounds.complete) return null;
  const range = { from: `${bounds.complete.slice(0, 4)}-01-01`, through: bounds.complete };
  const before = priorPeriod(range);
  return before && before.from >= bounds.from ? range : null;
}

export function reconciled(range: DayRange, bounds: Extent): boolean {
  if (range.from < bounds.from || !bounds.complete || range.through > bounds.complete) return false;
  const months = bounds.sources.find((d) => d.id === '311')?.complete;
  if (!months) return true;
  const day = new Date(`${range.from.slice(0, 7)}-01T00:00:00Z`);
  while (day.toISOString().slice(0, 10) <= range.through) {
    if (!months.includes(day.toISOString().slice(0, 10))) return false;
    day.setUTCMonth(day.getUTCMonth() + 1);
  }
  return true;
}

export function matchedRows(before: MetricRow[], after: MetricRow[]) {
  const key = (r: MetricRow) => JSON.stringify([r.area, r.series]);
  const previous = new Map(before.map((r) => [key(r), r]));
  const current = new Map(after.map((r) => [key(r), r]));
  return [...new Set([...previous.keys(), ...current.keys()])].map((k) => {
    const a = previous.get(k), b = current.get(k);
    const row = (a ?? b)!;
    const delta = a?.value == null || b?.value == null || a.partial || b.partial ||
      (['per_person', 'per_home'].includes(row.series) && (a.base == null || a.base !== b.base))
      ? null : b.value - a.value;
    return { area: row.area, series: row.series, before: a?.value, after: b?.value, base: row.base,
      delta, percent: row.series !== 'temperature' && delta !== null && a?.value && a.value > 0
        ? 100 * delta / a.value : null };
  });
}

// Match the edition's reviewed HPD-only aliases in backend/app/ai/catalog.py.
const hpdConcepts = new Set('appliance|door/window|electric|flooring/stairs|general|heat/hot water|outside building|paint/plaster|safety|unsanitary condition|water leak'.split('|'));

/** Only called for two fully covered cohorts, with all categories in each denominator. */
export function problemMix(before: Group[], after: Group[]) {
  const totals = [before, after].map((rows) => rows.reduce((s, r) => s + r.count, 0));
  const labels = new Map<string | null, string | null>();
  const counts = [before, after].map((rows) => {
    const values = new Map<string | null, number>();
    for (const row of rows) {
      const lower = row.label?.toLowerCase();
      const key = lower && hpdConcepts.has(lower) ? lower : row.label;
      if (!labels.has(key)) labels.set(key, row.label);
      const canonical = labels.get(key)!;
      values.set(canonical, (values.get(canonical) ?? 0) + row.count);
    }
    return values;
  });
  const rows = [...new Set([...counts[0].keys(), ...counts[1].keys()])].map((label) => {
    const a = counts[0].get(label) ?? 0, b = counts[1].get(label) ?? 0;
    return { label, before: a, after: b, delta: b - a,
      points: totals[0] && totals[1] ? 100 * (b / totals[1] - a / totals[0]) : null };
  }).sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta));
  return { totals, rows };
}
