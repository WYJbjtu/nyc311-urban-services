import L from 'leaflet';
import { placeLabel, type Box, type XY } from '../analysis/cartography';

// All coordinates in the drawing service are public WGS84 geometry, longitude first.
type Polygon = XY[][];
interface Road { rank: 1 | 2 | 3; name: string; path: XY[] }
export interface Basemap {
  land: Polygon[]; regional_land?: Polygon[]; water?: Polygon[];
  parks: Polygon[]; buildings: Polygon[]; roads: Road[]; notes: string[];
}
export interface LandmarkPoint { name: string; group: 'atlas' | 'oti' | 'dot'; lat: number; lon: number }
export interface SymbolPoint {
  id: string; lat: number; lon: number; title: string; text: string; color: string; radius?: number;
  minZoom: number; priority: number; shape: 'label' | 'diamond' | 'circle' | 'station' | 'interchange' | 'bus' | 'entrance' | 'endpoint'; selected: boolean;
  activate: () => void;
}
// Keep the analytical boundaries below public landmarks and observation labels.
export const panes = { ground: 220, analysis: 350, boundaries: 380, lettering: 460, symbols: 580 };
const paint = {
  water: '#cfE2e7', land: '#efeee7', park: '#d4e4cf', building: '#d6d5cc',
  casing: '#cccbbf', streets: ['#fff7da', '#fffefa', '#fdfdfb'],
  type: '#545d5d', faint: '#687370', landmark: '#335c52', halo: '#fffefa',
};
export function districtFit(map: L.Map, area: GeoJSON.GeoJsonObject) {
  map.fitBounds(L.geoJSON(area).getBounds(), { padding: [20, 22], maxZoom: 16, animate: false });
}
export function createStreetMap(el: HTMLElement) {
  const m = L.map(el, { minZoom: 11, maxZoom: 19, zoomSnap: .25, zoomAnimation: false, scrollWheelZoom: false,
    maxBounds: [[40.41, -74.35], [40.97, -73.62]], attributionControl: false });
  for (const [key, order] of Object.entries(panes)) m.createPane(key).style.zIndex = String(order);
  L.control.scale({ imperial: false, maxWidth: 90 }).addTo(m);
  return m;
}
export function viewportUrl(m: L.Map) {
  const b = m.getBounds().pad(.055);
  const params = new URLSearchParams({ west: b.getWest().toFixed(6), south: b.getSouth().toFixed(6), east: b.getEast().toFixed(6),
    north: b.getNorth().toFixed(6), zoom: String(Math.floor(m.getZoom())) });
  return `/api/v1/research/${m.getZoom() < 11 ? 'regional-basemap' : 'basemap'}?${params}`;
}

const fits = (b: Box, width: number, height: number, taken: Box[], gap: number) =>
  b.x >= 4 && b.y >= 4 && b.x + b.w < width - 4 && b.y + b.h < height - 4 &&
  !taken.some(a => b.x < a.x + a.w + gap && b.x + b.w + gap > a.x && b.y < a.y + a.h + gap && b.y + b.h + gap > a.y);

/** Higher priority symbols reserve space before landmarks and road type. Suppression
 * is visual only: the side index always contains every published observation. */
function placeSymbols(m: L.Map, layer: L.LayerGroup, points: SymbolPoint[], taken: Box[]) {
  const { x: w, y: h } = m.getSize();
  for (const p of points.filter(p => p.minZoom <= m.getZoom()).sort((a,b) => Number(b.selected) - Number(a.selected) || b.priority - a.priority)) {
    // Only published NTA counts and weather readings belong on the street plate.
    if (p.shape !== 'label' && p.shape !== 'diamond') continue;
    const at = L.latLng(p.lat, p.lon);
    const { x, y } = m.latLngToContainerPoint(at);
    const width = Math.max(48, p.text.length * 8 + (p.shape === 'label' ? 16 : 38));
    const height = 28;
    const b = { x: x - width / 2, y: y - height / 2, w: width, h: height };
    if (!fits(b, w, h, taken, 4)) continue;
    taken.push(b);
    const el = document.createElement('span');
    el.textContent = p.text;
    el.style.setProperty('--pin', p.color);
    const mark = L.marker(at, { pane: 'symbols', title: p.title, autoPanOnFocus: false,
      icon: L.divIcon({ className: `atlas-pin pin-${p.shape}${p.selected ? ' current' : ''}`, html: el,
        iconSize: [width, height], iconAnchor: [width / 2, height / 2] }) }).addTo(layer);
    const node = mark.getElement()!;
    node.dataset.symbol = p.id;
    node.setAttribute('aria-label', p.title);
    node.setAttribute('aria-pressed', String(p.selected));
    mark.on('click', p.activate);
    node.addEventListener('keydown', e => {
      if (e.key !== ' ' && e.key !== 'Enter') return;
      e.stopPropagation(); e.preventDefault(); p.activate();
    });
  }
}

type Project = (p: XY) => L.Point;
function landscape(ctx: CanvasRenderingContext2D, data: Basemap, project: Project, z: number) {
  function line(points: XY[]) {
    for (let i = 0; i < points.length; i++) {
      const { x, y } = project(points[i]);
      if (!i) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
  }
  function surface(polygons: Polygon[], color: string) {
    ctx.fillStyle = color;
    ctx.beginPath();
    for (const polygon of polygons) for (const ring of polygon) { line(ring); ctx.closePath(); }
    ctx.fill('evenodd');
  }
  // A DCP district boundary is not a shoreline. Keep uncovered pixels transparent
  // over the neutral hatch. Only explicit hydrography can introduce blue.
  surface(data.regional_land ?? [], paint.land);
  surface(data.land, paint.land);
  surface(data.parks, paint.park);
  surface(data.water ?? [], paint.water);
  if (z >= 16) surface(data.buildings, paint.building);
  ctx.lineJoin = 'round'; ctx.lineCap = 'round';
  for (const rank of [3, 2, 1]) {
    const width = [3.1, 1.9, 1.1][rank - 1] * Math.max(.65, 2 ** ((z - 14) * .55));
    ctx.beginPath();
    for (const road of data.roads) if (road.rank === rank) line(road.path);
    if (rank === 1 || z >= 15) {
      ctx.lineWidth = width + 1.45;
      ctx.strokeStyle = paint.casing;
      ctx.stroke();
    }
    ctx.lineWidth = width; ctx.strokeStyle = paint.streets[rank - 1]; ctx.stroke();
  }
}
function lettering(ctx: CanvasRenderingContext2D, base: Basemap, project: Project, z: number,
  width: number, height: number, places: LandmarkPoint[], taken: Box[]) {
  ctx.strokeStyle = paint.halo; ctx.lineWidth = 3.8; ctx.textBaseline = 'middle';
  ctx.font = '600 12px "Source Sans 3", sans-serif';
  for (const p of places) {
    if (z < (p.group === 'dot' ? 15 : p.group === 'oti' ? 13 : 11)) continue;
    const { x, y } = project([p.lon, p.lat]);
    const symbol = { x: x - 4, y: y - 4, w: 8, h: 8 };
    if (!fits(symbol, width, height, taken, 8)) continue;
    const b = placeLabel(x, y, ctx.measureText(p.name).width + 6, 16, width, height, taken, false);
    if (!b) continue;
    taken.push(symbol);
    ctx.fillStyle = paint.landmark;
    ctx.beginPath(); ctx.arc(x, y, 3, 0, Math.PI * 2); ctx.stroke(); ctx.fill();
    ctx.strokeText(p.name, b.x + 3, b.y + 8); ctx.fillText(p.name, b.x + 3, b.y + 8);
  }
  ctx.font = '500 11.5px "Source Sans 3", sans-serif'; ctx.textAlign = 'center'; ctx.lineWidth = 3;
  const labeled = new Set<string>();
  for (const r of [...base.roads].sort((a,b) => a.rank - b.rank)) {
    if (!r.name || labeled.has(r.name) || (r.rank === 3 && z < 16) || (r.rank === 2 && z < 13)) continue;
    const a = project(r.path[0]), b = project(r.path[r.path.length - 1]);
    const x = (a.x + b.x) / 2, y = (a.y + b.y) / 2;
    if (x < 0 || y < 0 || x > width || y > height) continue;
    const length = ctx.measureText(r.name).width + 6;
    if (a.distanceTo(b) < Math.min(length, z < 15 ? 13 : 24)) continue;
    const angle = Math.atan2(b.y - a.y, b.x - a.x);
    const w = Math.abs(length * Math.cos(angle)) + 12, h = Math.abs(length * Math.sin(angle)) + 12;
    const box = { x: x - w / 2, y: y - h / 2, w, h };
    if (!fits(box, width, height, taken, z < 15 ? 13 : 6)) continue;
    taken.push(box); labeled.add(r.name);
    ctx.save(); ctx.translate(x,y); ctx.rotate(a.x > b.x ? angle + Math.PI : angle);
    ctx.fillStyle = r.rank === 3 ? paint.faint : paint.type;
    ctx.strokeText(r.name, 0, 0); ctx.fillText(r.name, 0, 0); ctx.restore();
  }
}
function sheet(canvas: HTMLCanvasElement, offset: L.Point, w: number, h: number) {
  L.DomUtil.setPosition(canvas, offset);
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = w * ratio; canvas.height = h * ratio;
  canvas.style.width = `${w}px`; canvas.style.height = `${h}px`;
  const ctx = canvas.getContext('2d')!;
  ctx.scale(ratio, ratio);
  return ctx;
}

export function draw(m: L.Map, canvas: HTMLCanvasElement, labels: HTMLCanvasElement, symbols: L.LayerGroup, data: Basemap,
  places: LandmarkPoint[], points: SymbolPoint[]) {
  const { x: w, y: h } = m.getSize();
  const offset = m.containerPointToLayerPoint([0, 0]);
  const origin = m.getPixelOrigin().add(offset);
  const project = ([lon, lat]: XY) => m.project([lat, lon]).subtract(origin);
  if (w < 2 || h < 2) return;
  const ctx = sheet(canvas, offset, w, h);
  landscape(ctx, data, project, m.getZoom());
  const taken: Box[] = [{ x: 0, y: 0, w: 54, h: 98 }, { x: 0, y: h - 32, w: 106, h: 32 }];
  const previous = document.activeElement instanceof HTMLElement ? document.activeElement.dataset.symbol : undefined;
  symbols.clearLayers();
  placeSymbols(m, symbols, points, taken);
  // Keep names legible above thematic fills and boundaries but below interactive marks.
  lettering(sheet(labels, offset, w, h), data, project, m.getZoom(), w, h, places, taken);
  if (previous) Array.from(m.getContainer().querySelectorAll<HTMLElement>('[data-symbol]'))
    .find(el => el.dataset.symbol === previous)?.focus({ preventScroll: true });
  canvas.dataset.zoom = String(m.getZoom());
  canvas.dataset.roads = String(data.roads.length);
  canvas.dataset.buildings = String(data.buildings.length);
}
