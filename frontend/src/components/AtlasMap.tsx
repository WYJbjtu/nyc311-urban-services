import { lazy, useCallback, useEffect, useState } from 'react';
import { boroughs, districtCodes, type Scope } from '../analysis/scope';
import type { Area, Atlas } from '../analysis/cartography';
import type { Params, Region } from '../api/atlas';
import { SchematicMap } from './SchematicMap';
import { locale, t } from '../i18n';
const NeighborhoodMap = lazy(() => import('./NeighborhoodMap').then(m => ({ default: m.NeighborhoodMap })));
const LocalMap = lazy(() => import('./LocalMap').then(m => ({ default: m.LocalMap })));

export type Layer = 'Request volume' | 'Currently closed' | 'Median closure';
const missing = '#b8b8b6';
function scale(layer: Layer, items?: Region[]) {
  if (layer === 'Currently closed')
    return {
      breaks: [75, 90, 98],
      labels: ['<75%', '75–<90%', '90–<98%', '98–100%'],
      colors: ['#e0e6f0', '#a8c1d6', '#729bb9', '#416783'],
    };
  if (layer === 'Median closure')
    return {
      breaks: [1, 12, 48],
      labels: ['<1 h', '1–<12 h', '12–<48 h', '48+ h'],
      colors: ['#f1e5cd', '#d5ba8e', '#b18659', '#835c3a'],
    };
  const pos =
    items
      ?.filter((r) => r.district !== null || boroughs.some((b) => b.toUpperCase() === r.label))
      .map((r) => r.count)
      .filter((n) => n > 1)
      .sort((a, b) => a - b) ?? [];
  const breaks = pos.length
    ? [...new Set([1, ...[0.25, 0.5, 0.75].map((f) => pos[Math.floor(pos.length * f)])])]
    : [1, 1000, 10000, 50000];
  const labels = [
    '0',
    ...breaks.map((b, i) =>
      breaks[i + 1]
        ? `${b.toLocaleString(locale())}–${(breaks[i + 1] - 1).toLocaleString(locale())}`
        : b.toLocaleString(locale()) + '+',
    ),
  ];
  return { breaks, labels, colors: ['#faf9f4', '#d6e2d5', '#a7c6ad', '#7aaa96', '#548777'] };
}
export function shade(layer: Layer, value: number | null, items?: Region[]) {
  if (value === null) return missing;
  const s = scale(layer, items);
  return s.colors[s.breaks.filter((n) => value >= n).length];
}
export function Legend({ layer, items }: { layer: Layer; items?: Region[] }) {
  const s = scale(layer, items);
  return (
    <div className="legend" aria-label={t('{layer} legend', { layer: t(layer) })}>
      {[...s.labels, 'Unavailable'].map((label, i) => (
        <span key={label}>
          <i style={{ background: i === s.labels.length ? missing : s.colors[i] }} />
          {t(label)}
        </span>
      ))}
    </div>
  );
}
export async function shapes(signal: AbortSignal): Promise<Atlas> {
  const r = await fetch('/geography/nyc-districts.geojson', { signal });
  if (!r.ok) throw Error();
  const atlas: Atlas = await r.json();
  if (
    atlas.type !== 'FeatureCollection' ||
    atlas.features.length !== 64 ||
    atlas.features.some(
      (f) =>
        !['Polygon', 'MultiPolygon'].includes(f.geometry.type) ||
        !boroughs.some((b) => b.toUpperCase() === f.properties.borough) ||
        (f.properties.district !== null &&
          !districtCodes(f.properties.borough).includes(String(f.properties.district))),
    )
  )
    throw Error();
  return atlas;
}
function DistrictMap(props: Parameters<typeof LocalMap>[0] & { localReview: boolean }) {
  const selected = props.geo.features.find((f) => String(f.properties.district) === props.v.district)!;
  return props.localReview ? (
    <NeighborhoodMap {...props} selected={selected} color={props.fill(selected)} />
  ) : (
    <LocalMap {...props} key={JSON.stringify(props.v)} />
  );
}
export function AtlasMap({
  v,
  p,
  items,
  complete,
  localReview,
  layer,
  select,
}: {
  v: Scope;
  p: Params;
  items: Region[] | undefined;
  complete: boolean;
  localReview: boolean;
  layer: Layer;
  select: (b: string, d: string) => void;
}) {
  const [geo, setGeo] = useState<Atlas>();
  const [error, fail] = useState(false),
    [retry, reload] = useState(0);
  useEffect(() => {
    const ac = new AbortController();
    fail(false);
    shapes(ac.signal).then(
      (g) => {
        if (!ac.signal.aborted) setGeo(g);
      },
      () => {
        if (!ac.signal.aborted) fail(true);
      },
    );
    return () => ac.abort();
  }, [retry]);
  const fill = useCallback(
    (f: Area) => {
      const { district, borough } = f.properties;
      const r = items?.find((x) => (district === null ? x.label === borough : x.district === district));
      const value = r
        ? layer === 'Request volume'
          ? r.count
          : layer === 'Currently closed'
            ? r.closed_percent
            : r.hours
        : items && complete && layer === 'Request volume'
          ? 0
          : null;
      return shade(layer, value, items);
    },
    [layer, items, complete],
  );
  if (error)
    return (
      <div className="sheet" role="alert">
        {t('Boundaries unavailable. Use the region selectors.')}{' '}
        <button onClick={() => reload((i) => i + 1)}>{t('Retry boundaries')}</button>
      </div>
    );
  if (!geo)
    return (
      <div className="sheet" role="status">
        {t('Loading atlas boundaries…')}
      </div>
    );
  return v.district ? (
    <DistrictMap
      key={v.district}
      localReview={localReview}
      geo={geo}
      v={v}
      p={p}
      rows={items}
      fill={fill}
      choose={select}
    />
  ) : (
    <SchematicMap geo={geo} borough={v.borough} fill={fill} choose={select} />
  );
}
