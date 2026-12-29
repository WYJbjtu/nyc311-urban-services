import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import { LocateFixed, ZoomIn } from 'lucide-react';
import { t, useLanguage } from '../i18n';
import { localReview, resolution, scopeOf, type View } from '../analysis/atlasLayers';
import type { Area, Atlas } from '../analysis/cartography';
import { mapInk, toneFor, type Scale } from '../analysis/palettes';
import { href } from '../analysis/scope';
import { windowFor } from '../analysis/dates';
import { format, useApi, type Params } from '../api/atlas';
import { getJson } from '../api/client';
import type { MapRow } from '../api/mapLayers';
import { areaRead, boundariesRead, spatialMode, tractRead, type AreaRead, type Boundary } from '../api/neighborhood';
import { useQuery } from '../api/useQuery';
import { QueryResult } from './QueryResult';
import { AreaSummary } from './AreaSummary';
import { SelectField } from './Filters';
import { CensusTracts } from './CensusTracts';
import { createStreetMap, districtFit, draw, viewportUrl, type Basemap, type LandmarkPoint, type SymbolPoint } from './streetDrawing';
import './street-atlas.css';

const empty: Basemap = { roads: [], buildings: [], land: [], parks: [], notes: [] };
export function useBasemap(map: L.Map | null, points: SymbolPoint[]) {
  const [messages, report] = useState(['Loading street geometry…']);
  const [attempt, retry] = useState(0);
  const render = useRef<() => void>(() => undefined);
  const labels = useRef<SymbolPoint[]>([]);
  useEffect(() => { labels.current = points; render.current(); }, [points]);
  useEffect(() => {
    if (!map) return;
    const canvas = L.DomUtil.create('canvas', 'street-drawing', map.getPane('ground'));
    const lettering = L.DomUtil.create('canvas', 'street-lettering', map.getPane('lettering'));
    for (const el of [canvas, lettering]) el.setAttribute('aria-hidden', 'true');
    const symbols = L.layerGroup().addTo(map);
    const life = new AbortController();
    let places: LandmarkPoint[] = [], data = empty, request: AbortController | undefined, frame = 0;
    const paint = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => draw(map, canvas, lettering, symbols, data, places, labels.current));
    };
    render.current = paint;
    const cancel = () => { request?.abort(); cancelAnimationFrame(frame); };
    const load = async () => {
      cancel();
      const size = map.getSize();
      // Suspense can briefly hide the retiring route before React unmounts it.
      if (size.x < 2 || size.y < 2 || !map.getContainer().isConnected) return;
      // Reproject cached vectors immediately so a zoom never leaves roads in
      // the old coordinate frame beneath a newly positioned district outline.
      if (data !== empty) paint();
      request = new AbortController();
      const { signal } = request;
      const url = viewportUrl(map);
      report(['Drawing local streets…']);
      try {
        const response = await fetch(url, { signal });
        if (!response.ok) throw Error();
        const next = await response.json() as Basemap;
        if (signal.aborted) return;
        data = next;
        // Also explain neutral gaps when reading an older cached city-only response.
        const missing = 'Grey hatching marks missing map coverage, not water.';
        report(next.regional_land?.length || next.water?.length || next.notes.includes(missing)
          ? next.notes : [...next.notes, missing]);
      } catch {
        if (signal.aborted) return;
        data = empty;
        report(['Street geometry unavailable. Administrative outlines are still shown.']);
      }
      paint();
    };
    void fetch('/api/v1/research/landmarks', { signal: life.signal }).then(r => r.ok ? r.json() : []).then(list => {
      if (!life.signal.aborted && Array.isArray(list)) { places = list; paint(); }
    }).catch(() => { /* Public labels are independent from geometry. */ });
    map.on('movestart', cancel).on('moveend', load);
    void load();
    return () => {
      render.current = () => undefined;
      life.abort(); cancel();
      map.off('movestart', cancel).off('moveend', load);
      symbols.remove(); canvas.remove(); lettering.remove();
    };
  }, [map, attempt]);
  return { status: messages.map(message => t(message)).join(' '),
    failed: messages.some(message => message.includes('unavailable')), retry: () => retry(n => n + 1) };
}

function Tracts({ map, params }: { map: L.Map; params: Params }) {
  const q = useApi('neighborhood/tract-context', params, tractRead);
  const items = q.state.kind === 'ready' ? q.state.data.items : null;
  useEffect(() => {
    if (!items) return;
    const layer = L.layerGroup().addTo(map);
    for (const g of items) L.geoJSON(g, { interactive: false, pane: 'analysis',
      style: { color: '#6f756d', weight: .9, dashArray: '3 5', opacity: .7, fill: false } }).addTo(layer);
    return () => { layer.remove(); };
  }, [map, items]);
  return <small>{t('Dashed lines: tract context, not tract statistics.')}</small>;
}
function neighborhoodLabels(items: Boundary[], data: AreaRead, selected: string, choose: (code: string) => void) {
  const counts = new Map(data.items.map(r => [r.code, r.count]));
  return items.flatMap(b => {
    const n = counts.get(b.code);
    return n == null ? [] : [{ ...b, count: n, point: {
      id: b.code, lat: b.anchor[1], lon: b.anchor[0], title: t('{area}: {count} requests', { area: b.name, count: format(n) }),
      text: format(n), color: toneFor('311'), minZoom: 11, priority: n, shape: 'label',
      selected: b.code === selected, activate: () => choose(b.code),
    } satisfies SymbolPoint }];
  });
}
function NeighborhoodReview({ entries, v, params, data, code, select }: {
  entries: ReturnType<typeof neighborhoodLabels>; v: View; params: Params; data: AreaRead; code: string; select: (code: string) => void;
}) {
  const { coverage } = data;
  return <div className="atlas-local-index">
    <SelectField name={t('Neighborhood index')} value={code} onChange={select}>
      <option value="">{t('Published areas')} ({entries.length})</option>
      {entries.map(b => <option key={b.code} value={b.code}>{b.name} · {format(b.count)}</option>)}
    </SelectField>
    <p>{coverage.district_total == null || coverage.published == null ? t('No verified district total.') :
      t('{published} of {total} reported-district requests shown.', { published: format(coverage.published), total: format(coverage.district_total) })}
      {' '}{t('Numbers apply to the named NTA within this reported district, not the street.')} {coverage.availability === 'partial' && t('Partial coverage.')}</p>
    <small><span className="withheld-key" /> {t('No number: absent or withheld, never inferred as zero. Labels may be hidden to avoid overlap.')}</small>
    {code && <section className="area-analysis" aria-label={t('Neighborhood summary')}>
      <AreaSummary code={code} p={params} />
      <a href={`${href('quick-analysis', scopeOf(v))}&area=${code}`}>{t('Open neighborhood review')} →</a>
    </section>}
  </div>;
}
export default function StreetAtlas({ v, geo, selected, row, scale, stations, selectPoint, valid, showTracts, toggle }: {
  v: View; geo: Atlas; selected?: Area; row?: MapRow; scale: Scale; stations: MapRow[]; selectPoint: (s: string) => void; valid: boolean;
  showTracts: boolean; toggle: (visible: boolean) => void;
}) {
  const language = useLanguage();
  const el = useRef<HTMLDivElement>(null);
  const [map, setMap] = useState<L.Map | null>(null);
  const [zoom, setZoom] = useState(0);
  const [area, select] = useState('');
  const level = resolution(v);
  const anchor = geo.features.find(f => String(f.properties.district) === v.district);
  const mode = useApi('spatial-mode', {}, spatialMode);
  const review = valid && localReview(v) && mode.state.kind === 'ready' && mode.state.data.local_review;
  const shapes = useQuery(useCallback(signal => review ? getJson('/api/v1/neighborhood/boundaries', signal, boundariesRead) : Promise.resolve(null), [review]));
  const { borough, district, from, through } = v;
  const p = useMemo(() => ({ ...windowFor({ from, through })!, borough, district }), [from, through, borough, district]);
  const counts = useQuery(useCallback(signal => review ? getJson('/api/v1/neighborhood/areas', signal, areaRead, new URLSearchParams(p)) : Promise.resolve(null), [p, review]));
  const items = shapes.state.kind === 'ready' ? shapes.state.data?.items : undefined;
  const published = counts.state.kind === 'ready' ? counts.state.data : null;
  const code = published?.items.some(a => a.code === area) ? area : '';
  const entries = useMemo(() => published && items ? neighborhoodLabels(items, published, code, select) : [], [items, published, code, language]);
  const points = useMemo((): SymbolPoint[] => level === 'station' ? stations.map(s => ({
    id: s.code, lat: s.lat!, lon: s.lon!, title: `${s.name} · ${s.code}`, text: s.value == null ? '—' : format(s.value),
    color: scale.color(s.value), minZoom: 11, priority: s.n ?? 0, selected: s.code === row?.code,
    shape: 'diamond', activate: () => selectPoint(s.code),
  })) : entries.map(e => e.point), [entries, stations, row, scale, selectPoint, level]);
  useEffect(() => {
    if (!el.current) return;
    const map = createStreetMap(el.current);
    setMap(map);
    const observer = new ResizeObserver(() => map.invalidateSize());
    observer.observe(el.current);
    map.on('zoomend', () => setZoom(map.getZoom()));
    return () => { observer.disconnect(); map.remove(); };
  }, []);
  // Only an actual change of navigation anchor resets pan/zoom. A new metric,
  // source, disclosure decision or survey outline must not recreate the map.
  useEffect(() => { if (map && anchor) { districtFit(map, anchor); select(''); } }, [map, anchor]);
  const { status, failed, retry } = useBasemap(map, points);
  useEffect(() => {
    for (const action of ['in', 'out']) {
      const button = map?.getContainer().querySelector<HTMLElement>(`.leaflet-control-zoom-${action}`);
      if (button) {
        button.title = t(action === 'in' ? 'Zoom in' : 'Zoom out');
        button.setAttribute('aria-label', button.title);
      }
    }
  }, [map, language]);
  useEffect(() => {
    if (!map || !selected) return;
    const thematic = level !== 'borough' && level !== 'station' && row?.value != null && !(level === 'cdta' && showTracts);
    const layer = L.geoJSON(selected, { pane: 'boundaries', interactive: false,
      style: { color: mapInk.selected, weight: 2.1, opacity: .88, fillColor: scale.color(row?.value ?? null),
        fill: thematic, fillOpacity: zoom >= 16 ? .045 : .12 } }).addTo(map);
    return () => { layer.remove(); };
  }, [map, selected, scale, row, level, zoom, showTracts]);
  useEffect(() => {
    if (!map || !entries.length) return;
    const layer = L.layerGroup().addTo(map);
    for (const a of entries) {
      const active = a.code === code;
      L.geoJSON(a.geometry, { pane: 'analysis', style: { color: toneFor('311'), weight: active ? 2.5 : 1.1,
        dashArray: active ? undefined : '5 3', opacity: .75, fillOpacity: active ? .16 : .015 } })
        .on('click', () => select(a.code)).addTo(layer);
    }
    return () => { layer.remove(); };
  }, [map, entries, code]);
  function streetDetail() {
    if (!map) return;
    map.setZoom(Math.max(16, map.getZoom() + 1));
  }
  return <section className="local-sheet atlas-street">
    <header><span className="plate-number">{t('Plate 03')}</span><strong>{t('Street context')}</strong><small>{t('↑ N')}</small></header>
    <div ref={el} className="atlas-map" role="region" aria-label={t('Street map of the selected area')} />
    <div className="street-toolbar">
      {anchor && <button type="button" onClick={() => map && districtFit(map, selected ?? anchor)}><LocateFixed size={15} />{t('Fit area')}</button>}
      <button type="button" onClick={streetDetail} disabled={zoom >= 19}><ZoomIn size={15} />{t('Street detail')}</button>
      {level === 'station' && row?.lat && <button onClick={() => map?.setView([row.lat!,row.lon!], Math.max(14, zoom))}>{t('Locate station')}</button>}
      {level === 'cdta' && <button aria-pressed={showTracts} onClick={() => toggle(!showTracts)}>{t(showTracts ? 'Hide census tracts' : 'Show census tracts')}</button>}
      <small>{t(zoom >= 16 ? 'Building footprints' : 'Buildings appear at zoom 16')} · z{zoom}</small>
    </div>
    {status && <p className="base-status" role="status">{status} {failed && <button onClick={retry}>{t('Retry')}</button>}</p>}
    {level === 'cdta' && showTracts && map && selected?.properties.native && <CensusTracts map={map} cdta={selected.properties.native} metric={v.metric} />}
    {review ? <QueryResult query={shapes}>{() => <QueryResult query={counts}>{data => data &&
      <NeighborhoodReview {...{ entries, v, params: p, data, code }} select={id => {
        select(id);
        const target = entries.find(e => e.code === id);
        if (target) map?.panTo([target.anchor[1], target.anchor[0]]);
      }} />}</QueryResult>}</QueryResult> :
      v.metric === 'requests' && <p className="base-status">{t('Neighborhood counts require local review, all problems and up to 366 days. District statistics retain your filters.')}</p>}
    <footer>{map && review && zoom >= 16 && <Tracts map={map} params={p} />}
      <span>{t('Regional context')}: <a href="https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html">Census TIGER/Line 2025</a> · {t('Buildings & walking paths')} © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a></span>
      <span>NYC Planning · {t('OTI street centerlines & buildings')} · NYC Parks · {t('DOT plazas')} · <a href="https://opendata.cityofnewyork.us/">NYC Open Data</a></span>
    </footer>
  </section>;
}
