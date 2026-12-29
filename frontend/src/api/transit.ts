import { replacement } from '../analysis/workspaceLinks';
import { isObject, Unavailable } from './client';

export type Mode = string;
export type Preference = 'fastest' | 'less_walking' | 'fewer_transfers';
export const MODES: Record<string, string> = {
  subway: 'Subway', sir: 'Staten Island Railway', bus: 'Bus', lirr: 'Long Island Rail Road', mnr: 'Metro-North', ferry: 'Ferry',
};
export const modeName = (mode: string) => mode === 'walk' ? 'Walk' : mode === 'place' ? 'Public place' : Object.hasOwn(MODES, mode) ? MODES[mode] : mode;
export interface Place {
  id: string; name: string; lon: number; lat: number; mode: Mode; routes: string[];
  district?: number; borough?: string; accessible?: string; complex?: string; complex_id?: string;
}
export interface Feed {
  feed: string; name: string; version: string; acquired: string; start: string; end: string;
  stops: number; routes: number; trips: number; stop_times: number; available: boolean; note: string;
}
export interface TransitStatus {
  edition: string; feeds: Feed[]; graph: Record<string, number | string>; default_date: string;
}
export interface Station extends Place {
  directions: string[]; transfers: string[]; feed: string; edition: string; entrances: number;
}
export interface SearchResults {
  places: Place[]; routes: { route: string; name: string; mode: Mode; feed: string }[];
}
export interface TransitLine { mode: Mode; route: string; points: number[][]; series?: string }
export interface TransitMap {
  patterns?: { ids: string[]; from: string; to: string; trips: number }[];
  places: Place[]; lines: TransitLine[]; entrances: { lon: number; lat: number; name: string }[]; note: string;
}
export interface Viewport { west: number; south: number; east: number; north: number; zoom: number }
export interface Leg extends TransitLine {
  from_id?: string; to_id?: string; trip_id?: string; service_date?: string;
  from_name: string; to_name: string; headsign: string; departure: string; arrival: string;
  minutes: number; wait_min: number; geometry: string;
}
export interface Journey {
  minutes: number; walk_min: number; wait_min: number; ride_min: number; transfers: number;
  departure: string; arrival: string; arrival_date: string; legs: Leg[];
}
export interface JourneyRequest {
  origin: string; destination: string; date?: string; time?: string; modes?: Mode[];
  preference?: Preference; max_transfers?: number; walk_m?: number; typical?: boolean;
}
export interface JourneyResults {
  origin: Place; destination: Place; date: string; time: string; edition: string; note: string; journeys: Journey[];
}
export interface CompareRequest extends Omit<JourneyRequest, 'origin'> {
  origins?: string[]; limit_min?: number; borough?: string;
}
export interface CommuteRow {
  origin: Place; area: string; min: number | null; median: number | null; max: number | null;
  transfers: number | null; within: boolean; samples: (number | null)[]; routes: string[];
}
export interface CompareResults {
  destination: Place; date: string; time: string; edition: string; note: string; checked: number; rows: CommuteRow[];
}
export type NetworkFilter = { mode?: string; route?: string; date?: string };
function params(options: object) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(options)) {
    if (value != null && String(value)) query.set(key, String(value));
  }
  return query;
}
export function transitLink(options: Partial<JourneyRequest> & NetworkFilter & { station?: string; alternative?: number; view?: string }) {
  return replacement(params({ metric: 'transit', ...options }).toString());
}
async function request<T>(path: string, signal: AbortSignal, fields: string[], query?: object, body?: JourneyRequest | CompareRequest) {
  const url = '/api/v1/transit/' + path + (query ? '?' + params(query) : '');
  const response = await fetch(url, { signal, ...(body ? {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  } : {}) });
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 503) throw new Unavailable('Transit coverage is unavailable. Check Data Status.');
    throw new Unavailable(isObject(data) && typeof data.detail === 'string' ? data.detail :
      'Check the place names, modes and service date, then try again.');
  }
  if (!isObject(data) || fields.some(key => !Array.isArray(data[key]))) throw Error('Invalid transit result');
  return data as T;
}
export const transitStatus = (signal: AbortSignal) => request<TransitStatus>('status', signal, ['feeds']);
export const searchTransit = (options: NetworkFilter & { q: string }, signal: AbortSignal) =>
  request<SearchResults>('search', signal, ['places', 'routes'], options);
export const stationTransit = (options: { id: string; date?: string }, signal: AbortSignal) =>
  request<Station>('station', signal, ['routes', 'transfers', 'directions'], options);
export const nearbyTransit = (options: { id: string; date?: string; mode?: string; radius?: number }, signal: AbortSignal) =>
  request<{ places: (Place & { distance_m: number })[] }>('nearby', signal, ['places'], options);
export const mapTransit = (options: NetworkFilter & Viewport, signal: AbortSignal) =>
  request<TransitMap>('map', signal, ['places', 'lines', 'entrances'], options);
export const journeyTransit = (body: JourneyRequest, signal: AbortSignal) =>
  request<JourneyResults>('journey', signal, ['journeys'], undefined, body);
export const compareTransit = (body: CompareRequest, signal: AbortSignal) =>
  request<CompareResults>('compare', signal, ['rows'], undefined, body);
