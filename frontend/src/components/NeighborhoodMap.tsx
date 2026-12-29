import { useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react';
import L from 'leaflet';
import type { Area } from '../analysis/cartography';
import { labelPositions, supportedFilters, tractZoom } from '../analysis/neighborhood';
import { href, type Scope } from '../analysis/scope';
import { format, useApi, type Params } from '../api/atlas';
import {
  areaRead,
  boundariesRead,
  tractRead,
  type AreaRead,
  type Boundary,
} from '../api/neighborhood';
import { QueryResult } from './QueryResult';
import { AreaSummary } from './AreaSummary';
export { AreaSummary };
import { useStreetMap } from './useStreetMap';
import { categoryLabel, t, useLanguage } from '../i18n';

type MapRef = RefObject<L.Map | null>;
type Selection = { code: string; open: (code: string) => void };
const unavailable = 'No verified coverage for this date range.';
function AreaCard({
  code,
  open,
  v,
  p,
  available,
  name,
}: Selection & { v: Scope; p: Params; available: boolean; name: string }) {
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    button.current?.focus({ preventScroll: true });
  }, [code]);
  const close = () => {
    open('');
    requestAnimationFrame(() =>
      (
        document.querySelector<HTMLElement>(`[data-area="${code}"]`) ??
        document.querySelector<HTMLElement>('.area-index select')
      )?.focus({ preventScroll: true }),
    );
  };
  return (
    <section
      className="district-card"
      role="dialog"
      aria-label={t('Neighborhood summary')}
      onKeyDown={(e) => {
        if (e.key === 'Escape') close();
      }}
    >
      <div className="section-head">
        <small>{t('Neighborhood tabulation area')} · {code}</small>
        <button ref={button} onClick={close} aria-label={t('Close neighborhood summary')}>
          ×
        </button>
      </div>
      <h3>{name}</h3>
      {available ? (
        <AreaSummary code={code} p={p} title={false} />
      ) : (
        <p>{t('Neighborhood results require All problems.')}</p>
      )}
      <p>
        {v.from} {t('through')} {v.through} · {v.category_label ? categoryLabel(v.category_label) : t('All problems')} ·{' '}
        {t('Reported district {district} only. Unique spatial matches.', { district: v.district })}
      </p>
      <div className="card-actions">
        {available && <a href={`${href('quick-analysis', v)}&area=${code}`}>{t('Open in Quick Analysis')}</a>}
        <a href={href('detailed-search', v)}>{t('View district requests')}</a>
      </div>
    </section>
  );
}
function Tracts({ map, p }: { map: MapRef; p: Params }) {
  const q = useApi('neighborhood/tract-context', p, tractRead);
  const items = q.state.kind === 'ready' ? q.state.data.items : undefined;
  useEffect(() => {
    if (!map.current || !items) return;
    const layer = L.layerGroup().addTo(map.current);
    items.forEach((g) =>
      L.geoJSON(g, {
        interactive: false,
        style: { color: '#687d73', weight: 1, dashArray: '3 4', fill: false, opacity: 0.6 },
      })
        .addTo(layer)
        .bringToBack(),
    );
    return () => {
      layer.remove();
    };
  }, [items, map]);
  return (
    <QueryResult query={q}>
      {() => (
        <small>{t('Dashed lines: census tracts near the district. Context only; no tract counts.')}</small>
      )}
    </QueryResult>
  );
}

// Public shapes have no dependency on the cohort or its disclosure decision.
function Outlines({ items, map, code, open }: Selection & { items: Boundary[]; map: MapRef }) {
  useEffect(() => {
    if (!map.current) return;
    const layer = L.layerGroup().addTo(map.current);
    for (const a of items) {
      const active = code === a.code;
      L.geoJSON(a.geometry, {
        style: {
          color: active ? '#285e55' : '#5d7f70',
          weight: active ? 3 : 1.4,
          fillColor: '#397D75',
          fillOpacity: active ? 0.16 : 0.025,
        },
      })
        .on('click', () => open(a.code))
        .addTo(layer);
    }
    return () => {
      layer.remove();
    };
  }, [items, map, code, open]);
  return null;
}
function PublishedAreas({
  items,
  map,
  code,
  open,
  p,
}: Selection & { items: Boundary[]; map: MapRef; p: Params }) {
  const q = useApi('neighborhood/areas', p, areaRead);
  return (
    <QueryResult query={q}>{(data) => <Markers {...{ items, map, code, open, data }} />}</QueryResult>
  );
}
function Markers({
  items,
  data,
  map,
  code,
  open,
}: Selection & { items: Boundary[]; data: AreaRead; map: MapRef }) {
  const language = useLanguage();
  const published = useMemo(() => {
    const counts = new Map(data.items.map((m) => [m.code, m.count]));
    return items.flatMap((a) => (counts.has(a.code) ? [{ ...a, count: counts.get(a.code)! }] : []));
  }, [data, items]);
  useLayoutEffect(() => {
    const m = map.current;
    if (!m) return;
    const labels = L.layerGroup().addTo(m);
    function draw() {
      labels.clearLayers();
      const ordered = [...published].sort(
        (a, b) => Number(b.code === code) - Number(a.code === code) || b.count - a.count,
      );
      const points = ordered.map((a) => {
        const ll = L.latLng(a.anchor[1], a.anchor[0]);
        const { x, y } = m!.latLngToContainerPoint(ll);
        return { x, y, ll, a };
      });
      for (const { a, ll } of labelPositions(points)) {
        const badge = document.createElement('span');
        badge.textContent = format(a.count);
        const title = t('{name}: {count} requests', { name: a.name, count: format(a.count) });
        const mark = L.marker(ll, {
          title,
          autoPanOnFocus: false,
          icon: L.divIcon({
            className: `district-count nta-count ${code === a.code ? 'current' : ''}`,
            html: badge,
            iconSize: [60, 30],
            iconAnchor: [30, 15],
          }),
        }).addTo(labels);
        const el = mark.getElement();
        el?.setAttribute('aria-label', title);
        if (el) el.dataset.area = a.code;
        mark.on('click', () => open(a.code));
        el?.addEventListener('keydown', (e) => {
          if (e.key === ' ' || e.key === 'Enter') {
            e.preventDefault();
            e.stopPropagation();
            open(a.code);
          }
        });
      }
    }
    draw();
    m.on('zoomend resize', draw);
    return () => {
      m.off('zoomend resize', draw);
      labels.remove();
    };
  }, [map, published, code, open, language]);
  const coverage = data.coverage;
  return (
    <div className="area-index">
      <label>
        {t('Neighborhood index')}{' '}
        <select value={code} onChange={(e) => open(e.target.value)}>
          <option value="">{t('Select a published area ({count})', { count: published.length })}</option>
          {code && !published.some((a) => a.code === code) && (
            <option value={code}>{items.find((a) => a.code === code)?.name} · {t('not disclosed')}</option>
          )}
          {published.map((a) => (
            <option key={a.code} value={a.code}>
              {a.name} · {format(a.count)}
            </option>
          ))}
        </select>
      </label>
      <p>
        {coverage.availability === 'unavailable' ? (
          t(unavailable)
        ) : (
          <>
            {coverage.availability === 'partial' && t('Partial coverage · observed records only.')}{' '}
            {coverage.district_total === null
              ? t('No observed district records; not a verified zero.')
              : t('{count} of {total} reported-district requests shown.', { count: format(coverage.published!), total: format(coverage.district_total) })}{' '}
            {coverage.not_located !== null && t('Without a unique match: {count}.', { count: format(coverage.not_located) })}{' '}
            {!published.length && t('No publishable neighborhood counts.')}
          </>
        )}
      </p>
      <small>
        {t('Missing, ambiguous, unmatched and withheld groups have no numeric marker. The index includes published labels outside the viewport or hidden to avoid overlap.')}
      </small>
    </div>
  );
}
export function NeighborhoodMap({
  selected,
  v,
  p,
  color,
}: {
  selected: Area;
  v: Scope;
  p: Params;
  color: string;
}) {
  const { ref, map, tileError } = useStreetMap(selected);
  const [code, open] = useState(''),
    [deep, setDeep] = useState(false);
  const shapes = useApi('neighborhood/boundaries', {}, boundariesRead);
  const available = supportedFilters(v);
  useEffect(() => {
    const m = map.current;
    if (!m) return;
    const border = L.geoJSON(selected, {
      interactive: false,
      style: { color: '#82968b', weight: 1.5, fillColor: color, fillOpacity: 0.1 },
    })
      .addTo(m)
      .bringToBack();
    const zoom = () => setDeep((d) => tractZoom(m.getZoom(), d));
    zoom();
    m.on('zoomend', zoom);
    return () => {
      border.remove();
      m.off('zoomend', zoom);
    };
  }, [selected, map, color]);
  return (
    <>
      <div className="local-sheet neighborhood-sheet">
        <header>
          <span className="plate-number">{t('Plate 03')}</span>
          <strong>{t('Neighborhoods')}</strong>
          <small>{t('Local review')}</small>
        </header>
        <div ref={ref} className="atlas-map" aria-label={t('Street map with neighborhood aggregates')} />
        <QueryResult query={shapes}>
          {({ items }) => (
            <>
              <Outlines {...{ items, map, code, open }} />
              {code && (
                <AreaCard
                  {...{ code, open, p, v, available }}
                  name={items.find((a) => a.code === code)?.name ?? code}
                />
              )}
              {available ? (
                <PublishedAreas {...{ items, map, code, open, p }} />
              ) : (
                <p className="message">
                  {t('Neighborhood counts require All problems. District statistics retain your filters.')}
                </p>
              )}
            </>
          )}
        </QueryResult>
      </div>
      <small className="map-key">
        {t('Counts are for the selected reported district within each statistical neighborhood, not for the street under its label. Boundaries: NYC Planning, 25D.')}
      </small>
      {deep && available && <Tracts map={map} p={p} />}
      {tileError && <small>{t('Some street tiles are unavailable.')}</small>}
    </>
  );
}
