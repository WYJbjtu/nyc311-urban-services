import { useCallback } from 'react';
import { isObject, Unavailable } from './client';
import { useQuery } from './useQuery';

export type Kind = 'daily' | 'monthly' | 'yoy' | 'station' | 'bus' | 'profile' | 'reliability';
export type Metric = 'cjtp' | 'wait' | 'travel' | 'journey' | 'otp' | 'incidents' | 'major';
export type HistoryParams = {
  kind: Kind; mode?: string; route?: string; station?: string; day?: string; hour?: string;
  metric?: Metric; period?: string; start?: string; end?: string; borough?: string; district?: string;
  limit?: number; offset?: number;
};
export interface HistoryRow {
  value: number | null; date?: string; route?: string; station?: string | null; stations?: string[];
  complex_id?: string; name?: string; borough?: string; district?: number | null; transfers?: number | null;
  day?: 'weekday' | 'weekend'; hour?: number; average?: number | null; days?: number;
  prior?: number; change_pct?: number | null; period?: string; category?: string; population?: number | null;
  matched?: boolean; service?: string; route_ids?: string[]; observed_from?: string; observed_through?: string;
}
export interface History {
  kind: Kind; mode: string; edition: string; static_edition: string; metric: string;
  unit: 'rides' | 'minutes' | 'percent' | 'incidents'; better: 'higher' | 'lower' | null;
  first: string | null; last: string | null; citation: string; notes: string[]; rows: HistoryRow[];
  total: number; offset: number; limit: number; elapsed_ms: number;
  summary?: { value: number; prior: number; months: number; change_pct: number | null };
}
export interface HistoryStatus {
  available: boolean; edition: string; static_edition: string;
  sources: { id: string; name: string; first: string | null; last: string | null; raw_rows: number | null; rows: number;
    acquired: string | null; published: string | null; bytes: number | null; notes: string[] }[];
  matching: { kind: string; total: number; matched: number; unmatched: string[] }[];
  geography?: { checked: string; rail: number; intersections: number; samples: number; vertices: number } | null;
  queries: number; last_ms: number | null;
}
export interface LiveFeed {
  id: string; name: string; kind: 'trips' | 'alerts' | 'outages' | 'equipment';
  state: 'unchecked' | 'current' | 'stale' | 'untimed' | 'unavailable' | 'invalid' | 'rate_limited' | 'key_required';
  feed_time: string | null; retrieved: string | null; age_s: number | null; latency_ms: number | null;
  cache_hits: number; requests: number; bytes: number; cached: boolean;
}
export interface LiveResult {
  station: string | null; route: string | null; checked_at: string; feeds: LiveFeed[];
  arrivals: { feed: string; route: string; stop_id: string; trip_id: string; arrival: string | null;
    departure: string | null; track: string | null; direction: string | null }[];
  alerts: { feed: string; id: string; title: string; routes: string[]; stations: string[];
    effect: string; start: string | null; end: string | null }[];
  cancellations: { feed: string; route: string; trip_id: string; service_date: string | null }[];
  outages: { equipment: string; type: string; location: string; reason: string; estimated_return: string | null }[];
}
function params(filters: object) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) if (value != null && value !== '') query.set(key, String(value));
  return query.toString();
}
async function read<T>(path: string, signal: AbortSignal, arrays: string[]): Promise<T> {
  const response = await fetch('/api/v1/transit/' + path, { signal, cache: 'no-store' });
  if (response.status === 422) throw new Unavailable(path.startsWith('live') ?
    'Select a scheduled stop or an exact route before checking service.' : 'Check the dates, route and station. Not all sources support every filter.');
  if (response.status === 503) throw new Unavailable(path.startsWith('live') ?
    'Current reports unavailable. The scheduled network is still available.' : 'No verified edition for this series. See Data Status.');
  if (!response.ok) throw new Error('Transit evidence unavailable');
  const data: unknown = await response.json();
  if (!isObject(data) || arrays.some(k => !Array.isArray(data[k]))) throw new Error('Invalid evidence');
  return data as T;
}
export const historyStatus = (signal: AbortSignal) => read<HistoryStatus>('history/status', signal, ['sources', 'matching']);
export const liveStatus = (signal: AbortSignal) => read<{ feeds: LiveFeed[] }>('live/status', signal, ['feeds']);
export const checkLive = (station: string, route: string, refresh: boolean, signal: AbortSignal) =>
  read<LiveResult>('live?' + params({ station, route, refresh }), signal, ['feeds', 'arrivals', 'alerts', 'outages', 'cancellations']);
export function useHistory(filters: HistoryParams) {
  const query = params(filters);
  return useQuery(useCallback((signal: AbortSignal) => read<History>('history?' + query, signal, ['rows', 'notes']), [query]));
}
/** Use the last whole calendar month before an incomplete hourly partition. No seasonal extrapolation. */
export function recentMonth(status: HistoryStatus, bus: boolean) {
  const last = status.sources.find(s => s.id === (bus ? 'gxb3-akrn' : '5wq4-mkjj'))?.last;
  if (!last) return '';
  const day = new Date(last.slice(0, 10) + 'T12:00:00Z');
  if (!Number.isFinite(day.getTime())) return '';
  const next = new Date(day.getTime() + 86400000);
  if (next.getUTCDate() !== 1) day.setUTCDate(0);
  return day.toISOString().slice(0, 7);
}
/** Observation calendar since Jan 2025. OD queries accept complete months only. */
export function transitMonths(completeOnly = false) {
  const now = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', month: 'numeric', year: 'numeric' }).formatToParts();
  const field = (key: string) => Number(now.find(p => p.type === key)?.value);
  const length = (field('year') - 2025) * 12 + field('month') - Number(completeOnly);
  return Array.from({ length }, (_, i) => new Date(Date.UTC(2025, length - 1 - i, 1)).toISOString().slice(0, 7));
}
export function monthRange(month: string) {
  if (!/^\d{4}-\d\d$/.test(month)) return {};
  const [year, m] = month.split('-').map(Number);
  return { start: month + '-01', end: new Date(Date.UTC(year, m, 0)).toISOString().slice(0, 10) };
}
