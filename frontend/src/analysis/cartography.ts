import type { Feature, FeatureCollection, MultiPolygon, Polygon, Position } from 'geojson';

// Native code names the rendered geometry. A district number can be a navigation
// anchor for a reviewed CDTA crosswalk; it is never its statistical join key.
export type Area = Feature<MultiPolygon | Polygon, { borough: string; district: number | null; native?: string; name?: string }>;
export type Atlas = FeatureCollection<Area['geometry'], Area['properties']>;
export type XY = [number, number];
const polygons = (f: Area) =>
  f.geometry.type === 'Polygon' ? [f.geometry.coordinates] : f.geometry.coordinates;
const area = (ring: Position[]) =>
  Math.abs(ring.slice(1).reduce((sum, b, i) => sum + ring[i][0] * b[1] - b[0] * ring[i][1], 0));

/** A label point inside the largest public polygon. Never derived from service requests. */
export function interior(f: Area): XY {
  const rings = polygons(f).reduce((big, p) => (area(p[0]) > area(big[0]) ? p : big));
  const ys = rings[0].map((p) => p[1]);
  const y = (Math.min(...ys) + Math.max(...ys)) / 2;
  const xs: number[] = [];
  for (const ring of rings)
    for (let i = 1; i < ring.length; i++) {
      const [a, b] = [ring[i - 1], ring[i]];
      if (a[1] > y !== b[1] > y) xs.push(a[0] + ((y - a[1]) * (b[0] - a[0])) / (b[1] - a[1]));
    }
  xs.sort((a, b) => a - b);
  let best = 0;
  for (let i = 2; i + 1 < xs.length; i += 2) if (xs[i + 1] - xs[i] > xs[best + 1] - xs[best]) best = i;
  return [(xs[best] + xs[best + 1]) / 2, y];
}

/** Douglas–Peucker between locked junctions. Shared district vertices stay fixed. */
function coastline(points: XY[], locked: number[], tolerance: number) {
  const keep = new Set(locked);
  const work = locked.slice(1).map((b, i) => [locked[i], b]);
  while (work.length) {
    const [a, b] = work.pop()!;
    const [x, y] = points[a],
      dx = points[b][0] - x,
      dy = points[b][1] - y;
    let best = tolerance * tolerance,
      split = -1;
    for (let i = a + 1; i < b; i++) {
      const [u, v] = points[i];
      const t = Math.max(0, Math.min(1, ((u - x) * dx + (v - y) * dy) / (dx * dx + dy * dy || 1)));
      const dist = (u - x - t * dx) ** 2 + (v - y - t * dy) ** 2;
      if (dist > best) {
        best = dist;
        split = i;
      }
    }
    if (split >= 0) {
      keep.add(split);
      work.push([a, split], [split, b]);
    }
  }
  return keep.size < 4 ? points : points.filter((_, i) => keep.has(i));
}
/** North-up local equirectangular projection; same fit and grid for every layer on a plate. */
export function drawing(areas: Area[], width: number, height: number) {
  const aspect = Math.cos((40.7 * Math.PI) / 180);
  let west = Infinity,
    east = -Infinity,
    north = -Infinity,
    south = Infinity;
  for (const f of areas)
    for (const polygon of polygons(f))
      for (const p of polygon[0]) {
        west = Math.min(west, p[0]);
        east = Math.max(east, p[0]);
        north = Math.max(north, p[1]);
        south = Math.min(south, p[1]);
      }
  const k = Math.min((width - 40) / ((east - west) * aspect), (height - 40) / (north - south));
  const project = (p: Position): XY => [
    width / 2 + (p[0] - (east + west) / 2) * aspect * k,
    height / 2 + ((north + south) / 2 - p[1]) * k,
  ];
  const seen = new Set<string>(),
    shared = new Set<string>();
  const hasDistricts = areas.some((f) => f.properties.district !== null);
  for (const f of areas.filter((f) => !hasDistricts || f.properties.district !== null)) {
    const keys = new Set(polygons(f).flatMap((poly) => poly.flatMap((r) => r.map((p) => p.join(',')))));
    for (const key of keys) {
      if (seen.has(key)) shared.add(key);
      seen.add(key);
    }
  }
  // Generalize coastal detail at display scale, then snap every layer to one pixel grid.
  const path = (f: Area) =>
    polygons(f)
      .flatMap((poly) =>
        poly.map((r) => {
          const locked = r.flatMap((p, i) =>
            i === 0 || i === r.length - 1 || shared.has(p.join(',')) ? [i] : [],
          );
          const pts = coastline(r.map(project), locked, 1.65).map((p) => p.map(Math.round).join(','));
          return 'M' + pts.filter((p, i) => !i || pts[i - 1] !== p).join('L') + 'Z';
        }),
      )
      .join('');
  return { project, path };
}
export type Box = { x: number; y: number; w: number; h: number };
/** Place type around a fixed anchor. Never move the actual geographic symbol to fit text. */
export function placeLabel(
  x: number,
  y: number,
  w: number,
  h: number,
  width: number,
  height: number,
  taken: Box[],
  center: boolean,
): Box | null {
  const offsets = [
    ...(center ? [[-w / 2, -h / 2]] : []),
    [8, -h / 2],
    [-w - 8, -h / 2],
    [-w / 2, -h - 9],
    [-w / 2, 9],
    [8, -h - 5],
    [-w - 8, 6],
  ];
  for (const [dx, dy] of offsets) {
    const b = { x: x + dx, y: y + dy, w, h };
    if (b.x < 3 || b.x + w > width - 3 || b.y < 3 || b.y + h > height - 3) continue;
    if (
      taken.some(
        (a) => b.x < a.x + a.w + 2 && b.x + b.w + 2 > a.x && b.y < a.y + a.h + 2 && b.y + b.h + 2 > a.y,
      )
    )
      continue;
    taken.push(b);
    return b;
  }
  return null;
}
