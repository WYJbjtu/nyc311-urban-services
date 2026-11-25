import type { Scope } from './scope';
import { lastDay } from './scope';

export function supportedMonth(v: Scope, months: string[]) {
  return (
    months.includes(v.from) &&
    v.through === lastDay(v.from) &&
    !v.category_label &&
    !v.status &&
    !v.channel &&
    !v.agency_code &&
    !!v.district
  );
}
export const tractZoom = (zoom: number, visible: boolean) => zoom >= (visible ? 15 : 16);

// Greedy labels in selected-first, then descending volume order; no count is merged or moved.
export function labelPositions<T extends { x: number; y: number }>(points: T[]) {
  const placed: T[] = [];
  for (const p of points)
    if (!placed.some((q) => Math.abs(p.x - q.x) < 64 && Math.abs(p.y - q.y) < 34)) placed.push(p);
  return placed;
}
