import { useCallback, useEffect, useMemo } from 'react';
import L from 'leaflet';
import { transitInk } from '../analysis/palettes';
import { numberLabel, publicName, t as tr, useLanguage } from '../i18n';
import { corridor, demandSymbols } from '../analysis/transitStyle';
import type { TransitAtlas } from '../analysis/transitAtlas';
import type { TransitMap } from '../api/transit';
import { placeCaption } from './TransitInput';
import type { SymbolPoint } from './streetDrawing';

const xy = ([lon, lat]: number[]): L.LatLngTuple => [lat, lon];
// Keep regional trips visible outside local street detail. Never synthesize missing paths.
export function useTransitDrawing(map: L.Map | null, t: TransitAtlas, network: TransitMap | null) {
  const { journey, result, segment, zoomTo, target, locate, setViewport, station, select, route, enabled, emphasis } = t;
  const language = useLanguage();
  const regional = t.stationOnly || !!journey;
  const fit = useCallback(() => {
    if (!map || !result || !journey) return;
    const b = L.latLngBounds([result.origin.lat, result.origin.lon], [result.destination.lat, result.destination.lon]);
    for (const leg of journey.legs) for (const p of leg.points) b.extend(xy(p));
    map.fitBounds(b, { animate: false, maxZoom: 16, padding: [40, 40] });
  }, [map, result, journey]);
  useEffect(() => {
    if (!map) return;
    map.setMinZoom(journey ? 7 : 11);
    map.setMaxBounds(regional ? [[39, -76], [42.8, -71.2]] : [[40.41, -74.35], [40.97, -73.62]]);
    fit();
  }, [map, fit, journey, regional]);
  useEffect(() => {
    if (map && segment && segment.points.length) {
      map.fitBounds(L.latLngBounds(segment.points.map(xy)), { animate: false, maxZoom: 18, padding: [34, 34] });
      zoomTo(undefined);
    }
  }, [map, segment, zoomTo]);
  useEffect(() => {
    if (enabled && map && target) {
      map.setView([target.lat, target.lon], 17, { animate: false }); locate(undefined);
    }
  }, [map, target, enabled, locate]);
  useEffect(() => {
    if (!map || !enabled) return;
    function moved() {
      if (!map?.getContainer().isConnected || map.getSize().x < 2) return;
      const b = map.getBounds();
      setViewport({ west: b.getWest(), south: b.getSouth(), east: b.getEast(), north: b.getNorth(), zoom: Math.floor(map.getZoom()) });
    }
    map.on('moveend', moved); moved();
    return () => { map.off('moveend', moved); setViewport(undefined); };
  }, [map, enabled, setViewport]);
  useEffect(() => {
    if (!map || !network) return;
    const layer = L.layerGroup().addTo(map);
    for (const line of network.lines) {
      if (line.points.length < 2) continue;
      const { color, muted, important, dash } = corridor(line, emphasis);
      L.polyline(line.points.map(xy), { pane: 'connections', interactive: false, color,
        weight: route || important ? 4.5 : 2.8, opacity: journey ? .22 : route || important ? .95 : muted ? .32 : .69,
        dashArray: dash }).addTo(layer);
    }
    return () => { layer.remove(); };
  }, [map, network, route, journey, emphasis]);
  useEffect(() => {
    if (!map || !journey) return;
    const layer = L.layerGroup().addTo(map);
    for (const leg of journey.legs) {
      if (leg.points.length < 2) continue;
      const path = leg.points.map(xy), walk = leg.mode === 'walk';
      const line = { pane: 'itinerary', interactive: false, opacity: .97 };
      L.polyline(path, { ...line, color: '#fffffa', weight: walk ? 6 : 9 }).addTo(layer);
      L.polyline(path, { ...line, color: transitInk(leg.mode), weight: walk ? 3.2 : 5.7,
        dashArray: walk ? '3 6' : leg.geometry.startsWith('Approximate') ? '10 5' : undefined }).addTo(layer);
      if (!walk) for (const p of [path[0], path[path.length - 1]]) {
        L.circleMarker(p, { ...line, radius: 5.5, color: transitInk(leg.mode), fillColor: 'white', fillOpacity: 1, weight: 2.5 }).addTo(layer);
      }
    }
    return () => { layer.remove(); };
  }, [map, journey]);
  const marks = useMemo(() => {
    const pins: SymbolPoint[] = [];
    if (result && journey) for (const [p, text] of [[result.origin, 'A'], [result.destination, 'B']] as const) {
      pins.push({ id: `journey-${text}`, lat: p.lat, lon: p.lon, title: `${text} · ${publicName(p.name)}`, text,
        shape: 'endpoint', selected: true, minZoom: 7, priority: Infinity, color: transitInk('walk'),
        activate: () => map?.setView([p.lat, p.lon], 16) });
    }
    if (!network) return pins;
    const demand = demandSymbols(network.places, emphasis.demand, station);
    for (const p of network.places) {
      const interchange = p.routes.length > 1;
      const d = demand.get(p.id);
      pins.push({ id: `stop-${p.id}`, lat: p.lat, lon: p.lon, radius: d?.radius,
        title: `${p.name} · ${placeCaption(p)}${d ? ` · ${numberLabel(d.value)}` : ''}`,
        text: '', color: d ? '#237a83' : transitInk(p.mode), minZoom: 10, priority: d ? d.value + 100 : p.routes.length + (p.mode === 'bus' ? 0 : 30),
        shape: p.mode === 'bus' ? 'bus' : interchange ? 'interchange' : 'station', selected: p.id === station,
        activate: () => select(p.id) });
    }
    for (const e of network.entrances) {
      pins.push({ id: `entry-${e.lon}-${e.lat}`, lat: e.lat, lon: e.lon, title: `${tr('Entrance')} · ${e.name}`, text: '',
        color: transitInk('subway'), shape: 'entrance', minZoom: 16, priority: 25, selected: false,
        activate: () => map?.setView([e.lat, e.lon], 19) });
    }
    return pins;
  }, [journey, result, map, network, select, station, emphasis, language]);
  return { marks, fit };
}
