import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { clearQuick, quickSetup } from '../analysis/candidateAreas';
import { publicName, t } from '../i18n';
import { boroughs } from '../analysis/scope';
import { nameOf } from '../analysis/research';
import { format } from '../api/atlas';
import {
  compareTransit, MODES, modeName, nearbyTransit, searchTransit, stationTransit, transitLink, transitStatus,
  type CompareRequest, type CompareResults, type NetworkFilter, type Place, type Preference,
} from '../api/transit';
import { useQuery } from '../api/useQuery';
import { LiveService } from '../components/LiveService';
import { SelectField } from '../components/Filters';
import { QueryResult } from '../components/QueryResult';
import { Table } from '../components/Report';
import { feedLabel, timetableNote, TransitInput } from '../components/TransitInput';
import { TransitTrends } from '../components/TransitTrends';
import { CommuteContext } from '../components/CommuteContext';
import { TransitHousing, useHousingPreferences } from './TransitHousing';
import './transit-research.css';

function dateField(value: string, change: (day: string) => void) {
  return <label>{t('Service date')}<input required type="date" value={value} onChange={e => change(e.target.value)} /></label>;
}
function modesField(value: string, change: (mode: string) => void) {
  return <SelectField name={t('Mode')} value={value} onChange={change}>
    <option value="">{t('All modes')}</option>
    {Object.entries(MODES).map(([code, label]) => <option key={code} value={code}>{t(label)}</option>)}
  </SelectField>;
}
const linkToCommute = (id: string, date: string) => `#/quick-analysis?${new URLSearchParams({ metric: 'transit', destination: id, date })}`;
function ScheduledServices({ id, date }: { id: string; date: string }) {
  const query = useQuery(useCallback((signal: AbortSignal) => stationTransit({ id, date }, signal), [id, date]));
  return <QueryResult query={query}>{s => <>
    <p>{s.directions.join(' · ') || t('No scheduled directions for this date.')}</p>
    {!!s.transfers.length && <p>{t('Transfers')}: {s.transfers.join(' · ')}</p>}
    <small title={s.feed}>{feedLabel(s.feed)} · {s.edition} · {t('{n} recorded entrances', { n: s.entrances })}</small>
  </>}</QueryResult>;
}
function Services({ place, date }: { place: Place; date: string }) {
  const [open, toggle] = useState(false);
  if (place.mode === 'place') return <a href={`#/quick-analysis?${new URLSearchParams({ metric: 'transit', nearby: place.id, date })}`}>{t('Nearby stops')}</a>;
  return <details onToggle={e => toggle(e.currentTarget.open)}>
    <summary>{place.routes.join(' · ') || t('Check service')}</summary>
    {open && <ScheduledServices id={place.id} date={date} />}
  </details>;
}
function Places({ places, date, nearby = false }: { places: (Place & { distance_m?: number })[]; date: string; nearby?: boolean }) {
  return <ResultsPage rows={places}>{page => <Table caption={t(nearby ? 'Nearby public transportation' : 'Stations, stops and public places')} columns={[
    { title: t('Station / stop') }, { title: t('Mode') }, ...(nearby ? [{ title: t('Direct m'), num: true }] : []),
    { title: t('Services & directions') }, { title: t('Access notes') }, { title: t('Analysis') },
  ]} rows={page.map(p => [
    <>{publicName(p.name)}<small>{[p.borough && t(nameOf(p.borough)), p.complex].filter(Boolean).join(' · ')}</small></>,
    t(modeName(p.mode)), ...(nearby ? [p.distance_m == null ? '—' : format(p.distance_m)] : []),
    <Services key={p.id} place={p} date={date} />, p.accessible?.split(' · ').map(s => t(s)).join(' · ') || '—',
    <div className="transit-links">{p.mode !== 'place' && <a href={transitLink({ station: p.id, view: 'live' })}>{t('Current service')}</a>}
      <a href={linkToCommute(p.id, date)}>{t('Commutes')}</a></div>,
  ])} />}</ResultsPage>;
}

// Page within the server's stable, bounded match list, not the entire network.
function ResultsPage<T>({ rows, children }: { rows: T[]; children: (page: T[]) => ReactNode }) {
  const [first, setFirst] = useState(0);
  const size = 12;
  const end = Math.min(first + size, rows.length);
  return <>
    {rows.length > size && <div className="research-coverage">
      <span aria-live="polite">{t('{first}–{end} of {total} returned', { first: first + 1, end, total: rows.length })}</span>
      <button disabled={first === 0} onClick={() => setFirst(first - size)}>{t('Previous')}</button>
      <button disabled={end === rows.length} onClick={() => setFirst(end)}>{t('Next')}</button>
    </div>}
    {children(rows.slice(first, end))}
  </>;
}

type Lookup = NetworkFilter & { date: string; q: string };
function SearchResults({ filter }: { filter: Lookup }) {
  const query = useQuery(useCallback((signal: AbortSignal) => searchTransit(filter, signal), [filter]));
  return <QueryResult query={query}>{({ routes, places }) => <div className="research-values">
    {!routes.length && !places.length && <p role="status">{t('No matches. Check the date, route and mode or try a shorter name.')}</p>}
    {!!routes.length && <>
      <h2>{t('Routes')} · <time>{filter.date}</time></h2>
      <ResultsPage rows={routes}>{page => <Table caption={t('Matching scheduled routes')} columns={['Route', 'Name', 'Mode', 'Feed'].map(title => ({ title: t(title) }))}
        rows={page.map(r => [r.mode === 'ferry' ? r.route : <a href={transitLink({ mode: r.mode, route: r.route, view: r.mode === 'bus' ? 'ridership' : 'reliability' })}>{r.route} →</a>, r.name, t(modeName(r.mode)), <span title={r.feed}>{feedLabel(r.feed)}</span>])} />}</ResultsPage>
    </>}
    {!!places.length && <>
      <h2>{t('Stops & public places')} · <time>{filter.date}</time></h2>
      <p className="research-coverage">{t('Expand services for scheduled destinations. A station attribute does not establish an accessible journey.')}</p>
      <Places places={places} date={filter.date} />
    </>}
  </div>}</QueryResult>;
}
function TransitSearch({ search, day }: { search: URLSearchParams; day: string }) {
  const [q, setQ] = useState(search.get('q') ?? '');
  const [route, setRoute] = useState(search.get('route') ?? '');
  const [mode, setMode] = useState(search.get('mode') ?? '');
  const [date, setDate] = useState(day);
  const [filter, setFilter] = useState<Lookup | null>(q || route ? { q, route, mode, date } : null);
  return <>
    <form className="research-controls" onSubmit={e => { e.preventDefault(); setFilter({ mode, q: q.trim(), route: route.trim(), date }); }}
      onChange={() => setFilter(null)}>
      <label className="transit-wide">{t('Station, stop or route name')}<input type="search" value={q} maxLength={120} placeholder={t('e.g. Grand Central')} onChange={e => setQ(e.target.value)} /></label>
      <label>{t('Route code')}<input value={route} maxLength={60} placeholder={t('e.g. M60')} onChange={e => setRoute(e.target.value)} /></label>
      {modesField(mode, setMode)}{dateField(date, setDate)}
      <button type="submit" className="transit-run" disabled={!q.trim() && !route.trim()}>{t('Search transit')}</button>
    </form>
    <p className="research-coverage">{t('Search a public name or route code. Broad searches show only the first matches; refine by mode.')}
      <a href="#/quick-analysis?metric=transit&nearby=">{t('Find nearby service')} →</a></p>
    {filter && <section className="research-results sheet report-sheet"><SearchResults key={JSON.stringify(filter)} filter={filter} /></section>}
  </>;
}

type NearbyRequest = { id: string; mode: string; date: string; radius: number };
function NearbyResults({ body }: { body: NearbyRequest }) {
  const query = useQuery(useCallback((signal: AbortSignal) => nearbyTransit(body, signal), [body]));
  return <QueryResult query={query}>{({ places }) => places.length ? <section className="research-results sheet report-sheet research-values">
    <h2>{t('Scheduled service within {n} m', { n: format(body.radius) })} · {body.date}</h2>
    <p className="research-coverage">{t('Straight-line distance only. Rivers, roads and station entrances can change walking access.')}</p>
    <Places places={places} date={body.date} nearby />
  </section> : <p role="status">{t('No scheduled services found in this radius. Try another date, mode or distance.')}</p>}</QueryResult>;
}
function Nearby({ search, day }: { search: URLSearchParams; day: string }) {
  const [date, setDate] = useState(day);
  const [id, setId] = useState(search.get('nearby') || search.get('station') || search.get('destination') || '');
  const [radius, setRadius] = useState('800');
  const [mode, setMode] = useState('');
  const [body, setBody] = useState<NearbyRequest | null>(id ? { id, mode, date, radius: Number(radius) } : null);
  return <>
    <form className="research-controls" onChange={() => setBody(null)} onSubmit={e => {
      e.preventDefault(); setBody({ id: id.trim(), mode, date, radius: Number(radius) });
    }}>
      <TransitInput label={t('Public place or station')} value={id} onChange={value => { setId(value); setBody(null); }} date={date} required />
      <label>{t('Radius (metres)')}<input type="number" min={1} max={5000} value={radius} onChange={e => setRadius(e.target.value)} required /></label>
      {modesField(mode, setMode)}{dateField(date, setDate)}
      <button type="submit" className="transit-run">{t('Find nearby service')}</button>
    </form>
    {body && <NearbyResults key={JSON.stringify(body)} body={body} />}
  </>;
}

// Use the engine's New York wall times (which can skip an hour at DST).
// Only the calendar date may need incrementing for samples just after midnight.
function sample(data: CompareResults & { departures?: string[] }, i: number) {
  const time = data.departures?.[i]?.slice(0, 5);
  if (!time) return null;
  const day = new Date(`${data.date}T00:00:00Z`);
  if (data.time.startsWith('23:') && time.startsWith('00:')) day.setUTCDate(day.getUTCDate() + 1);
  return { date: day.toISOString().slice(0, 10), time };
}
const minutes = (value: number | null) => value == null ? '—' : format(value);
type ComparisonProps = { body: CompareRequest; prefs: ReturnType<typeof useHousingPreferences> };
function Commutes({ body, data, prefs }: ComparisonProps & { data: CompareResults }) {
  const [inspect, setInspect] = useState(false);
  const { destination, rows, date, time, note, checked } = data;
  const { preference, modes, max_transfers, walk_m, typical } = body;
  const within = rows.filter(r => r.within).length;
  // A stop can serve multiple areas. Only restore the anchor labels when
  // edition, order and every resolved identity match the original receipt.
  const contextRows = useMemo(() => {
    const original = prefs.setup;
    if (!body.origins || !original || original.edition !== data.edition || rows.length !== original.anchors.length ||
      !rows.every((r, i) => r.origin.id === original.anchors[i].id)) return rows;
    return rows.map((row, i) => ({ ...row, area: original.anchors[i].area }));
  }, [body.origins, data.edition, prefs.setup, rows]);
  return <section className="research-results sheet report-sheet">
    <div className="section-head"><h2>{t('To {destination}', { destination: publicName(destination.name) })}</h2><p className="muted">{date} · {time} {t('+ 15 & 30 min')}</p></div>
    <p className="research-highlight"><strong>{t('{within} within {limit} min', { within, limit: body.limit_min })}</strong> · {t('{checked} public anchors checked.', { checked })}
      {' '}{t('Results apply at the named starting points, not every home in an area.')}</p>
    <p className="research-coverage">{timetableNote(note)}</p>
    {!rows.length ? <p role="status">{t('No qualifying trips found. Try a later departure, longer travel time or more modes.')}</p> : <>
      <details className="transit-options" onToggle={e => setInspect(e.currentTarget.open)}>
        <summary>{t('Service context · first {n} starting points', { n: Math.min(3, rows.length) })}</summary>
        {inspect && <CommuteContext rows={rows.slice(0, 3)} />}
      </details>
      <TransitHousing rows={contextRows} prefs={prefs} plan={r => transitLink({
        origin: r.origin.id, destination: destination.id, date, time, preference, modes, max_transfers, walk_m, typical,
      })} />
      <p className="research-coverage">{t('Select a departure to compare it with other origins. A dash means no scheduled connection was found.')}</p>
      <div className="research-values">
        <Table caption={t('Scheduled commutes from public anchors')} columns={[
          { title: t('Area / starting point') }, { title: t('Median min'), num: true }, { title: t('Range (min)') },
          { title: t('Max transfers'), num: true }, { title: t('Services') }, { title: t('Departure → minutes') },
        ]} rows={rows.map(r => [
          <>{publicName(r.area || r.origin.name)}<small>{[r.area !== r.origin.name && publicName(r.origin.name), r.origin.borough && t(nameOf(r.origin.borough))].filter(Boolean).join(' · ')}</small></>,
          <>{r.within ? <strong>{minutes(r.median)}</strong> : minutes(r.median)}{!r.within && r.median != null && <small>{t('Outside limit')}</small>}</>,
          r.min == null ? '—' : `${minutes(r.min)}–${minutes(r.max)}`, r.transfers ?? '—', r.routes.map(line => line === 'Walk' ? t(line) : line).join(' · ') || '—',
          <div className="transit-links">{r.samples.map((value, i) => {
            const departure = sample(data, i);
            if (!departure) return <span key={i}>+{15 * i} {t('min')} → {minutes(value)}</span>;
            return value == null ? <span key={i}>{departure.time} → —</span> : <a key={i} href={transitLink({
              ...departure, destination: destination.id, origin: r.origin.id, preference, modes, max_transfers, walk_m, typical,
            })}>{departure.time} → {minutes(value)}</a>;
          })}</div>,
        ])} />
      </div>
    </>}
    <details className="research-source"><summary>{t('Timetable & scope')}</summary>
      <p>{t('Edition')} {data.edition} · {t(typical ? 'Regular schedule' : 'Dated schedule, including available planned changes')}</p>
      <p>{t('Three scheduled departures do not measure reliability or actual delays.')}</p>
      {!body.origins && <p>{t('One public transit anchor per sampled residential NTA. Additional walking from a property is not included.')}</p>}
    </details>
  </section>;
}
function CompareResultsPanel({ body, cancel, prefs }: ComparisonProps & { cancel: () => void }) {
  const query = useQuery(useCallback((signal: AbortSignal) => compareTransit(body, signal), [body]));
  if (query.state.kind === 'loading') return <p className="research-coverage" role="status">{t('Comparing scheduled departures…')} <button type="button" onClick={cancel}>{t('Cancel')}</button></p>;
  return <QueryResult query={query}>{data => <Commutes {...{ body, data, prefs }} />}</QueryResult>;
}

function Compare({ search, day }: { search: URLSearchParams; day: string }) {
  const [date, setDate] = useState(day);
  const [setup] = useState(quickSetup);
  useEffect(() => clearQuick(setup), [setup]);
  const prefs = useHousingPreferences(setup);
  const [time, setTime] = useState(search.get('time') ?? '08:00');
  const [destination, setDestination] = useState(search.get('destination') ?? '');
  const [origins, setOrigins] = useState(search.getAll('origin').filter(Boolean));
  const [borough, setBorough] = useState(search.get('borough') ?? '');
  const [limit, setLimit] = useState(search.get('limit_min') ?? '40');
  const [maxTransfers, setMaxTransfers] = useState(search.get('max_transfers') ?? '3');
  const [walk, setWalk] = useState(search.get('walk_m') ?? '1000');
  const [typical, setTypical] = useState(search.get('typical') !== 'false');
  const [preference, setPreference] = useState((search.get('preference') ?? 'fastest') as Preference);
  const [modes, setModes] = useState(() => {
    const selected = search.get('modes')?.split(',').filter(m => Object.hasOwn(MODES, m));
    return selected?.length ? [...new Set(selected)] : Object.keys(MODES);
  });
  const discover = !origins.length;
  const request = (): CompareRequest => ({ destination: destination.trim(), date, time, preference, typical, modes,
    ...(discover ? (borough ? { borough } : {}) : { origins: origins.map(o => o.trim()) }),
    limit_min: Number(limit), max_transfers: Number(maxTransfers), walk_m: Number(walk) });
  const [body, run] = useState<CompareRequest | null>(() => setup ? request() : null);
  const cancel = () => run(null);
  return <>
    {setup && <p className="research-coverage"><a href="#/assistant">← {t('Return to investigation')}</a>
      {prefs.expanded && t('Edit one housing plan at a time. The original comparison stays in Assistant.')}</p>}
    <form onChange={cancel} onSubmit={e => {
      e.preventDefault();
      run(request());
    }}>
      <div className="research-controls">
        <TransitInput label={t('Destination')} value={destination} onChange={v => { cancel(); setDestination(v); }} date={date} required />
        {dateField(date, setDate)}
        <label>{t('Depart from')}<input type="time" required value={time} onChange={e => setTime(e.target.value)} /></label>
        <label>{t('Limit (minutes)')}<input type="number" min={1} max={240} required value={limit} onChange={e => setLimit(e.target.value)} /></label>
        {discover && <SelectField name={t('Look in')} value={borough} onChange={setBorough}>
          <option value="">{t('All NYC')}</option>{boroughs.map(b => <option key={b} value={b.toUpperCase()}>{t(b)}</option>)}
        </SelectField>}
      </div>
      {!!origins.length && <div className="transit-origins">{origins.map((value, i) => <div key={i}>
        <TransitInput label={t('Origin {n}', { n: i + 1 })} value={value} date={date} required onChange={v => {
          cancel(); setOrigins(origins.map((o, j) => j === i ? v : o));
        }} />
        <button type="button" aria-label={t('Remove origin {n}', { n: i + 1 })} onClick={() => { cancel(); setOrigins(origins.filter((_, j) => j !== i)); }}>×</button>
      </div>)}</div>}
      <div className="research-coverage">
        <button type="button" className="link-btn" disabled={origins.length >= 256} onClick={() => { cancel(); setOrigins([...origins, '']); }}>{t(discover ? 'Compare specific origins' : '+ Add origin')}</button>
        {!discover && <button type="button" className="link-btn" onClick={() => { cancel(); setOrigins([]); }}>{t('Discover areas instead')}</button>}
        <span>{t(typical ? 'Regular schedule' : 'Dated schedule')} · {modes.length === Object.keys(MODES).length ? t('All modes') : modes.map(m => t(modeName(m))).join(' · ') || t('No modes')}</span>
      </div>
      <details className="transit-options"><summary>{t('Modes, transfers & timetable')}</summary>
        <div className="research-controls">
          <SelectField name={t('Preference')} value={preference} onChange={v => setPreference(v as Preference)}>
            <option value="fastest">{t('Fastest')}</option><option value="fewer_transfers">{t('Fewer transfers')}</option><option value="less_walking">{t('Less walking')}</option>
          </SelectField>
          <SelectField name={t('Transfers')} value={maxTransfers} onChange={setMaxTransfers}>
            {[0, 1, 2, 3, 4, 5].map(n => <option key={n} value={n}>{n ? t('Up to {n}', { n }) : t('Direct only')}</option>)}
          </SelectField>
          <SelectField name={t('Walk per end')} value={walk} onChange={setWalk}>
            {[...new Set([0, 500, 800, 1000, 1500, 2000, 2500, Number(walk)])].sort((a, b) => a - b)
              .map(n => <option key={n} value={n}>{format(n)} {t('m')}</option>)}
          </SelectField>
          <SelectField name={t('Timetable')} value={String(typical)} onChange={v => setTypical(v === 'true')}>
            <option value="true">{t('Regular service')}</option><option value="false">{t('Dated incl. planned changes')}</option>
          </SelectField>
        </div>
        <div className="transit-checks" role="group" aria-label={t('Allowed modes')}>{Object.entries(MODES).map(([key, label]) =>
          <label key={key}><input type="checkbox" checked={modes.includes(key)} onChange={e => setModes(e.target.checked ? [...modes, key] : modes.filter(m => m !== key))} />{t(label)}</label>)}</div>
      </details>
      <button type="submit" className="transit-run" disabled={!modes.length}>{t(discover ? 'Find reachable areas' : 'Compare commutes')}</button>
      {!body && <div className="transit-checks"><label><input type="checkbox" checked={prefs.expanded}
        onChange={e => prefs.setExpanded(e.target.checked)} />{t('Open housing comparison with results')}</label></div>}
    </form>
    {body && <CompareResultsPanel key={JSON.stringify(body)} body={body} cancel={cancel} prefs={prefs} />}
  </>;
}

function ServiceCheck({ search }: { search: URLSearchParams }) {
  const [station, select] = useState(search.get('station') || '');
  const [route, line] = useState(search.get('route') || '');
  const [request, check] = useState<{ station: string; route: string }>();
  // Only an explicit action may contact live providers. Free-form addresses
  // are not station ids and cannot be submitted as live query parameters.
  const valid = (!station || /^[a-z]+:[\w.-]+$/i.test(station)) && (!route || /^[\w .-]{1,60}$/.test(route)) && !!(station || route.trim());
  return <>
    <form className="research-controls" onSubmit={event => { event.preventDefault(); if (valid) check({ station, route: route.trim() }); }}>
      <TransitInput label="Station / stop" value={station} onChange={value => { select(value); check(undefined); }} />
      <label>{t('Route code')}<input maxLength={60} value={route} onChange={e => { line(e.target.value); check(undefined); }} /></label>
      <button className="transit-run" type="submit" disabled={!valid}>{t('Check service now')}</button>
    </form>
    <p className="research-coverage">{t('Select a station for predictions or a route for service alerts.')}</p>
    {request && <LiveService {...request} />}
  </>;
}

export function TransitResearch({ quick, search }: { quick: boolean; search: URLSearchParams }) {
  const query = useQuery(transitStatus);
  const [task, choose] = useState(search.get('view') === 'history' ? 'history' : quick && search.get('view') === 'live' ? 'live' :
    quick && (search.has('nearby') || search.has('station')) ? 'nearby' : 'schedule');
  const [visited, setVisited] = useState([task]);
  const open = (next: string) => {
    if (!visited.includes(next)) setVisited([...visited, next]);
    choose(next);
  };
  return <>
    <div className="view-switch" role="group" aria-label={t('Transportation task')}>
      <button aria-pressed={task === 'schedule'} onClick={() => open('schedule')}>{t(quick ? 'Commute comparison' : 'Stations & routes')}</button>
      {quick && <button aria-pressed={task === 'nearby'} onClick={() => open('nearby')}>{t('Nearby access')}</button>}
      <button aria-pressed={task === 'history'} onClick={() => open('history')}>{t('Ridership & reliability')}</button>
      {quick && <button aria-pressed={task === 'live'} onClick={() => open('live')}>{t('Current service')}</button>}
    </div>
    {visited.includes('history') && <div hidden={task !== 'history'}><TransitTrends quick={quick} params={search} /></div>}
    {visited.includes('live') && <div hidden={task !== 'live'}><ServiceCheck search={search} /></div>}
    <div hidden={task === 'history' || task === 'live'}>
      <QueryResult query={query}>{({ default_date }) => {
        const day = search.get('date') || default_date;
        return <>
          {visited.includes('schedule') && <div hidden={task !== 'schedule'}>
            {quick ? <Compare {...{ search, day }} /> : <TransitSearch {...{ search, day }} />}
          </div>}
          {visited.includes('nearby') && <div hidden={task !== 'nearby'}><Nearby {...{ search, day }} /></div>}
          <p className="research-coverage">{t('Static schedules')} · MTA, NYC DOT & NYC Ferry.
            {quick && <>{t('Walking network')} © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>.</>}
            <a href="#/data-status">{t('Timetable coverage')} →</a></p>
        </>;
      }}</QueryResult>
    </div>
  </>;
}
