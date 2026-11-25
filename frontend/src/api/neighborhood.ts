import type { MultiPolygon, Polygon } from 'geojson';
import { object } from './atlas';

export interface AreaBadge {
  code: string;
  name: string;
  count: number;
  geometry: Polygon | MultiPolygon;
  anchor: [number, number];
}
export interface AreaRead {
  items: AreaBadge[];
  coverage: { district_total: number; published: number; not_located: number | null };
}
export interface AreaDetail {
  code: string;
  name: string;
  count: number;
  leading_problem: string | null;
  closed_percent_band: number | null;
  median_hours: number | null;
}
export const areaRead = (v: unknown) => {
  const r = object<AreaRead>(v);
  if (
    !Array.isArray(r.items) ||
    !r.coverage ||
    r.items.some(
      (x) =>
        !/^\w{6}$/.test(x.code) ||
        !Number.isSafeInteger(x.count) ||
        x.count < 100 ||
        !x.anchor.every(Number.isFinite),
    )
  )
    throw Error();
  return r;
};
export const areaDetail = (v: unknown) => {
  const r = object<AreaDetail>(v);
  if (typeof r.name !== 'string' || !Number.isSafeInteger(r.count) || r.count < 100) throw Error();
  return r;
};
export const tractRead = (v: unknown) => object<{ items: (Polygon | MultiPolygon)[] }>(v);
export const spatialMode = (v: unknown) => object<{ local_review: boolean }>(v);
