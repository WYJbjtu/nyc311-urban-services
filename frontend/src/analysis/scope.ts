import { windowFor } from './dates';
import type { Snapshot } from '../api/snapshot';
import type { Params } from '../api/atlas';

export const boroughs = ['Manhattan', 'Bronx', 'Brooklyn', 'Queens', 'Staten Island'];
const limits = [12, 12, 18, 14, 3];
export function districtCodes(b: string) {
  const i = boroughs.findIndex((v) => v.toUpperCase() === b);
  return i < 0 ? [] : Array.from({ length: limits[i] }, (_, j) => String((i + 1) * 100 + j + 1));
}
export interface Scope {
  from: string;
  through: string;
  borough: string;
  district: string;
  category_label: string;
  agency_code: string;
  channel: string;
  status: string;
}
export function lastDay(month: string) {
  const d = new Date(month + 'T00:00:00Z');
  d.setUTCMonth(d.getUTCMonth() + 1, 0);
  return d.toISOString().slice(0, 10);
}
export function defaults(s: Snapshot): Scope {
  const m = s.edition?.months.at(-1);
  return {
    from: m ?? '',
    through: m ? lastDay(m) : '',
    borough: '',
    district: '',
    category_label: '',
    agency_code: '',
    channel: '',
    status: '',
  };
}
export function fromLink(s: Snapshot, query: string): Scope {
  const p = new URLSearchParams(query);
  const v = defaults(s);
  for (const k of Object.keys(v) as (keyof Scope)[]) if (p.has(k)) v[k] = p.get(k)!;
  return v;
}
export function apiParams(v: Scope, s: Snapshot): Params | null {
  const w = s.coverage && windowFor(v, s.localReview && v.district ? undefined : s.coverage);
  if (
    !w ||
    (v.borough && !boroughs.some((b) => b.toUpperCase() === v.borough)) ||
    (v.district && !districtCodes(v.borough).includes(v.district))
  )
    return null;
  const { from: _, through: __, ...rest } = v;
  return { ...w, ...rest };
}
export function href(page: string, v: Scope) {
  return `#/${page}?${new URLSearchParams(Object.entries(v).filter(([, val]) => val)).toString()}`;
}
export function fullMonth(m: string, v: Scope, s: Snapshot) {
  return !!s.edition?.months.includes(m) && v.from <= m && v.through >= lastDay(m);
}
export const partial = (v: Scope, s: Snapshot) =>
  !s.edition?.verified || !s.edition.months.includes(v.from.slice(0, 7) + '-01') ||
  !s.edition.months.includes(v.through.slice(0, 7) + '-01') ||
  s.edition.partial.some((m) => v.from <= lastDay(m) && v.through >= m);
