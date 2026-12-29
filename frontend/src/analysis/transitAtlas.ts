import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Area } from './cartography';
import { districtCodes } from './scope';
import { journeyTransit, mapTransit, MODES, transitStatus, type JourneyRequest, type Leg, type Place, type Preference, type Viewport } from '../api/transit';
import { useQuery } from '../api/useQuery';

export type TransitView = 'network' | 'ridership' | 'reliability' | 'live';
export interface TransitEmphasis {
  demand?: Record<string, number>;
  disrupted?: string[];
  performance?: Record<string, number>;
}
export interface InsightProps {
  view: Exclude<TransitView, 'network'>;
  station: string; route: string; mode: string;
  borough: string; district: string;
  selectStation: (id: string) => void;
  selectRoute: (route: string, mode: string) => void;
  onEmphasis: (marks: TransitEmphasis) => void;
}
export const perspectiveNames: Record<TransitView, string> = {
  network: 'Network', ridership: 'Ridership', reliability: 'Reliability', live: 'Live Service',
};
const perspective = (search: URLSearchParams) => (search.get('view') || 'network') as TransitView;
const plain: TransitEmphasis = {};

export function readPlan(p: URLSearchParams): JourneyRequest {
  return {
    origin: p.get('origin') ?? '', destination: p.get('destination') ?? '', date: p.get('date') || undefined,
    time: p.get('time') || '08:00', modes: p.get('modes')?.split(',').filter(Boolean) ?? [],
    preference: (p.get('preference') || 'fastest') as Preference, typical: p.get('typical') === 'true',
    max_transfers: Number(p.get('max_transfers') ?? 3), walk_m: Number(p.get('walk_m') ?? 1000),
  };
}
export function districtOf(p: Place) {
  const borough = p.borough?.toUpperCase() || '', district = String(p.district);
  return districtCodes(borough).includes(district) ? { borough, district } : null;
}
// Archived map harness only. Live Explore has no transit metric or overlay.
export function useTransitAtlas(primary: boolean, search: URLSearchParams) {
  const [overlay, show] = useState(false);
  const enabled = primary || overlay;
  const [view, change] = useState(() => perspective(search));
  const [marks, onEmphasis] = useState<TransitEmphasis>(plain);
  const emphasis = primary && view !== 'network' ? marks : plain;
  const setView = useCallback((value: TransitView) => { change(value); onEmphasis(plain); }, []);
  const [mode, setMode] = useState(search.get('mode') || '');
  const [route, setRoute] = useState(search.get('route') || '');
  const [station, select] = useState(search.get('station') || '');
  const selectRoute = useCallback((label: string, service: string) => {
    setMode(service); setRoute(label);
  }, []);
  const [target, locate] = useState<Place>();
  // A pier, park or regional stop can open a street map without inventing a
  // community-district association. Only the transit workspace uses this mode.
  const [stationOnly, showStation] = useState(false);
  useEffect(() => { if (!primary) showStation(false); }, [primary]);
  const [segment, zoomTo] = useState<Leg>();
  const [context, showContext] = useState(false);
  const [viewport, setViewport] = useState<Viewport>();
  const [draft, setDraft] = useState(() => readPlan(search));
  const [request, plan] = useState<JourneyRequest | null>(() => draft.origin && draft.destination ? draft : null);
  const [option, choose] = useState(Number(search.get('alternative') ?? 0));
  // Explore is intentionally not remounted on hash changes. Accept a second
  // explicit deep link, but keep draft controls when just drilling into an area.
  const link = primary ? search.toString() : '';
  const previous = useRef(link);
  useEffect(() => {
    if (previous.current === link) return;
    previous.current = link;
    const p = new URLSearchParams(link);
    if (p.has('view')) setView(perspective(p));
    if (!['station', 'origin', 'destination', 'route', 'mode', 'date'].some(key => p.has(key))) return;
    const next = readPlan(p);
    setDraft(next); choose(Number(p.get('alternative') ?? 0)); showContext(false); showStation(false);
    plan(next.origin && next.destination ? next : null);
    setMode(p.get('mode') || ''); setRoute(p.get('route') || ''); select(p.get('station') || '');
  }, [link, setView]);
  const status = useQuery(useCallback((signal: AbortSignal) => enabled ? transitStatus(signal) : Promise.resolve(null), [enabled]));
  const catalogue = status.state.kind === 'ready' ? status.state.data : null;
  const date = draft.date || catalogue?.default_date;
  const routeQuery = useQuery(useCallback((signal: AbortSignal) => primary && request ? journeyTransit(request, signal) : Promise.resolve(null), [primary, request]));
  const result = routeQuery.state.kind === 'ready' ? routeQuery.state.data : null;
  const journey = primary ? result?.journeys[option] : undefined;
  function update(patch: Partial<JourneyRequest>) {
    setDraft(current => ({ ...current, ...patch }));
    plan(null); choose(0); showContext(false);
  }
  function reset() {
    update(readPlan(new URLSearchParams())); select(''); locate(undefined); setMode(''); setRoute(''); showStation(false);
  }
  return { primary, enabled, overlay, show, status, catalogue, date, mode, setMode, route, setRoute, station, select,
    view, setView, emphasis, onEmphasis, selectRoute,
    target, locate, stationOnly, showStation, viewport, setViewport, draft, update, reset, request, plan, routeQuery, result, journey, option, choose,
    segment, zoomTo, context, showContext };
}
export type TransitAtlas = ReturnType<typeof useTransitAtlas>;

// Level 1 needs all rail stops for list search and selected stations, not the
// z10 transfer-only sample. Symbol density is governed by the plate, not this box.
const city: Viewport = { west: -74.27, south: 40.48, east: -73.69, north: 40.93, zoom: 11 };
function frame(area?: Area): Viewport {
  if (!area) return city;
  const polygons = area.geometry.type === 'Polygon' ? [area.geometry.coordinates] : area.geometry.coordinates;
  let west = Infinity, south = Infinity, east = -Infinity, north = -Infinity;
  for (const polygon of polygons) for (const [x, y] of polygon[0]) {
    west = Math.min(x, west); east = Math.max(x, east); south = Math.min(y, south); north = Math.max(y, north);
  }
  // Include pier endpoints a short way offshore; filter the index by attribution.
  return { west: west - .008, east: east + .008, south: south - .006, north: north + .006, zoom: 12 };
}
export function useNetwork(t: TransitAtlas, street: boolean, borough?: Area) {
  const overview = useMemo(() => frame(borough), [borough]);
  const bounds = street ? t.viewport : overview;
  const { mode, route, date } = t;
  const enabled = t.enabled && (!t.journey || t.context || t.view !== 'network');
  const q = useQuery(useCallback((signal: AbortSignal) => bounds && enabled && date && bounds.zoom >= 10 ?
    mapTransit({ ...bounds, mode, route, date }, signal) : Promise.resolve(null), [bounds, mode, route, date, enabled]));
  const network = q.state.kind === 'ready' ? q.state.data : null;
  const places = useMemo(() => (network?.places ?? []).filter(p => street || !borough || p.borough === borough.properties.borough)
    .sort((a, b) => b.routes.length - a.routes.length || a.name.localeCompare(b.name)), [network, street, borough]);
  return { q, network, places };
}
export type Network = ReturnType<typeof useNetwork>;
export const modeOptions = Object.entries(MODES);
