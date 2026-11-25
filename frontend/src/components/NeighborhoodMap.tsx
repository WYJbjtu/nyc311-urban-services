import { useEffect, useRef, useState, type RefObject } from 'react';
import L from 'leaflet';
import type { Area } from '../analysis/cartography';
import { labelPositions, supportedMonth, tractZoom } from '../analysis/neighborhood';
import { href, type Scope } from '../analysis/scope';
import { format, useApi, type Params } from '../api/atlas';
import { areaDetail, areaRead, tractRead, type AreaDetail, type AreaRead } from '../api/neighborhood';
import { QueryResult } from './QueryResult';
import { useStreetMap } from './useStreetMap';

type MapRef = RefObject<L.Map | null>;
export function AreaFacts({ data }: { data: AreaDetail }) {
  return (
    <>
      <h3>{data.name}</h3>
      <strong className="card-total">
        {format(data.count)} <small>requests</small>
      </strong>
      <p>Leading problem · {data.leading_problem ?? 'Not disclosed'}</p>
      <dl>
        <div>
          <dt>Currently closed</dt>
          <dd>
            {data.closed_percent_band === null
              ? 'Not disclosed'
              : `About ${data.closed_percent_band}%`}
          </dd>
        </div>
        <div>
          <dt title="Nonnegative recorded wall-clock time for eligible closed requests">
            Median closure · wall hours
          </dt>
          <dd>{data.median_hours === null ? 'Not disclosed' : `${format(data.median_hours)} h`}</dd>
        </div>
      </dl>
    </>
  );
}
function AreaCard({ code, p, v, close }: { code: string; p: Params; v: Scope; close: () => void }) {
  const q = useApi(`neighborhood/areas/${code}`, p, areaDetail);
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    button.current?.focus({ preventScroll: true });
  }, [code]);
  return (
    <section
      className="district-card"
      role="dialog"
      aria-label="Neighborhood summary"
      onKeyDown={(e) => {
        if (e.key === 'Escape') close();
      }}
    >
      <div className="section-head">
        <small>Neighborhood tabulation area · {code}</small>
        <button ref={button} onClick={close} aria-label="Close neighborhood summary">
          ×
        </button>
      </div>
      <QueryResult query={q}>
        {(data) => (
          <>
            <AreaFacts data={data} />
            <p>
              {v.from.slice(0, 7)} · All problems · Reported district {v.district} only. Unique spatial
              matches.
            </p>
            <div className="card-actions">
              <a href={`${href('quick-analysis', v)}&area=${code}`}>Open in Quick Analysis</a>
              <a href={href('detailed-search', v)}>View district requests</a>
            </div>
          </>
        )}
      </QueryResult>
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
        <small>Dashed lines: census tracts near the district. Context only; no tract counts.</small>
      )}
    </QueryResult>
  );
}
function VisibleAreas({
  data,
  map,
  code,
  open,
}: {
  data: AreaRead;
  map: MapRef;
  code: string;
  open: (s: string) => void;
}) {
  const { items, coverage } = data;
  useEffect(() => {
    const m = map.current;
    if (!m) return;
    const outlines = L.layerGroup().addTo(m),
      labels = L.layerGroup().addTo(m);
    for (const a of items) {
      const active = code === a.code;
      const path = L.geoJSON(a.geometry, {
        style: {
          color: active ? '#285e55' : '#5d7f70',
          weight: active ? 3 : 1.4,
          fillColor: '#397D75',
          fillOpacity: active ? 0.16 : 0.025,
        },
      }).addTo(outlines);
      path.on('click', () => open(a.code));
      if (active) path.bringToFront();
    }
    function draw() {
      if (!m) return;
      labels.clearLayers();
      const ordered = [...items].sort(
        (a, b) => Number(b.code === code) - Number(a.code === code) || b.count - a.count,
      );
      const points = ordered.map((a) => {
        const ll = L.latLng(a.anchor[1], a.anchor[0]);
        const { x, y } = m.latLngToContainerPoint(ll);
        return { x, y, ll, a };
      });
      for (const { a, ll } of labelPositions(points)) {
        const badge = document.createElement('span');
        badge.textContent = format(a.count);
        const title = `${a.name}: ${format(a.count)} requests`;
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
      outlines.remove();
    };
  }, [map, items, code, open]);
  return (
    <div className="area-index">
      <label>
        Neighborhood index{' '}
        <select value={code} onChange={(e) => open(e.target.value)}>
          <option value="">Select a published area ({items.length})</option>
          {items.map((a) => (
            <option key={a.code} value={a.code}>
              {a.name} · {format(a.count)}
            </option>
          ))}
        </select>
      </label>
      <p>
        {format(coverage.published)} of {format(coverage.district_total)} reported-district requests
        shown.
        {coverage.not_located !== null &&
          ` Without a unique match: ${format(coverage.not_located)}.`}{' '}
        Missing, ambiguous, unmatched and withheld groups are not mapped. The index includes areas
        outside the viewport and labels hidden to avoid overlap.
      </p>
    </div>
  );
}
function PublishedAreas({
  map,
  v,
  p,
  code,
  open,
}: {
  map: MapRef;
  v: Scope;
  p: Params;
  code: string;
  open: (s: string) => void;
}) {
  const q = useApi('neighborhood/areas', p, areaRead);
  return (
    <QueryResult query={q}>
      {(data) => (
        <>
          {code && (
            <AreaCard
              key={code}
              {...{ code, p, v }}
              close={() => {
                open('');
                requestAnimationFrame(() => {
                  (
                    (document.querySelector(`[data-area="${code}"]`) as HTMLElement | null) ??
                    document.querySelector<HTMLSelectElement>('.area-index select')
                  )?.focus({ preventScroll: true });
                });
              }}
            />
          )}
          <VisibleAreas data={data} map={map} code={code} open={open} />
        </>
      )}
    </QueryResult>
  );
}
export function NeighborhoodMap({
  selected,
  v,
  p,
  months,
  color,
}: {
  selected: Area;
  v: Scope;
  p: Params;
  months: string[];
  color: string;
}) {
  const { ref, map, tileError } = useStreetMap(selected);
  const [code, open] = useState(''),
    [deep, setDeep] = useState(false);
  useEffect(() => {
    const m = map.current;
    if (!m) return;
    const border = L.geoJSON(selected, {
      interactive: false,
      style: { color: '#82968b', weight: 1.5, fillColor: color, fillOpacity: 0.1 },
    }).addTo(m);
    const zoom = () => setDeep((d) => tractZoom(m.getZoom(), d));
    zoom();
    m.on('zoomend', zoom);
    return () => {
      border.remove();
      m.off('zoomend', zoom);
    };
  }, [selected, map, color]);
  const ok = supportedMonth(v, months);
  return (
    <>
      <div className="local-sheet neighborhood-sheet">
        <header>
          <span className="plate-number">Plate 03</span>
          <strong>Neighborhoods</strong>
          <small>Local review</small>
        </header>
        <div ref={ref} className="atlas-map" aria-label="Street map with neighborhood aggregates" />
        {ok ? (
          <PublishedAreas {...{ map, v, p, code, open }} />
        ) : (
          <p className="message">
            Neighborhood counts require one verified complete month and all problems. District
            statistics retain your filters.
          </p>
        )}
      </div>
      <small className="map-key">
        Counts are for the selected reported district within each statistical neighborhood, not for the
        street under its label. Boundaries: NYC Planning, 25D.
      </small>
      {deep && ok && <Tracts map={map} p={p} />}
      {tileError && <small>Some street tiles are unavailable.</small>}
    </>
  );
}
