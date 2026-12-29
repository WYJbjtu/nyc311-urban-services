import type { Place, TransitLine } from '../api/transit';
import { transitInk } from './palettes';
import type { TransitEmphasis } from './transitAtlas';

// Editorial city orientation anchors, never a measured ridership ranking. These
// are feed-qualified stop keys, not markers moved to borough/district centroids.
const hubs = ['lirr:102', 'mnr:1', 'subway:S31', 'mnr:56', 'lirr:241', 'subway:G14',
  'lirr:237', 'subway:D43', 'subway:701', 'ferry:87', 'subway:S09', 'mnr:4', 'subway:601', 'ferry:88'];
const trunks = new Set(['2', '4', '7', 'A', 'D', 'F', 'L', 'N', 'Q']);
export function hubWeight(p: Place) {
  const rank = hubs.indexOf(p.id);
  return rank === -1 ? p.routes.length : 100 - rank;
}
export function corridor(line: TransitLine, marks: TransitEmphasis, city = false) {
  const { route, mode } = line;
  const disrupted = !!marks.disrupted?.includes(route);
  const score = marks.performance?.[line.series ?? route];
  const performance = typeof score === 'number' && Number.isFinite(score);
  const main = !city || (mode === 'subway' ? trunks.has(route) : mode === 'ferry' ?
    ['Staten Island Ferry', 'ER', 'RS'].includes(route) : true);
  // Higher normalized performance is better. Only lines, never station markers,
  // carry historical route metrics. A missing observation is not a poor score.
  const color = disrupted ? '#aa5006' : !performance ? transitInk(mode) :
    score < .25 ? '#a7511c' : score < .5 ? '#b7872a' : score < .75 ? '#438a79' : '#006452';
  const muted = !disrupted && !performance && (!!marks.performance || !!marks.demand || !main);
  return { color, muted, important: disrupted || performance,
    dash: disrupted ? '8 3' : mode === 'ferry' ? '4 3' : undefined };
}

/** One symbol per complex, measured at an actual constituent station. Preserve
 * station identity when one member is selected, including at a transfer hub. */
export function demandSymbols(places: Place[], demand: TransitEmphasis['demand'], selected?: string) {
  const marks = new Map<string, { radius: number; value: number }>();
  if (!demand) return marks;
  const high = Math.max(1, ...Object.values(demand).filter(Number.isFinite));
  const groups = new Map<string, Place[]>();
  for (const p of places) {
    const id = p.complex_id ?? p.id;
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id)!.push(p);
  }
  for (const [key, group] of groups) {
    const match = group.find(p => demand[p.id] != null);
    const value = demand[key] ?? (match && demand[match.id]);
    if (value == null || !Number.isFinite(value) || value <= 0) continue;
    const p = group.find(p => p.id === selected) ?? match ?? group[0];
    marks.set(p.id, { radius: Math.max(2, 13 * Math.sqrt(value / high)), value });
  }
  return marks;
}
