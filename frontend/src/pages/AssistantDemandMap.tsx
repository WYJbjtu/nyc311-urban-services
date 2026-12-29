import L from 'leaflet';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { TransitEvidence } from '../api/assistant';
import { mapTransit, type Place } from '../api/transit';
import { useQuery } from '../api/useQuery';
import { createStreetMap, type SymbolPoint } from '../components/streetDrawing';
import { useBasemap } from '../components/StreetAtlas';
import { numberLabel, t, useLanguage } from '../i18n';
import '../components/transit.css';

// Map the exact observations in the returned card. Do not rerun its analytical query:
// historical editions can change after an answer, and a new period would change its values.
type Mark = { stop: Place; label: string; rides: number; link: string };
export function matchedDemand(card: TransitEvidence, places: Place[]): Mark[] {
  const lookup = new Map(places.map(stop => [stop.id, stop]));
  const seen = new Set<string>();
  const points: Mark[] = [];
  for (const { stop_id, mode, metrics, label, link } of card.rows) {
    const stop = stop_id && lookup.get(stop_id);
    if (!stop || !stop.complex_id || seen.has(stop.complex_id) || stop.mode !== mode || metrics.rides == null) continue;
    seen.add(stop.complex_id);
    points.push({ stop, label, rides: metrics.rides, link });
  }
  return points;
}
function MapPanel({ points }: { points: Mark[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const [map, setMap] = useState<L.Map | null>(null);
  const [index, select] = useState(0);
  const selected = points[index] ?? points[0];
  const lang = useLanguage();
  useEffect(() => {
    if (!ref.current) return;
    const m = createStreetMap(ref.current);
    m.setMinZoom(7);
    // Reserve the bottom-left scale and the zoom control, including the symbol radius.
    m.fitBounds(points.map(({ stop }) => [stop.lat, stop.lon]), {
      paddingTopLeft: [72, 32], paddingBottomRight: [32, 62], maxZoom: 16, animate: false,
    });
    const observer = new ResizeObserver(() => m.invalidateSize());
    observer.observe(ref.current);
    setMap(m);
    return () => { observer.disconnect(); m.remove(); };
  }, [points]);
  const marks = useMemo(() => {
    const high = Math.max(1, ...points.map(p => p.rides));
    return points.map(({ stop, rides, label }, i): SymbolPoint => ({
      id: 'demand-' + stop.id, title: `${label} · ${numberLabel(rides)}`, lat: stop.lat, lon: stop.lon,
      minZoom: 7, priority: rides, color: '#237a83', shape: 'station', text: '', radius: Math.max(3, 16 * Math.sqrt(rides / high)),
      selected: i === index, activate: () => select(i),
    }));
  }, [points, index, lang]);
  const { status } = useBasemap(map, marks);
  useEffect(() => {
    for (const action of ['in', 'out']) {
      const button = map?.getContainer().querySelector<HTMLElement>(`.leaflet-control-zoom-${action}`);
      if (button) {
        button.title = t(action === 'in' ? 'Zoom in' : 'Zoom out');
        button.setAttribute('aria-label', button.title);
      }
    }
  }, [map, lang]);
  return <div className="atlas-street ai-demand-map">
    <div className="atlas-map" ref={ref} role="region" aria-label={t('Station demand map')} />
    <label>{t('Station complex')}<select value={index} onChange={e => {
      const n = Number(e.target.value);
      select(n); map?.panInside([points[n].stop.lat, points[n].stop.lon], { padding: [25, 25], animate: false });
    }}>{points.map((p, i) => <option key={p.stop.id} value={i}>{p.label}</option>)}</select></label>
    <p aria-live="polite"><b>{numberLabel(selected.rides)} · {t('Estimated entries')}</b> · <a href={`${selected.link}&view=ridership`} target="_blank" rel="noreferrer">{selected.label} ↗</a></p>
    <small>{t('Circle area shows the table’s demand at matched current station locations. Zoom in to separate nearby points.')} {status}</small>
    <small>MTA · NYC Planning · NYC OTI · NYC Parks · DOT · Census TIGER/Line · © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a></small>
  </div>;
}
export default function AssistantDemandMap({ card }: { card: TransitEvidence }) {
  const mode = card.rows[0].mode ?? 'subway';
  // One local stop index, not one provider or timetable request per historical observation.
  const query = useQuery(useCallback(signal => mapTransit({ west: -74.27, south: 40.48, east: -73.69, north: 40.93, zoom: 11, mode }, signal), [mode]));
  const network = query.state.kind === 'ready' ? query.state.data : undefined;
  const points = useMemo(() => matchedDemand(card, network?.places ?? []), [card, network]);
  if (query.state.kind === 'loading') return <p role="status">{t('Loading snapshot…')}</p>;
  return points.length ? <MapPanel points={points} /> : <p>{t('Map could not be verified. Check the edition in Explore.')}</p>;
}
