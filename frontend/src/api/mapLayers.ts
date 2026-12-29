import { useCallback } from 'react';
import { localReview, resolution, scopeOf, sourceOf, type View } from '../analysis/atlasLayers';
import { apiParams, boroughs, districtCodes, partial } from '../analysis/scope';
import { nameOf } from '../analysis/research';
import type { Area, Atlas } from '../analysis/cartography';
import { groupRows, object, regions, type Params, type Stats } from './atlas';
import { getJson } from './client';
import { boundariesRead, type Boundary } from './neighborhood';
import { projection } from './research';
import type { Snapshot } from './snapshot';
import { useQuery } from './useQuery';

export interface MapRow {
  code: string; name: string; borough: string | null; value: number | null; partial?: boolean;
  n?: number | null; base?: number | null; moe?: number | null; lat?: number; lon?: number;
  stats?: Stats;
}
export interface MapData {
  rows: MapRow[]; source: string; unit: string; notes: string[];
  parent?: MapRow; cityCount?: number;
}
export type SurveyBoundary = Boundary & { district: number; borough: string };
export function decodeLayer(raw: unknown): MapData {
  const data = object<MapData>(raw);
  if (typeof data.source !== 'string' || typeof data.unit !== 'string' || !Array.isArray(data.notes) ||
    !data.notes.every(s => typeof s === 'string') || !Array.isArray(data.rows) || data.rows.length > 240 ||
    data.rows.some(r => !r?.code || typeof r.name !== 'string' || typeof r.code !== 'string' ||
      (r.value !== null && !Number.isFinite(r.value)) || (r.partial != null && typeof r.partial !== 'boolean') ||
      (r.borough !== null && !boroughs.some(b => b.toUpperCase() === r.borough)) ||
      [r.base, r.n, r.moe].some(n => n != null && (!Number.isFinite(n) || n < 0)) ||
      ((r.lat != null || r.lon != null) && !(r.lat! > 40 && r.lat! < 42 && r.lon! > -75 && r.lon! < -73))) ||
    new Set(data.rows.map(r => r.code)).size !== data.rows.length) throw Error('Invalid map layer');
  return data;
}
export function categories(raw: unknown) {
  const data = object<{ categories: string[] }>(raw);
  if (!Array.isArray(data.categories) || data.categories.some(s => typeof s !== 'string')) throw Error();
  return data.categories;
}
export function surveyShapes(raw: unknown) {
  const rows = boundariesRead(raw).items as SurveyBoundary[];
  if (!rows.length || rows.some(r => !districtCodes(r.borough).includes(String(r.district)) || !/^[A-Z]{2}\d{2}$/.test(r.code))) throw Error();
  return rows;
}
export function surveyAtlas(geo: Atlas, shapes: SurveyBoundary[]): Atlas {
  return { type: 'FeatureCollection', features: [
    ...geo.features.filter(f => f.properties.district === null),
    ...shapes.map((r): Area => ({ type: 'Feature', geometry: r.geometry,
      properties: { borough: r.borough, district: r.district, native: r.code, name: r.name } })),
  ] };
}
export const areaCode = ({ properties: p }: Area) => p.native ?? String(p.district ?? p.borough);
const query = <T,>(path: string, p: Params, decode: (v: unknown) => T, signal: AbortSignal) =>
  getJson(`/api/v1/${path}`, signal, decode, new URLSearchParams(Object.entries(p).filter(([, val]) => val)));

async function requests(v: View, snapshot: Snapshot, signal: AbortSignal): Promise<MapData> {
  const { start, end } = apiParams(scopeOf(v), snapshot)!;
  const p = { start, end, category_label: v.category_label };
  const [data, counts] = await Promise.all([
    query('atlas/regions', { ...p, borough: v.borough }, regions, signal),
    v.borough ? query('atlas/groups/areas', p, groupRows, signal) : null,
  ]);
  const incomplete = partial(v, snapshot);
  const row = (code: string, name: string, stats?: Stats): MapRow => ({ code, name, stats,
    borough: v.borough || code || null, partial: incomplete,
    value: v.metric === 'hours' ? stats?.hours ?? null : v.metric === 'closed' ? stats?.closed_percent ?? null :
      stats?.count || (incomplete ? null : 0) });
  const rows = v.borough ? districtCodes(v.borough).map(d =>
    row(d, `District ${Number(d) % 100}`, data.items.find(i => String(i.district) === d))) :
    boroughs.map(b => row(b.toUpperCase(), b, data.items.find(i => i.label === b.toUpperCase())));
  return { rows, source: 'NYC Open Data · 311', unit: v.metric === 'hours' ? 'hours' : v.metric === 'closed' ? '% closed' : 'requests',
    parent: row(v.borough, nameOf(v.borough) || 'New York City', data.total),
    cityCount: counts?.reduce((a, b) => a + b.count, 0),
    notes: ['Created in New York local time. Exact category labels. City totals include records without a named borough.',
      'Median closure uses nonnegative recorded wall-clock hours on eligible closed requests. Recent cohorts may still be open.',
      ...(localReview(v) ? ['Neighborhood counts include only the selected reported district within each NTA.'] : [])] };
}
export const singleMonth = (v: View) => v.from.slice(0, 7) === v.through.slice(0, 7);
export const marketParams = (v: View) => ({ metric: v.metric, month: v.through.slice(0, 7), bedrooms: v.bedrooms });
async function load(v: View, snapshot: Snapshot, signal: AbortSignal): Promise<MapData> {
  const { metric, from: start, through: end } = v;
  const level = resolution(v), source = sourceOf(metric);
  if (['requests', 'closed', 'hours'].includes(metric)) return requests(v, snapshot, signal);
  if (source === '311' || (source === 'weather' && level !== 'station') || (source === 'rental' && !singleMonth(v))) {
    const data = await query('research/metrics', { metric, start, end, grain: 'borough', category: v.category_label }, projection, signal);
    if (metric !== data.metric || !data.rows.every(r => r.series === metric)) throw Error();
    return { ...data, rows: data.rows.map(r => ({ ...r, name: nameOf(r.area), code: r.area, borough: r.area })) };
  }
  const params: Params = source === 'acs' ? { metric, vintage: v.vintage } : source === 'hpd' ?
    { metric, start, end, severity: v.severity, category: v.category } : source === 'rental' ?
      marketParams(v) : { metric, start, end };
  const read = (level: string) => query('research/map', { ...params, level }, decodeLayer, signal);
  const [data, broader] = await Promise.all([read(level), level === 'district' || level === 'cdta' ? read('borough') : null]);
  if (level === 'station' && data.rows.some(r => r.lat == null || r.lon == null)) throw Error();
  return { ...data, parent: broader?.rows.find(r => r.code === v.borough) };
}

export function useLayer(v: View, snapshot: Snapshot, valid: boolean) {
  // Going from a plate to a street detail doesn't change the comparison population.
  const key = JSON.stringify({ ...v, district: '' });
  return useQuery(useCallback((signal: AbortSignal) => valid ? load(JSON.parse(key), snapshot, signal) : Promise.resolve(null),
    [key, snapshot, valid]));
}
