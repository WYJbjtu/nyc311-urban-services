import { useCallback, useState } from 'react';
import { drawing, type Atlas } from '../analysis/cartography';
import { transitInk } from '../analysis/palettes';
import { readPlan } from '../analysis/transitAtlas';
import type { TransitEvidence } from '../api/assistant';
import { journeyTransit, type JourneyResults } from '../api/transit';
import { useQuery } from '../api/useQuery';
import { shapes } from '../components/AtlasMap';
import { publicName, t } from '../i18n';

// Only draw local planner geometry. Refuse to attach a different edition or a
// reordered route to a historical answer, even if the total happens to match.
export function sameSchedule(card: TransitEvidence, plan: JourneyResults) {
  return plan.edition === card.edition && plan.date === card.date && plan.time === card.query.time &&
    card.rows.length === plan.journeys.length && card.rows.every((row, i) => {
      const option = plan.journeys[i];
      return row.metrics.minutes === option.minutes && row.legs.length === option.legs.length && row.legs.every((leg, j) => {
        const other = option.legs[j];
        return leg.mode === other.mode && leg.route === other.route && leg.from_name === other.from_name &&
          leg.to_name === other.to_name && leg.departure === other.departure && leg.arrival === other.arrival;
      });
    });
}

function Plate({ plan, atlas }: { plan: JourneyResults; atlas: Atlas }) {
  const [index, choose] = useState(0);
  const option = plan.journeys[index];
  const areas = atlas.features.filter(a => a.properties.district === null);
  const { project, path } = drawing(areas, 800, 640);
  const ends = [plan.origin, plan.destination].map(p => project([p.lon, p.lat]));
  const lines = option.legs.map(leg => ({ ...leg, points: leg.points.map(project) }));
  const all = [...ends, ...lines.flatMap(line => line.points)];
  const xs = all.map(p => p[0]), ys = all.map(p => p[1]);
  const west = Math.min(...xs), north = Math.min(...ys);
  const w = Math.max(...xs) - west, h = Math.max(...ys) - north;
  const height = Math.max(h, w / 2, 60) * 1.3;
  const box = [west + w / 2 - height, north + h / 2 - height / 2, height * 2, height];
  const scale = height / 230;
  const name = `${publicName(plan.origin.name)} → ${publicName(plan.destination.name)}`;
  const nearby = Math.hypot(ends[0][0] - ends[1][0], ends[0][1] - ends[1][1]) < 25 * scale;
  return <figure className="ai-route-map">
    <div role="group" aria-label={t('Select itinerary')}>
      {plan.journeys.map((j, i) => <button type="button" key={i} aria-pressed={index === i} onClick={() => choose(i)}>
        {i + 1} · {j.minutes} {t('min')}</button>)}
    </div>
    <svg viewBox={box.join(' ')} role="img" aria-label={`${name} · ${option.minutes} ${t('min')}`}>
      {areas.map((area, i) => <path key={i} d={path(area)} fill="var(--surface)" fillRule="evenodd" stroke="var(--control-rule)" strokeWidth={scale} />)}
      {lines.map((line, i) => line.points.length > 1 && <polyline key={i} points={line.points.join(' ')} fill="none" stroke={transitInk(line.mode)}
        strokeWidth={scale * 3.5} strokeLinecap="round" strokeLinejoin="round"
        strokeDasharray={line.mode === 'walk' ? `${scale} ${scale * 5}` : line.geometry.startsWith('Approximate') ? `${scale * 7} ${scale * 6}` : undefined} />)}
      {ends.map(([x, y], i) => <g key={i} transform={`translate(${x} ${y}) scale(${scale})`}>
        <circle r={nearby ? 3 : 10} fill="var(--ink)" />
        {!nearby && <text y={4} style={{ fill: 'white', fontSize: '12px' }}>{i ? 'B' : 'A'}</text>}
      </g>)}
    </svg>
    <figcaption>{name} · {t('Schematic. Dotted walks, dashed approximations, no indoor paths.')}
      <small>CityQuery · MTA, NYC DOT, NYC Ferry · NYC Planning · © OpenStreetMap contributors</small>
    </figcaption>
  </figure>;
}

export function AssistantJourneyMap({ card }: { card: TransitEvidence }) {
  const query = useQuery(useCallback(async (signal: AbortSignal) => {
    const request = readPlan(new URLSearchParams(card.rows[0].link.split('?')[1]));
    const [atlas, plan] = await Promise.all([shapes(signal), journeyTransit(request, signal)]);
    return sameSchedule(card, plan) ? { atlas, plan } : null;
  }, [card]));
  if (query.state.kind === 'loading') return <p role="status">{t('Drawing itinerary…')}</p>;
  if (query.state.kind !== 'ready' || !query.state.data) return <p>{t('Map could not be verified. Check the edition in Explore.')}</p>;
  return <Plate {...query.state.data} />;
}
