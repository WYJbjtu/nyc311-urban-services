import { validDay } from '../analysis/dates';
import { boroughs } from '../analysis/scope';
import { object } from './atlas';

export interface Dataset {
  id: string;
  first: string | null;
  last: string | null;
  complete_through: string | null;
  scoped_from?: string;
  grid_last?: string;
  grid_scaled_through?: string;
  sources?: { grid?: Record<string, { first: string; last: string }> };
  complete?: string[];
  available?: boolean;
  edition: string | null;
  notes: string[];
}

export interface MetricRow {
  area: string;
  period: string;
  series: string;
  value: number | null;
  base?: number | null;
  n?: number | null;
  moe?: number | null;
  partial?: boolean;
}

interface Correlation { area: string; n: number; r: number | null }
export interface Projection {
  metric: string;
  unit: string;
  source: string;
  notes: string[];
  rows: MetricRow[];
  correlations?: Correlation[];
}

const strings = (v: unknown) => Array.isArray(v) && v.every((s) => typeof s === 'string');
const areas = new Set(boroughs.map((b) => b.toUpperCase()));
const count = (v: number) => Number.isSafeInteger(v) && v >= 0;

export function catalogue(raw: unknown): Dataset[] {
  const { datasets } = object<{ datasets: Dataset[] }>(raw);
  if (!Array.isArray(datasets) || datasets.some((d) => !d || typeof d.id !== 'string' ||
    [d.first, d.last, d.complete_through, d.scoped_from, d.grid_last, d.grid_scaled_through].some((s) => s != null && (typeof s !== 'string' || !validDay(s))) ||
    (d.first && d.last && d.first > d.last)) || new Set(datasets.map((d) => d.id)).size !== datasets.length)
    throw Error('Invalid source dates');
  return datasets;
}

export function projection(raw: unknown): Projection {
  const p = object<Projection>(raw);
  if (![p.metric, p.unit, p.source].every((s) => typeof s === 'string') || !strings(p.notes) ||
      !Array.isArray(p.rows) || p.rows.length > 500 || p.rows.some((r) => !r || !areas.has(r.area) ||
        typeof r.period !== 'string' || typeof r.series !== 'string' ||
        !(r.value === null || Number.isFinite(r.value)) || (r.base != null && !count(r.base)) ||
        (r.n != null && !count(r.n)) || (r.moe != null && (!Number.isFinite(r.moe) || r.moe < 0)) ||
        (r.partial != null && typeof r.partial !== 'boolean')) ||
      new Set(p.rows.map((r) => JSON.stringify([r.area, r.period, r.series]))).size !== p.rows.length ||
      (p.correlations != null && (!Array.isArray(p.correlations) || p.correlations.some((c) =>
        !areas.has(c.area) || !count(c.n) || !(c.r === null || (Number.isFinite(c.r) && Math.abs(c.r) <= 1))))))
    throw Error('Invalid borough projection');
  return p;
}
