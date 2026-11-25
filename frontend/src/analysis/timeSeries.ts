import type { Snapshot } from '../api/snapshot';
import type { Group } from '../api/atlas';
import type { Scope } from './scope';
export type Grain = 'daily' | 'weekly' | 'monthly';
export interface Bucket {
  start: string;
  from: string;
  through: string;
  count: number | null;
  partial: boolean;
}
const DAY = 86400000;
const stamp = (s: string) => Date.parse(s + 'T00:00:00Z');
const day = (n: number) => new Date(n).toISOString().slice(0, 10);
export const spanDays = (v: Scope) => 1 + (stamp(v.through) - stamp(v.from)) / DAY;
export const preferredGrain = (v: Scope) => (spanDays(v) <= 45 ? 'daily' : 'weekly');
/** Dates here are calendar ordinals, not timezone conversions of request timestamps. */
export function buckets(rows: Group[], grain: Grain, v: Scope, s: Snapshot): Bucket[] {
  const first = stamp(v.from),
    last = stamp(v.through);
  const counts = new Map(rows.map((r) => [r.label, r.count]));
  const out: Bucket[] = [];
  let t =
    grain === 'monthly'
      ? stamp(v.from.slice(0, 7) + '-01')
      : grain === 'weekly'
        ? first - ((new Date(first).getUTCDay() + 6) % 7) * DAY
        : first;
  while (t <= last) {
    const date = new Date(t);
    const next =
      grain === 'monthly'
        ? Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 1)
        : t + (grain === 'weekly' ? 7 : 1) * DAY;
    const a = Math.max(first, t),
      b = Math.min(last, next - DAY);
    let covered = !!s.edition?.verified;
    for (let i = a; i <= b && covered; i += DAY)
      covered = !!s.edition?.months.includes(day(i).slice(0, 7) + '-01');
    out.push({
      start: day(t),
      from: day(a),
      through: day(b),
      count: counts.get(day(t)) ?? (covered ? 0 : null),
      partial: !covered || a !== t || b !== next - DAY,
    });
    t = next;
  }
  return out;
}
