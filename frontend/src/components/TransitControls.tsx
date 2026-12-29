import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { ArrowDownUp, LocateFixed, Route, TramFront, X } from 'lucide-react';
import { transitInk } from '../analysis/palettes';
import { districtOf, modeOptions, perspectiveNames, type Network, type TransitAtlas, type TransitView } from '../analysis/transitAtlas';
import { modeName, nearbyTransit, searchTransit, stationTransit, transitLink, type JourneyRequest, type Place, type Preference, type Station } from '../api/transit';
import { useQuery } from '../api/useQuery';
import { t as tr, dateLabel, numberLabel, publicName } from '../i18n';
import { SelectField } from './Filters';
import { JourneyContext } from './JourneyContext';
import { QueryResult } from './QueryResult';
import { placeCaption, timetableNote, TransitInput } from './TransitInput';
import './transit.css';

type Controls = { t: TransitAtlas };
type MapContext = Controls & { network: Network; borough: string; street: boolean };
export function OverlaySwitch({ t }: Controls) {
  return <button type="button" className="transit-toggle" aria-pressed={t.overlay} onClick={() => t.show(!t.overlay)}>
    <TramFront size={16} aria-hidden />{tr('Transit overlay')}
  </button>;
}
function RouteFilter({ t }: Controls) {
  const [route, edit] = useState(t.route);
  const [focus, setFocus] = useState(false);
  const [choices, setChoices] = useState<string[]>([]);
  const id = useId();
  const { mode, date } = t;
  useEffect(() => edit(t.route), [t.route]);
  useEffect(() => {
    if (!focus || !date) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      searchTransit({ q: route, mode, date }, controller.signal).then(({ routes }) => {
        if (!controller.signal.aborted) setChoices([...new Set(routes.map(r => r.route))]);
      }).catch(() => { if (!controller.signal.aborted) setChoices([]); });
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [route, mode, date, focus]);
  return <form onSubmit={e => {
    e.preventDefault();
    const value = route.trim();
    if (value && value.toUpperCase() !== t.route.toUpperCase()) t.select('');
    t.setRoute(choices.find(s => s.toLowerCase() === value.toLowerCase()) ?? value);
    if (t.journey) t.showContext(true);
  }}>
    <label>{tr('Route')}<input type="search" placeholder={tr('e.g. 7, B41')} list={id} maxLength={100} value={route}
      onFocus={() => setFocus(true)} onBlur={() => setFocus(false)} onChange={e => {
        edit(e.target.value); if (!e.target.value) t.setRoute('');
      }} /></label><datalist id={id}>{choices.map(s => <option key={s} value={s} />)}</datalist>
    <button type="submit">{tr('Show')}</button>
  </form>;
}
export function TransitFilters({ t }: Controls) {
  const [query, setQuery] = useState('');
  const [near, nearby] = useState('');
  return <>
    {t.primary && <div className="transit-views" role="group" aria-label={tr('Transportation view')}>
      {(Object.keys(perspectiveNames) as TransitView[]).map(view => <button type="button" key={view}
        aria-pressed={view === t.view} onClick={() => { if (view !== t.view) t.setView(view); }}>{tr(perspectiveNames[view])}</button>)}
    </div>}
    <div className="atlas-filters transit-filters">
      <SelectField name="Map mode" value={t.mode} onChange={mode => {
        t.selectRoute('', mode); t.select(''); if (t.journey) t.showContext(true);
      }}>
        <option value="">{tr('All modes')}</option>{modeOptions.map(([value, name]) => <option key={value} value={value}>{tr(name)}</option>)}
      </SelectField>
      <RouteFilter t={t} />
      <label>{tr('Service date · NYC')}<input type="date" value={t.date ?? ''} onChange={e => t.update({ date: e.target.value })} /></label>
      <form onSubmit={e => { e.preventDefault(); nearby(query.trim()); }}>
        <TransitInput label="Services near" value={query} date={t.date} required onChange={setQuery} onSelect={p => {
          nearby(p.id); if (p.mode !== 'place') t.select(p.id);
        }} />
        <button type="submit">{tr('Find')}</button>
      </form>
      <button type="button" className="link-btn atlas-reset" onClick={() => { setQuery(''); nearby(''); t.reset(); }}>{tr('Reset')}</button>
    </div>
    {near && <Nearby id={near} t={t} close={() => nearby('')} />}
    {t.status.state.kind !== 'ready' && <QueryResult query={t.status}>{() => null}</QueryResult>}
  </>;
}
function Nearby({ id, t, close }: Controls & { id: string; close: () => void }) {
  const { date, mode } = t;
  const q = useQuery(useCallback((signal: AbortSignal) => nearbyTransit({ id, date, mode, radius: 800 }, signal), [id, date, mode]));
  return <section className="transit-nearby">
    <header><strong>{tr('Within 800 m · straight-line proximity, not a walking route')}</strong>
      <button onClick={close} aria-label={tr('Close nearby services')}><X size={16} /></button></header>
    <QueryResult query={q}>{({ places }) => places.length ? <div>{places.map(p =>
      <button key={p.id} type="button" aria-pressed={p.id === t.station} onClick={() => { t.select(p.id); if (t.viewport) t.locate(p); }}>
        {p.name} · {numberLabel(Math.round(p.distance_m))} {tr('m')}<small>{placeCaption(p)}</small>
      </button>)}</div> : <p>{tr('No matching scheduled stops in this radius.')}</p>}</QueryResult>
  </section>;
}
const quickLink = (options: Partial<JourneyRequest>) => transitLink(options).replace('#/explore?', '#/quick-analysis?');
function Inspector({ station: p, t, open }: Controls & { station: Station; open: (p: Place, action: 'housing' | 'street' | 'plan') => void }) {
  const use = (key: 'origin' | 'destination') => {
    t.update({ [key]: p.id }); t.select(''); open(p, 'plan');
    requestAnimationFrame(() => document.querySelectorAll<HTMLInputElement>('.journey-form .transit-input input')[key === 'origin' ? 1 : 0]?.focus());
  };
  return <>
    <div className="transit-heading"><span className="atlas-eyebrow">{tr(modeName(p.mode))} · {tr(p.borough || 'Regional')}</span>
      <button onClick={() => t.select('')} aria-label={tr('Close station')}><X size={16} /></button></div>
    <h2>{p.name}</h2>
    <div className="transit-services">{p.routes.map(r => <button key={r} aria-pressed={t.route === r}
      title={tr('Show route {route}', { route: r })} onClick={() => t.selectRoute(t.route === r ? '' : r, p.mode)}>{r}</button>)}
      {!p.routes.length && <small>{tr('No service found on this date.')}</small>}</div>
    <p>{(p.accessible || 'Accessibility unknown').split(' · ').map(s => tr(s)).join(' · ')} · {tr('{count} mapped entrances', { count: p.entrances })}</p>
    {p.transfers.length > 0 && <p>{tr('Connections:')} {p.transfers.map(s => s.replace('min minimum', tr('min minimum'))).join(' · ')}</p>}
    {!p.borough && <p>{tr('Regional service. NYC district statistics are unavailable here.')}</p>}
    <div className="transit-actions">
      <button onClick={() => use('origin')}>{tr('Use as origin')}</button><button onClick={() => use('destination')}>{tr('Use as destination')}</button>
      <button onClick={() => open(p, 'street')}><LocateFixed size={15} />{tr('Street map')}</button>
      {districtOf(p) && <button onClick={() => open(p, 'housing')}>{tr('Housing context')}</button>}
    </div>
    <a href={quickLink({ ...t.draft, date: t.date, origin: p.id })}>{tr('Compare commute →')}</a>
    <details><summary>{tr('Directions & timetable')}</summary>
      <p>{p.directions.join(' · ') || tr('Direction details unavailable.')}</p>
      <p>{p.feed} · {p.edition} · {t.date}. {tr('Station attributes do not establish an accessible journey.')}</p>
      {p.complex && <p>{tr('Station complex:')} {p.complex}</p>}
    </details>
  </>;
}
export function StationPanel({ t, open }: Controls & { open: (p: Place, action: 'housing' | 'street' | 'plan') => void }) {
  const { station: id, date } = t;
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (window.matchMedia?.('(max-width: 45rem)').matches) panel.current?.scrollIntoView({ block: 'start' });
  }, [id]);
  const q = useQuery(useCallback((signal: AbortSignal) => stationTransit({ id, date }, signal), [id, date]));
  return <section ref={panel} className="atlas-summary transit-station" aria-label={tr('Selected stop')} aria-live="polite">
    <QueryResult query={q}>{station => <Inspector {...{ station, t, open }} />}</QueryResult>
    {q.state.kind !== 'ready' && <button type="button" onClick={() => t.select('')}>{tr('Close station')}</button>}
  </section>;
}
function JourneyForm({ t }: Controls) {
  const { draft: d, update, date } = t;
  const modes = d.modes?.length ? d.modes : modeOptions.map(([value]) => value);
  return <form className="journey-form" onSubmit={e => {
    e.preventDefault(); t.select(''); t.choose(0); t.showContext(false); t.plan({ ...d, date });
  }}>
    <div className="transit-heading"><h2>{tr('Plan a journey')}</h2>
      <button type="button" aria-label={tr('Swap origin and destination')} title={tr('Swap endpoints')} onClick={() => update({ origin: d.destination, destination: d.origin })}><ArrowDownUp size={16} /></button>
    </div>
    <TransitInput label="Origin" required date={date} value={d.origin} onChange={origin => update({ origin })} />
    <TransitInput label="Destination" required date={date} value={d.destination} onChange={destination => update({ destination })} />
    <div className="journey-pair">
      <label>{tr('Depart · NYC')}<input type="time" required value={d.time} onChange={e => update({ time: e.target.value })} /></label>
      <SelectField name="Preference" value={d.preference!} onChange={s => update({ preference: s as Preference })}>
        <option value="fastest">{tr('Fastest')}</option><option value="fewer_transfers">{tr('Fewer transfers')}</option><option value="less_walking">{tr('Less walking')}</option>
      </SelectField>
    </div>
    <details><summary>{tr('Travel modes & limits')} · {d.modes?.length ? tr('{count} modes', { count: d.modes.length }) : tr('All modes')}</summary>
      <div className="journey-modes">{modeOptions.map(([value, name]) =>
        <label key={value}><input type="checkbox" checked={modes.includes(value)} disabled={modes.length === 1 && modes.includes(value)}
          onChange={e => update({ modes: e.target.checked ? [...modes, value] : modes.filter(m => m !== value) })} />{tr(name)}</label>)}</div>
      <div className="journey-pair">
        <SelectField name="Max transfers" value={String(d.max_transfers)} onChange={s => update({ max_transfers: Number(s) })}>
          {[0, 1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n === 0 ? tr('Direct') : n}</option>)}
        </SelectField>
        <SelectField name="Access walk" value={String(d.walk_m)} onChange={s => update({ walk_m: Number(s) })}>
          {[...new Set([0, 500, 800, 1000, 1500, 2000, 2500, d.walk_m!])].sort((a, b) => a - b).map(n => <option key={n} value={n}>{n} {tr('m')}</option>)}
        </SelectField>
      </div>
      <label className="journey-check"><input type="checkbox" checked={d.typical} onChange={e => update({ typical: e.target.checked })} />{tr('Regular subway timetable')}</label>
    </details>
    <button type="submit" disabled={!date || !!t.request && t.routeQuery.state.kind === 'loading'}><Route size={17} />{tr('Plan journey')}</button>
    <small>{date && dateLabel(date)} · {tr('New York time · scheduled, not live')}</small>
  </form>;
}
function Itinerary({ t }: Controls) {
  const { routeQuery, option, journey: j } = t;
  return <section aria-live="polite" className="transit-itinerary">
    <div className="transit-heading"><h3>{tr('Scheduled options')}</h3><button type="button" onClick={() => t.plan(null)}>{tr(routeQuery.state.kind === 'loading' ? 'Cancel' : 'Clear')}</button></div>
    <QueryResult query={routeQuery}>{r => r && <>
      <p><strong>{publicName(r.origin.name)} → {publicName(r.destination.name)}</strong><br />{dateLabel(r.date)} · {tr('New York time')}</p>
      {!j && r.journeys.length > 0 ? <p>{tr('That alternative is unavailable in this edition.')} <button type="button" onClick={() => t.choose(0)}>{tr('View first option')}</button></p> :
        !j ? <p>{tr('No feasible journey found with these settings. Check coverage or change your departure.')}</p> : <>
        <div className="transit-options" role="group" aria-label={tr('Journey alternatives')}>
          {r.journeys.map((a, index) => <button type="button" key={index} aria-pressed={index === option} onClick={() => t.choose(index)}>
            <b>{numberLabel(a.minutes)} {tr('min')}</b> {a.legs.map(l => l.route || tr(modeName(l.mode))).join(' → ')}
            <small>{a.departure}–{a.arrival} {a.arrival_date !== r.date && `(${a.arrival_date})`} · {a.transfers ? tr(a.transfers === 1 ? '1 transfer' : '{count} transfers', { count: a.transfers }) : tr('Direct')}</small>
          </button>)}
        </div>
        <button type="button" className="journey-jump" onClick={() => document.querySelector('.atlas-street')?.scrollIntoView()}>{tr('View journey on map ↑')}</button>
        <p className="atlas-context">{tr('Walk {walk} · Wait {wait} · Ride {ride} min', { walk: j.walk_min, wait: j.wait_min, ride: j.ride_min })}</p>
        <JourneyContext itinerary={j} alternatives={r.journeys} />
        <ol>{j.legs.map((leg, i) => <li key={i} style={{ borderColor: transitInk(leg.mode) }}>
          {leg.wait_min > 0 && <small>{tr('Wait {minutes} min', { minutes: leg.wait_min })}</small>}
          <strong>{leg.departure} · {tr(modeName(leg.mode))} {leg.route}</strong>{leg.headsign && tr(' toward {destination}', { destination: leg.headsign })}
          <p>{publicName(leg.from_name)} → {publicName(leg.to_name)}</p>
          <small>{leg.arrival} · {leg.minutes} {tr('min')} · {tr(leg.geometry || 'Path unavailable')}</small>
          {leg.points.length > 1 && <button className="link-btn segment-link" type="button" onClick={() => {
            t.zoomTo(leg); document.querySelector('.atlas-street')?.scrollIntoView({ block: 'center' });
          }}>{tr(leg.mode === 'walk' ? 'View walk on map ↑' : 'View segment on map ↑')}</button>}
        </li>)}</ol>
      </>}
      <small>{timetableNote(r.note)} · {r.edition}</small>
    </>}</QueryResult>
  </section>;
}
export function Planner({ t }: Controls & { network: Network }) {
  return <aside className="atlas-summary transit-planner">
    <JourneyForm t={t} />
    {t.request && <Itinerary t={t} />}
    <a href={quickLink({ ...t.draft, date: t.date })}>{tr('Compare commutes & housing →')}</a>
    <details><summary>{tr('Coverage & calculation')}</summary>
      <p>GTFS · {t.catalogue?.edition}. {tr('Service depends on timetable coverage. Map filters do not restrict journey planning. The schedule is not adjusted for live or historical delays.')}</p>
      <a href="#/data-status">{tr('Inspect source editions →')}</a>
    </details>
  </aside>;
}

function guidance(t: TransitAtlas, street: boolean, borough: string) {
  if (t.journey) return tr('Select a journey leg to see its path.');
  if (t.station) return tr(street ? 'Select a service or use this stop as an endpoint.' : 'Inspect this stop, open its street map or use it as an endpoint.');
  if (t.mode === 'bus' && !t.route && !street) return tr('Enter a bus route such as B41, or open a district to see local stops.');
  if (!t.primary) return tr('Select a stop to see nearby transit alongside these statistics.');
  if (t.view === 'ridership' && t.emphasis.demand) return tr('Larger circles show more estimated entries, not measured crowding.');
  if (t.view === 'reliability') return tr('Compare historical routes. Performance is not measured at each station.');
  if (t.view === 'live') return tr('Choose a route or stop for current service. Check the feed time before leaving.');
  if (t.route) return tr('Browse the stop order for a direction, or select a station on the map.');
  if (street) return tr('Select a stop for services. Zoom in for entrances and local buses.');
  return tr(borough ? 'Choose a route to inspect stops, or select a district for street detail.' : 'Select a borough to explore its transportation network.');
}

export function NetworkBrowser({ t, network, borough, street }: MapContext) {
  const [query, filter] = useState('');
  const [pattern, setPattern] = useState(0);
  const [offset, page] = useState(0);
  const [open, setExpanded] = useState(!!t.route || !!t.station);
  const pageSize = 18;
  const list = useRef<HTMLDivElement>(null);
  const { places } = network;
  const index = new Map(places.map(p => [p.id, p]));
  const patterns = (network.network?.patterns ?? []).filter(p => p.ids.some(id => index.has(id)));
  const current = patterns[pattern] ?? patterns[0];
  const ordered = current ? current.ids.flatMap((id, i) => {
    const place = index.get(id);
    return place ? [{ place, order: i + 1 }] : [];
  }) : places.map(place => ({ place, order: 0 }));
  const selected = index.get(t.station);
  const visible = ordered.filter(({ place }) => [place.name, ...place.routes].join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  const selectedIndex = visible.findIndex(row => row.place === selected);
  useEffect(() => {
    if (!selected) return;
    setExpanded(true);
    if (!current?.ids.includes(selected.id) && patterns.length) {
      const match = patterns.findIndex(p => p.ids.includes(selected.id));
      if (match >= 0) setPattern(match);
    }
    if (selectedIndex < 0) filter('');
    page(Math.floor(Math.max(0, selectedIndex) / pageSize) * pageSize);
    // Only scroll the list itself; don't pull a pointer user away from the map.
    const frame = requestAnimationFrame(() => {
      const active = list.current?.querySelector<HTMLButtonElement>('button[aria-pressed=true]');
      if (list.current && active) list.current.scrollTop += active.getBoundingClientRect().top - list.current.getBoundingClientRect().top;
    });
    return () => cancelAnimationFrame(frame);
  }, [selected, selectedIndex]);
  if (!places.length) return <section className="atlas-summary transit-browser"><strong>{tr('No stops in this selection.')}</strong>
    <p>{tr(t.mode === 'bus' && !t.route ? 'Choose a bus route or zoom in to see local stops.' : 'Check the route, date and area or return to All NYC.')}</p></section>;
  const rail = places.filter(p => p.mode === 'subway' || p.mode === 'sir');
  const label = t.route ? tr(street ? 'Route stops in view' : borough ? 'Route stops in this borough' : 'Stations on this route')
    : street || borough ? tr(street ? 'Stops in view' : 'Borough stops')
    : t.mode ? tr('{mode} stops in the map area', { mode: tr(modeName(t.mode)) }) : tr('Rail & ferry stops in the map area');
  const routes = new Set(places.flatMap(p => p.routes));
  return <section className="atlas-summary transit-browser" aria-label={label}>
    <button className="transit-expand" type="button" aria-expanded={open} onClick={() => setExpanded(!open)}><span>{label}</span><b>{numberLabel(places.length)} {open ? '−' : '+'}</b></button>
    {!t.route && <small>{tr('{routes} services · {count} multi-route stops', { routes: routes.size, count: places.filter(p => p.routes.length > 1).length })}</small>}
    {rail.length > 0 && <small>{tr('{accessible} of {count} subway / SIR stops marked ADA accessible', {
      accessible: rail.filter(p => p.accessible?.startsWith('ADA accessible')).length, count: rail.length })}</small>}
    {open && <>
      {current && <>
        <SelectField name="Direction & stopping pattern" value={String(patterns.indexOf(current))} onChange={s => { setPattern(Number(s)); filter(''); t.select(''); page(0); }}>
          {patterns.map((p, i) => <option key={i} value={i}>{i + 1}. {p.from} → {p.to} · {tr('{n} stops', { n: p.ids.length })}</option>)}
        </SelectField>
        <small>{tr('One published stop order, filtered to this area. Lines show all branches.')}</small>
      </>}
      <input type="search" aria-label={tr('Filter stops')} placeholder={tr('Filter stops')} value={query} onChange={e => { filter(e.target.value); page(0); if (selected) t.select(''); }} />
      <div className="transit-list" ref={list}>{visible.slice(offset, offset + pageSize).map(({ place: p, order }) =>
        <button key={`${p.id}-${order}`} type="button" aria-pressed={p.id === t.station} data-stop={p.id} onClick={() => {
          t.select(p.id); if (street) t.locate(p);
        }}>
          {order > 0 && <b>{order}. </b>}{p.name}<small>{tr(modeName(p.mode))} · {p.routes.slice(0, 3).join(' · ')}{p.routes.length > 3 && ` +${p.routes.length - 3}`}</small>
        </button>)}</div>
      {!visible.length && <small>{tr('No stops match this filter.')}</small>}
      {visible.length > pageSize && <div className="transit-pages">
        <button type="button" disabled={!offset} onClick={() => { page(offset - pageSize); if (list.current) list.current.scrollTop = 0; }}>{tr('Previous')}</button>
        <small>{offset + 1}–{Math.min(offset + pageSize, visible.length)} / {visible.length}</small>
        <button type="button" disabled={offset + pageSize >= visible.length} onClick={() => { page(offset + pageSize); if (list.current) list.current.scrollTop = 0; }}>{tr('Next')}</button>
      </div>}
    </>}
  </section>;
}
export function NetworkLegend({ t, network, borough, street }: MapContext) {
  const { q, network: data } = network;
  const modes = new Set([...(data?.lines ?? []), ...network.places, ...(t.journey?.legs ?? [])].map(p => p.mode));
  return <div className="transit-key">
    <p className="atlas-instruction">{guidance(t, street, borough)}</p>
    <div className="atlas-legend" aria-label={tr('Transport legend')}>
      <strong>{tr('Scheduled')} · {t.date && dateLabel(t.date)}</strong>
      {modeOptions.filter(([m]) => modes.has(m)).map(([mode, name]) =>
        <span key={mode}><i style={{ background: transitInk(mode) }} />{tr(name)}</span>)}
      {t.journey?.legs.some(l => l.mode === 'walk') && <span><b />{tr('Walk')}</span>}
      {t.journey?.legs.some(l => l.geometry.startsWith('Approximate')) && <span><b className="approximate" />{tr('Approximate stop sequence')}</span>}
    </div>
    {t.journey && <small>A · {publicName(t.result?.origin.name)} → B · {publicName(t.result?.destination.name)}. {t.journey.legs.some(l => !l.points.length) && tr('Gaps: no published path geometry.')}</small>}
    {data && <small>{tr(street ? 'Street symbols · circle: station or terminal · inner dot: multiple routes · square: bus stop · diamond: entrance' :
      'Selected stops shown · inner dot: multiple routes · dashed: ferry · neutral background: outside displayed boundaries')}</small>}
    <small>{tr('CityQuery calculations · static data from MTA, NYC DOT & NYC Ferry. Not an official MTA app.')} {tr(data?.note ?? '')}</small>
    {q.state.kind !== 'ready' && <QueryResult query={q}>{() => null}</QueryResult>}
  </div>;
}
