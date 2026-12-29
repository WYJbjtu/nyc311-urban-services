import type { TransitEvidence } from '../api/assistant';
import { MODES, transitLink } from '../api/transit';
import { quickLink } from './candidateAreas';
import { boroughs, lastDay } from './scope';

// Never navigate to a receipt URL verbatim (older receipts target the map).
// Copy public stop IDs only, not search text, coordinates or the other query values.
const isStop = (id: string | null): id is string => !!id &&
  /^(?:subway|lirr|mnr|ferry|siferry|bronx|brooklyn|manhattan|queens|staten|mtabs|place):[\w.-]{1,100}$/.test(id);

export function commuteLink(result: TransitEvidence, index: number) {
  const row = result.rows[index];
  if (!row.link) return null;
  const params = new URLSearchParams(row.link.split('?')[1]);
  const origin = params.get('origin'), destination = params.get('destination');
  if (!isStop(origin) || !isStop(destination)) return null;
  const { time, modes, max_transfers, walk_m, preference, typical, date, limit_min, operation } = result.query;
  return quickLink({ destination, origins: [origin], date: result.date, time, modes, max_transfers, walk_m,
    preference, typical: typical ?? !date, limit_min: operation === 'compare' ? limit_min : undefined });
}

export function stationLink(row: TransitEvidence['rows'][number], result: TransitEvidence) {
  const stop = row.stop_id ?? new URLSearchParams(row.link.split('?')[1]).get('station');
  const station = isStop(stop) ? stop : undefined;
  if (result.query.operation === 'live') {
    // This only fills the service check; the user chooses when to contact the operator.
    const route = result.query.route;
    if (route && !/^[\w .-]{1,60}$/.test(route)) return null;
    return station || route ? transitLink({ station, route, view: 'live' }) : null;
  }
  return station ? transitLink({ station, date: result.date }) : null;
}

// Preserve the actually observed window, even for relative periods. Do not
// replace a radius or ambiguous station scope with a citywide comparison.
export function historyLink(result: TransitEvidence) {
  const { kind, origin, station, route, metric, day, hour, borough, period } = result.query;
  const mode = result.rows[0]?.mode;
  if (!kind || origin || !mode || !Object.hasOwn(MODES, mode) || !result.date) return null;
  const [first, last = first] = result.date.split(' – ');
  const start = first.length === 7 ? first + '-01' : first;
  const end = last.length === 7 ? lastDay(last + '-01') : last;
  const params = new URLSearchParams({ metric: 'transit', view: 'history', kind, mode, start, end });
  if (route) {
    if (route.length > 250 || !/^[\w .+,-]+$/.test(route)) return null;
    params.set('route', route);
  }
  if (station) {
    const ids = new Set(result.rows.map(r => r.stop_id).filter(Boolean));
    const id = ids.size === 1 ? [...ids][0] : station;
    if (!id || !/^subway:[a-z\d]+$/i.test(id)) return null;
    params.set('station', id);
  }
  if (borough && boroughs.some(b => b.toUpperCase() === borough)) params.set('borough', borough);
  if (day) params.set('day', day);
  if (hour != null) params.set('hour', String(hour));
  if (kind === 'reliability') {
    if (metric) params.set('indicator', metric);
    if (period) params.set('period', period);
  }
  return '#/quick-analysis?' + params;
}
