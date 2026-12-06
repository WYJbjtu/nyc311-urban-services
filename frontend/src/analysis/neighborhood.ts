import type { Scope } from './scope';

// Date validation and the inclusive → exclusive conversion belong to apiParams.
export function supportedFilters(v: Scope) {
  return (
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
