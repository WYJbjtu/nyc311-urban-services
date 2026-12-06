import type { MultiPolygon, Polygon } from 'geojson';
import { object } from './atlas';

export interface Boundary {
  code: string;
  name: string;
  geometry: Polygon | MultiPolygon;
  anchor: [number, number];
}
export interface Marker {
  code: string;
  count: number;
}
type Availability = 'complete' | 'partial' | 'unavailable';
export interface AreaRead {
  items: Marker[];
  coverage: {
    availability: Availability;
    district_total: number | null;
    published: number | null;
    not_located: number | null;
  };
}
export interface AreaDetail extends Marker {
  name: string;
  availability: Exclude<Availability, 'unavailable'>;
  leading_problem: string | null;
  closed_percent_band: number | null;
  median_hours: number | null;
}
const published = (x: Marker) =>
  /^[A-Z]{2}\d{4}$/.test(x.code) && Number.isSafeInteger(x.count) && x.count >= 100;
export const areaRead = (v: unknown) => {
  const r = object<AreaRead>(v);
  if (
    !Array.isArray(r.items) ||
    !r.items.every(published) ||
    !['complete', 'partial', 'unavailable'].includes(r.coverage?.availability)
  )
    throw Error();
  return r;
};
export const boundariesRead = (v: unknown) => {
  const r = object<{ items: Boundary[] }>(v);
  if (!Array.isArray(r.items) || !r.items.every((x) => x.anchor?.every(Number.isFinite) && x.geometry))
    throw Error();
  return r;
};
export const areaDetail = (v: unknown) => {
  const r = object<AreaDetail>(v);
  if (typeof r.name !== 'string' || !published(r) || !['complete', 'partial'].includes(r.availability))
    throw Error();
  return r;
};
export const tractRead = (v: unknown) => object<{ items: (Polygon | MultiPolygon)[] }>(v);
export const spatialMode = (v: unknown) => object<{ local_review: boolean }>(v);
