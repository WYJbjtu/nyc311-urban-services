import { validDay, windowFor, type Coverage } from '../analysis/dates';
import { boroughs } from '../analysis/scope';
import { isObject } from './client';

export const variables = ['TAVG', 'TMAX', 'TMIN', 'PRCP', 'SNOW', 'SNWD'] as const;
export type Variable = typeof variables[number];
const networks = ['NOAA GHCN-Daily', 'NOAA NOS CO-OPS', 'IEM NY_ASOS'] as const;
const origins = ['landmark', 'district_centroid', 'borough_centroid', 'city_reference'] as const;
export interface Station {
  id: string; network?: typeof networks[number]; name: string; lat: number; lon: number; borough: string | null;
  distance_km: number; days: Record<Variable, number>; derived: number;
}
export interface Series {
  label: string; method: 'station' | 'proxy' | 'mean' | 'idw' | 'grid';
  members: { id: string; distance_km: number | null }[];
  fit_excluded_dates?: string[];
  points: { date: string; value: number | null; count: number | null; contributors: number; derived: number; ids?: string[] }[];
}
export interface Facts {
  label: string; series: number | null; lag: number | null; metrics: Record<string, number | null>;
}
export interface StudyResult {
  id: string;
  distance_origin?: typeof origins[number] | null;
  query: {
    operation: 'coverage' | 'summary' | 'compare' | 'association' | 'sensitivity';
    start: string; end_inclusive: string; variable: Variable; grain: 'day' | 'week'; categories: string[];
    exclude?: string[]; agencies?: string[]; common_dates?: boolean; min_coverage?: number;
  };
  stations: Station[]; series: Series[]; rows: Facts[]; notes: string[];
}

// Calendar arithmetic on ISO labels, not a claim that either source uses UTC days.
export const calendarDay = (date: string) => Date.parse(date) / 86_400_000;
export const dayCount = (q: StudyResult['query']) => calendarDay(q.end_inclusive) - calendarDay(q.start) + 1;
const natural = (x: number) => Number.isSafeInteger(x) && x >= 0;
const distance = (x: number) => Number.isFinite(x) && x >= 0;
const named = (x: unknown) => typeof x === 'string' && x.trim().length > 0;
const strings = (x: unknown) => Array.isArray(x) && x.every(named);

function validStation(s: Station, days: number) {
  return named(s.id) && /^[A-Z0-9]{11}$/.test(s.id) && named(s.name) &&
    (s.network === undefined || networks.includes(s.network)) &&
    Number.isFinite(s.lat) && s.lat >= 40 && s.lat <= 42 && Number.isFinite(s.lon) && s.lon >= -75 && s.lon <= -73 &&
    (s.borough === null || (boroughs.some(b => b.toUpperCase() === s.borough) && s.distance_km === 0)) &&
    distance(s.distance_km) && s.distance_km <= 30.001 && isObject(s.days) && variables.every(k => natural(s.days[k]) && s.days[k] <= days) &&
    natural(s.derived) && s.derived <= s.days.TAVG;
}

function validSeries(s: Series, ids: Set<string>, q: StudyResult['query']) {
  // County grid estimates have no station identities, station-days or distances.
  const grid = s.method === 'grid';
  if (!named(s.label) || !['station', 'proxy', 'mean', 'idw', 'grid'].includes(s.method) ||
      !Array.isArray(s.members) || !Array.isArray(s.points) || (grid !== (s.members.length === 0)) ||
      (grid && (!['TAVG', 'PRCP'].includes(q.variable) || !['summary', 'association'].includes(q.operation))) ||
      new Set(s.members.map(m => m.id)).size !== s.members.length ||
      !s.members.every(m => ids.has(m.id) && (m.distance_km === null || distance(m.distance_km))) ||
      (['station', 'proxy'].includes(s.method) && s.members.length > 1)) return false;
  const step = q.grain === 'week' ? 7 : 1;
  const temp = q.variable.startsWith('T');
  const members = new Set(s.members.map(m => m.id));
  // Every calendar bucket must be present, including gaps and incomplete edge weeks.
  const offset = step === 7 ? (new Date(q.start).getUTCDay() + 6) % 7 : 0;
  const first = calendarDay(q.start) - offset;
  if (s.points.length !== Math.ceil((dayCount(q) + offset) / step)) return false;
  if (s.fit_excluded_dates !== undefined) {
    const available = new Set(s.points.filter(p => p.value !== null).map(p => p.date));
    if (!Array.isArray(s.fit_excluded_dates) || new Set(s.fit_excluded_dates).size !== s.fit_excluded_dates.length ||
        !s.fit_excluded_dates.every(d => available.has(d))) return false;
  }
  return s.points.every((p, i) => {
    return typeof p.date === 'string' && validDay(p.date) && calendarDay(p.date) === first + i * step &&
      (p.count === null || natural(p.count)) && natural(p.contributors) && p.contributors <= members.size &&
      (p.ids === undefined || (Array.isArray(p.ids) && p.ids.length === p.contributors &&
        new Set(p.ids).size === p.ids.length && p.ids.every(id => members.has(id)))) &&
      natural(p.derived) && p.derived <= step * p.contributors && (q.variable === 'TAVG' || !p.derived) &&
      (p.value === null || ((grid || p.contributors > 0) && Number.isFinite(p.value) &&
        (temp ? Math.abs(p.value) <= 100 : p.value >= 0)));
  });
}

function validPeriod(m: Facts['metrics'], q: StudyResult['query']) {
  // Before Phase 2B a summary could contain only per-bin statistics.
  if (!('calendar_days' in m)) return !['daily_n', 'daily_sum_mm', 'daily_mean', 'missing_days', 'partial_weeks', 'edge_days'].some(k => k in m);
  const n = m.daily_n;
  if (m.calendar_days !== dayCount(q) || n == null || !natural(n) || n > m.calendar_days ||
      m.missing_days !== m.calendar_days - n || (n ? !Number.isFinite(m.daily_mean) : m.daily_mean !== null)) return false;
  const additive = ['PRCP', 'SNOW'].includes(q.variable);
  if (additive ? (n ? m.daily_sum_mm == null || m.daily_sum_mm < 0 : m.daily_sum_mm !== null) : 'daily_sum_mm' in m) return false;
  if (q.grain !== 'week') return !('partial_weeks' in m || 'edge_days' in m);
  const offset = (new Date(q.start).getUTCDay() + 6) % 7;
  const first = offset ? Math.min(7 - offset, m.calendar_days) : 0;
  const last = (m.calendar_days - first) % 7;
  return m.edge_days === first + last && m.partial_weeks === Number(first > 0) + Number(last > 0);
}

function validRow(row: Facts, series: number, q: StudyResult['query']) {
  return named(row.label) && (row.series === null || (natural(row.series) && row.series < series)) &&
    (row.lag === null || Number.isSafeInteger(row.lag)) && isObject(row.metrics) && validPeriod(row.metrics, q) &&
    Object.entries(row.metrics).every(([key, value]) => value === null || (Number.isFinite(value) &&
      (!['pearson', 'spearman'].includes(key) || Math.abs(value) <= 1) && (key !== 'n' || natural(value))));
}

/** A chart must be reproducible from typed evidence, never parsed from provider prose. */
export function validStudies(studies: StudyResult[], bounds?: Coverage) {
  if (!Array.isArray(studies) || new Set(studies.map(s => s.id)).size !== studies.length) return false;
  return studies.every(({ id, query: q, stations, series, rows, notes, distance_origin }) => {
    if ((distance_origin != null && !origins.includes(distance_origin)) || !/^W[1-9]\d*$/.test(id) || !q || !['coverage', 'summary', 'compare', 'association', 'sensitivity'].includes(q.operation) ||
        !variables.includes(q.variable) || !['day', 'week'].includes(q.grain) || !strings(q.categories) || !strings(notes) ||
        (q.exclude !== undefined && !strings(q.exclude)) || (q.agencies !== undefined && !strings(q.agencies)) ||
        (q.common_dates !== undefined && typeof q.common_dates !== 'boolean') ||
        (q.min_coverage !== undefined && !(Number.isFinite(q.min_coverage) && q.min_coverage >= 0 && q.min_coverage <= 1)) ||
        !windowFor({ from: q.start, through: q.end_inclusive }, bounds) ||
        !Array.isArray(stations) || !Array.isArray(series) || !Array.isArray(rows)) return false;
    const ids = new Set(stations.map(s => s.id));
    return ids.size === stations.length && stations.every(s => validStation(s, dayCount(q))) &&
      series.every(s => validSeries(s, ids, q)) && rows.every(r => validRow(r, series.length, q));
  });
}
