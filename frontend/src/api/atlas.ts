import { useCallback } from 'react';
import { numberLabel, t } from '../i18n';
import { getJson, isObject } from './client';
import { useQuery } from './useQuery';

export interface Group {
  label: string | null;
  secondary: string | null;
  count: number;
  district: number | null;
}
export interface Stats {
  count: number;
  closed: number;
  eligible: number;
  missing_close: number;
  negative: number;
  other_status: number;
  over_year: number;
  hours: number | null;
  closed_percent: number | null;
}
export interface Region extends Stats {
  label: string | null;
  district: number | null;
}
export interface Regions {
  total: Stats;
  items: Region[];
}
export interface Profile {
  problems: Group[];
  agencies: Group[];
  trends: Group[];
}
export interface RequestRow {
  request_id: string;
  external_request_id: string;
  category_label: string | null;
  problem_detail: string | null;
  detail_withheld: boolean;
  district: number | null;
  administrative_area: string | null;
  agency_code: string | null;
  agency_display_name: string | null;
  created_at: string | null;
  closed_at: string | null;
  status: string | null;
  submission_channel: string | null;
  reported_agency_name?: string | null;
  resolution_action_updated_at?: string | null;
}
export interface Page {
  items: RequestRow[];
  next_cursor: string | null;
}
export interface Options {
  statuses: string[];
  channels: string[];
  agencies: string[];
}
export type Params = Record<string, string>;
export const format = (v: number) => numberLabel(v);
export const text = (v: string | null | undefined) => v ?? t('Not reported');
export const wall = (v: string | null | undefined) => v?.replace('T', ' ') ?? t('Not recorded');
export function useApi<T>(route: string, params: Params, decode: (v: unknown) => T) {
  const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '')).toString();
  return useQuery(
    useCallback(
      (signal: AbortSignal) => getJson(`/api/v1/${route}`, signal, decode, new URLSearchParams(qs)),
      [route, qs, decode],
    ),
  );
}
export function object<T>(v: unknown): T {
  if (!isObject(v)) throw Error('Invalid object');
  return v as T;
}
const valid = (ok: boolean) => {
  if (!ok) throw Error('Invalid API response');
};
const count = (n: unknown) => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0;
const label = (s: unknown) => s === null || typeof s === 'string';
const district = (d: unknown) => d === null || count(d);
function array<T>(x: unknown, decode: (v: unknown) => T) {
  if (!Array.isArray(x)) throw Error('Invalid rows');
  return x.map(decode);
}
function group(v: unknown) {
  const r = object<Group>(v);
  valid(count(r.count) && label(r.label) && label(r.secondary) && district(r.district));
  return r;
}
export const groupRows = (v: unknown) => array(object<{ items: unknown }>(v).items, group);
export function stats(v: unknown) {
  const s = object<Stats>(v);
  valid(
    [s.count, s.closed, s.eligible, s.over_year, s.missing_close, s.negative, s.other_status].every(
      count,
    ) &&
      s.closed + s.other_status === s.count &&
      s.eligible + s.negative + s.missing_close === s.closed &&
      (s.eligible ? Number.isFinite(s.hours) : s.hours === null) &&
      (s.count ? Number.isFinite(s.closed_percent) : s.closed_percent === null),
  );
  return s;
}
function duration(v: unknown) {
  const r = object<Stats & { label: string | null }>(v);
  stats(v);
  valid(label(r.label));
  return r;
}
export const durationRows = (v: unknown) => array(object<{ items: unknown }>(v).items, duration);
export function regions(v: unknown) {
  const r = object<Regions>(v);
  return {
    total: stats(r.total),
    items: array(r.items, (x) => {
      duration(x);
      const s = object<Region>(x);
      valid(district(s.district));
      return s;
    }),
  };
}
export function profile(v: unknown) {
  const r = object<Profile>(v);
  return {
    problems: array(r.problems, group),
    agencies: array(r.agencies, group),
    trends: array(r.trends, group),
  };
}
export function record(v: unknown) {
  const r = object<RequestRow>(v);
  valid(
    typeof r.request_id === 'string' &&
      /^\d+$/.test(r.request_id) &&
      typeof r.external_request_id === 'string' &&
      typeof r.detail_withheld === 'boolean' &&
      district(r.district) &&
      [
        r.category_label,
        r.problem_detail,
        r.administrative_area,
        r.agency_code,
        r.agency_display_name,
        r.created_at,
        r.closed_at,
        r.status,
        r.submission_channel,
      ].every(label),
  );
  return r;
}
export function page(v: unknown) {
  const r = object<Page>(v);
  valid(label(r.next_cursor));
  return { items: array(r.items, record), next_cursor: r.next_cursor };
}
export function options(v: unknown) {
  const r = object<Options>(v);
  valid(
    [r.agencies, r.statuses, r.channels].every(
      (xs) => Array.isArray(xs) && xs.every((x) => typeof x === 'string'),
    ),
  );
  return r;
}
