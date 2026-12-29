import { useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { toneFor } from '../analysis/palettes';
import { format, object, useApi } from '../api/atlas';
import { catalogue as validateDates } from '../api/research';
import { transitStatus } from '../api/transit';
import { useQuery } from '../api/useQuery';
import { QueryResult } from '../components/QueryResult';
import { Table } from '../components/Report';
import { TransitEvidence } from '../components/TransitEvidence';
import { t } from '../i18n';
import { LabPage } from './Lab';
import './data-status.css';

const sources: Record<string, [string, string]> = {
  '311': ['NYC 311', 'requests'], hpd: ['HPD violations', 'issued notices'],
  buildings: ['Building inventory', 'buildings'], weather: ['Weather', 'measurements & estimates'],
  acs1: ['ACS one-year', 'estimate / MOE pairs'], acs5: ['ACS five-year', 'estimate / MOE pairs'],
  streeteasy: ['StreetEasy', 'monthly observations'], zori: ['Zillow ZORI', 'monthly observations'],
  hud: ['HUD ZIP SAFMR', 'ZIP × bedroom values'], fmr: ['HUD metro FMR', 'period × bedroom values'],
  geography: ['NYC geography', 'CDTA polygons'],
};
const families = [
  { name: 'NYC 311', description: 'Service requests by creation date', ids: ['311'], tone: '311' },
  { name: 'HPD Housing', description: 'Issued violations and building inventory', ids: ['hpd', 'buildings'], tone: 'hpd' },
  { name: 'ACS Census', description: 'Population and housing survey estimates', ids: ['acs1', 'acs5'], tone: 'acs' },
  { name: 'Weather', description: 'Station reports and county estimates', ids: ['weather'], tone: 'weather' },
  { name: 'Rental Market', description: 'Monthly series and HUD fiscal standards', ids: ['streeteasy', 'zori', 'hud', 'fmr'], tone: 'rental' },
  { name: 'Geographic Reference', description: 'Boundary edition and area crosswalks', ids: ['geography'], tone: '' },
];
interface Source {
  id: string; edition: string; count: number; first: string | null; last: string | null;
  complete_through: string | null; published: string | null; acquired: string; last_refresh: string;
  metrics: string[]; geographies: string[]; notes: string[]; partial: string[]; missing: string[];
  available: boolean; scoped_from?: string; missing_cells?: number; stations?: number;
  grid_scaled_through?: string; last_modified?: string; sqlite_bytes?: number;
  sources?: Record<string, Record<string, { first: string; last: string; count: number; days: number }>>;
}
interface Catalogue {
  datasets: Source[];
  lab: {
    transfer_bytes: number; storage_bytes: number; pages: number;
    baseline: { matched: number; changed: number; added_before_cutoff: number; missing_from_scope: number };
    spatial: { joined: number; unique_ids: number; nta_unique: number; missing: number;
      district_disagreements: number; district_comparable: number; boundary: string };
    measured: { label: string; median_ms: number; runs: number; ms: number[] }[];
  };
}
export function catalogue(v: unknown): Catalogue {
  validateDates(v);
  const data = object<Catalogue>(v);
  if (!data.lab || !Array.isArray(data.lab.measured) || !data.datasets.some(d => d.id === '311') ||
    data.datasets.some(d => typeof d.edition !== 'string' || typeof d.available !== 'boolean' ||
      !Number.isSafeInteger(d.count) || d.count < 0 || ![d.metrics, d.geographies, d.notes, d.missing, d.partial]
        .every(a => Array.isArray(a) && a.every(v => typeof v === 'string')))) throw Error('Invalid catalogue');
  return data;
}
const clock = (value: string | null) => value ? value.length === 10 ? value :
  new Date(value).toISOString().replace('T', ' ').slice(0, 16) + ' UTC' : t('Not reported');
const market = (d: Source) => ['streeteasy', 'zori'].includes(d.id);
const fiscal = (d: Source) => ['hud', 'fmr'].includes(d.id);
const survey = (d: Source) => ['acs1', 'acs5'].includes(d.id);

// A validity date is never a market observation; a survey end is not a release.
function latest(items: Source[]) {
  const available = items.filter(d => d.available);
  const last = (rows: Source[]) => rows.map(d => d.last).filter(Boolean).sort().at(-1);
  if (!available.length) return '—';
  if (available.some(survey)) {
    const release = available.map(d => d.published).filter(Boolean).sort().at(-1);
    return release ? t('Released {date}', { date: release.slice(0, 10) }) : t('Survey to {date}', { date: last(available) });
  }
  if (available.some(market)) return t('Market · {date}', { date: last(available.filter(market))?.slice(0, 7) });
  if (available.every(fiscal)) return t('HUD to {date}', { date: last(available) });
  if (available[0].id === 'geography') return available[0].edition;
  if (available[0].id === 'weather') {
    const weather = available[0];
    const grid = Object.values(weather.sources?.grid ?? {}).map(row => row.last).sort().at(-1);
    return `${t(grid && grid === weather.last ? 'Grid' : 'Weather stations')} · ${weather.last}`;
  }
  return last(available) ?? available[0].published?.slice(0, 10) ?? t('Reference snapshot');
}
function condition(items: Source[]) {
  if (!items.some(d => d.available)) return 'Unavailable';
  if (items.some(d => !d.available)) return 'Partly available';
  const gaps = items.some(d => d.missing.length || d.missing_cells);
  const partial = items.some(d => d.partial.length || (d.last && d.complete_through !== d.last));
  if (gaps) return partial ? 'Gaps · provisional' : 'Available with gaps';
  return partial ? 'Provisional period' : 'Available';
}

const products: Record<string, string> = { ghcnd: 'Daily stations', hourly: 'Hourly → daily', grid: 'County grid' };
// Only known publisher templates are localized. Preserve unmatched notes and
// metric identifiers so a revised upstream definition cannot be mistranslated.
function sourceText(note: string) {
  const calendar = note.match(/^Calendar extent differs from declared (\d{8}–\d{8})\.$/);
  if (calendar) return t('Calendar extent differs from declared {range}.', { range: calendar[1] });
  const daily = note.match(/^GHCN-Daily through (\d{4}-\d\d-\d\d); station and variable coverage varies\.$/);
  if (daily) return t('GHCN-Daily through {date}; station and variable coverage varies.', { date: daily[1] });
  const county = note.match(/^County estimates TAVG\/PRCP through (\d{4}-\d\d-\d\d), preliminary after (\d{4}-\d\d-\d\d)\.$/);
  if (county) return t('County estimates TAVG/PRCP through {last}, preliminary after {cutoff}.', { last: county[1], cutoff: county[2] });
  const blanks = note.match(/^City and borough coverage only\. (\d+) blanks, not imputed as zero\.$/);
  if (blanks) return t('City and borough coverage only. {n} blanks, not imputed as zero.', { n: blanks[1] });
  const gaps = note.match(/^(ghcnd|hourly|grid) (\w+): (\d+) days? without reports$/);
  if (gaps) return t('{source} {variable}: {n} days without reports', { source: t(products[gaps[1]]), variable: gaps[2], n: gaps[3] });
  return t(note);
}
function WeatherCoverage({ d }: { d: Source }) {
  return <div className="data-climate">
    <p>{t('{n} stations · Dates vary by product and variable. County grid scaled through {date}.', { n: d.stations, date: d.grid_scaled_through })}</p>
    {d.sources && <Table caption="Weather coverage by product and variable"
      columns={['Product', 'Variable', 'First day', 'Last day', 'Days', 'Cells'].map((title, i) => ({ title, num: i >= 4 }))}
      rows={Object.entries(d.sources).flatMap(([product, variables]) => Object.entries(variables).map(([key, v]) =>
        [t(products[product] ?? product), key, v.first, v.last, format(v.days), format(v.count)]))} />}
  </div>;
}
function Entry({ d }: { d: Source }) {
  const [name, unit] = sources[d.id] ?? [d.id, 'observations'];
  const period = fiscal(d) ? 'Valid' : survey(d) ? 'Survey' : 'Observed';
  return <article className="data-entry">
    <header><h3>{t(name)}</h3>{d.available ? <span><strong>{format(d.count)}</strong> {t(unit === 'requests' ? 'service requests' : unit)}</span> : t('Unavailable')}</header>
    <div className="data-period">
      <p>{d.first ? `${t(period)} ${d.first} – ${d.last}` : t('Reference snapshot')}</p>
      {d.scoped_from && d.scoped_from !== d.first && <p>{t('Coverage starts {date}; observed dates start at the first event.', { date: d.scoped_from })}</p>}
      {d.complete_through && !survey(d) && !fiscal(d) && d.id !== 'weather' &&
        <p>{t(market(d) ? 'City & boroughs through {date}' : 'Complete through {date}', { date: d.complete_through })}</p>}
      {!!d.partial.length && <p className="data-gap">{t('Provisional')}: {d.partial.map(x => x.slice(0, 7)).join(', ')}</p>}
      {!!d.missing_cells && <p className="data-gap">{t('{n} local series gaps · not zero', { n: format(d.missing_cells) })}</p>}
      {fiscal(d) && !!d.missing.length && <p className="data-gap">{t('Not available')}: {d.missing.map(sourceText).join(' · ')}</p>}
    </div>
    <div className="data-receipt">
      <p>{t('Last refresh')} · {clock(d.last_refresh)}</p>
      <p>{t('Published')} · {clock(d.published)}</p>
    </div>
    {d.id === 'weather' && <WeatherCoverage d={d} />}
    {!fiscal(d) && !!d.missing.length && <p className="data-gap data-gaps">{t('Missing')}: {d.missing.map(sourceText).join(' · ')}</p>}
    <details className="data-notes"><summary>{t('Edition & source notes')}<span className="sr-only"> · {t(name)}</span></summary>
      {d.notes.map(note => <p key={note}>{sourceText(note)}</p>)}
      <p>{d.geographies.map(s => t(s)).join(' · ')}</p>
      <p>{d.metrics.map((m, i) => <span key={m}>{i > 0 && ' · '}<span title={m}>{t(m)}</span></span>)}</p>
      <p>{t('Acquired')} · {clock(d.acquired)}</p>
      {d.last_modified && <p>{t('Provider file modified')} · {clock(d.last_modified)}</p>}
      <code>{d.edition}</code>
    </details>
  </article>;
}
function TransitEvidencePanel({ lab }: { lab: boolean }) {
  const [opened, load] = useState(false);
  return <details className="data-transport" onToggle={e => { if (e.currentTarget.open) load(true); }}>
    <summary>{t(lab ? 'Historical queries & live provider measurements' : 'Ridership, operational reliability & live providers')}</summary>
    {opened && <>
      <p className="data-scroll-tip">{t('Scroll wide tables sideways to see more columns.')}</p>
      <TransitEvidence lab={lab} />
    </>}
  </details>;
}
function TransitFamily() {
  const query = useQuery(transitStatus);
  const feeds = query.state.kind === 'ready' ? query.state.data.feeds : [];
  const accepted = feeds.filter(f => f.available);
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'America/New_York' }).format(new Date());
  const current = accepted.filter(f => f.start <= today && today <= f.end);
  const latestReceipt = accepted.map(f => f.acquired).filter(Boolean).sort().at(-1);
  const condition = query.state.kind === 'loading' ? 'Checking…' : !accepted.length ? 'Unavailable' :
    current.length !== feeds.length ? t('{current}/{total} in date', { current: current.length, total: feeds.length }) : 'Available';
  return <details className="data-family">
    <summary>
      <strong style={{ borderColor: 'var(--accent)' }}>{t('Transportation')}</strong>
      <span className="data-desc">{t('Timetables, walking, history & live feeds')}</span>
      <span className="data-last">{latestReceipt ? t('Timetables · {date}', { date: latestReceipt.slice(0, 10) }) : '—'}</span>
      <span className={condition === 'Available' ? 'data-ok' : 'data-gap'}>{t('Static')}: {t(condition)}</span>
      <ChevronDown size={18} aria-hidden="true" />
    </summary>
    <TransitEvidencePanel lab={false} />
    <QueryResult query={query}>{({ edition, feeds, graph }) => <>
      {typeof graph.walk_nodes === 'number' && typeof graph.walk_edges === 'number' && <div className="data-entry">
        <header><h3>{t('Pedestrian network')}</h3><span>© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a></span></header>
        <p>{t('{nodes} nodes · {edges} walking edges', { nodes: format(graph.walk_nodes), edges: format(graph.walk_edges) })}</p>
        <p>{t('{connected} stops linked · {missing} without a verified link', { connected: graph.walk_stops, missing: graph.walk_unsnapped })}</p>
      </div>}
      <div className="data-entry"><p className="data-gaps">{t('Edition')} {edition} · {t('Calendar ranges checked against {date} in New York. Specific dates depend on service exceptions. The subway supplement replaces the regular schedule where applicable; these are not live arrivals.', { date: today })}</p></div>
      {feeds.map(f => <article key={f.feed} className="data-entry">
        <header><h3>{t(f.name)}</h3>{f.available ? <span>{t('{routes} routes · {trips} trips', { routes: format(f.routes), trips: format(f.trips) })}</span> :
          <span className="data-gap">{t('Unavailable')}</span>}</header>
        <div className="data-period">{f.available ? <>
          <p>{t('Service {start} – {end}', { start: f.start, end: f.end })}</p>
          {!current.includes(f) && <p className="data-gap">{t('Outside today’s date range')}</p>}
          <p>{t('{stops} stop records · {times} stop times', { stops: format(f.stops), times: format(f.stop_times) })}</p>
        </> : t('No verified timetable')}</div>
        <div className="data-receipt"><p>{t('Acquired')} · {clock(f.acquired)}</p><p>{t('Version')} · {f.version || t('Not reported')}</p></div>
        {f.note && <p className="data-gaps">{sourceText(f.note)}</p>}
      </article>)}
      <a className="data-lookup" href="#/detailed-search?metric=transit">{t('Find stations & scheduled routes')} →</a>
    </>}</QueryResult>
  </details>;
}

export function DataStatus() {
  const query = useApi('research/status', {}, catalogue);
  return <QueryResult query={query}>{({ datasets }) => <>
    <p className="data-intro">{t('Open a family for observation periods, refresh times and source restrictions. Reloading this page does not acquire new data.')}</p>
    <section className="data-list" aria-label={t('Data families')}>
      <div className="data-labels" aria-hidden="true"><span>{t('Data family')}</span><span>{t('Coverage')}</span><span>{t('Latest observation / release')}</span><span>{t('Availability')}</span></div>
      {families.map(({ name, description, ids, tone }) => {
        const items = datasets.filter(d => ids.includes(d.id));
        const status = condition(items);
        return <details className="data-family" key={name}>
          <summary>
            <strong style={{ borderColor: tone ? toneFor(tone) : 'var(--control-rule)' }}>{t(name)}</strong>
            <span className="data-desc">{t(description)}</span>
            <span className="data-last">{latest(items)}</span>
            <span className={status === 'Available' ? 'data-ok' : 'data-gap'}>{t(status)}</span>
            <ChevronDown size={18} aria-hidden="true" />
          </summary>
          {items.map(d => <Entry key={d.id} d={d} />)}
          {!items.length && <p className="data-entry">{t('No edition in the local catalogue.')}</p>}
          {items.some(fiscal) && <a className="data-lookup" href="#/detailed-search?metric=hud">{t('Look up HUD fiscal standards')} →</a>}
        </details>;
      })}
      <TransitFamily />
    </section>
    <p className="data-foot">{t('Dates follow each source’s calendar. Survey and fiscal periods are not daily observations. Refresh times are UTC.')}</p>
  </>}</QueryResult>;
}

const graphMetrics: Record<string, string> = {
  algorithm: 'Routing algorithm', physical_nodes: 'Routing stops & stations', indexed_trips: 'Indexed trips',
  calls: 'Stop times', transfer_links: 'Directed transfer links', walk_nodes: 'Pedestrian nodes', walk_edges: 'Walking edges',
  sampled_ntas: 'Residential NTAs sampled', storage_bytes: 'Edition footprint · MiB', build_seconds: 'Index build · seconds',
  route_ms: 'Single journey · ms', batch_ms: 'Batch comparison · ms',
};
function TransitLab() {
  const query = useQuery(transitStatus);
  return <>
    <div className="data-lab-head"><h2>{t('Transportation network')}</h2><a href="#/quick-analysis?metric=transit">{t('Compare commutes')} →</a></div>
    <QueryResult query={query}>{({ edition, graph, feeds }) => <div className="data-lab">
      <section className="lab-verification">
        <h3>{t('Timetables & routing')}</h3>
        <p>{t('{count} of {total} feeds available', { count: feeds.filter(f => f.available).length, total: feeds.length })} · {edition}</p>
        <p>{t('Static GTFS tables in a separate DuckDB image. Each identifier is scoped to its feed. The regular and supplemented subway schedules are alternative editions, not parallel services.')}</p>
        <p>{t('Reverse scans work back from the destination, adding rides and walking links in rounds. Origins share the same timetable scan. The calendar accounts for exceptions and trips after midnight.')}</p>
        {graph.benchmark_date && <p>{t('Activation check · {date} at 08:00 New York time. One dated trip with itinerary, then a regular-service scan from {n} anchors at three departure times. {complete} had paths for all three. One run each; no HTTP or rendering.',
          { date: graph.benchmark_date, n: graph.batch_origins, complete: graph.batch_complete })}</p>}
        <details><summary>{t('Route & trip definitions by feed')}</summary>
          <p className="data-scroll-tip">{t('Scroll wide tables sideways to see more columns.')}</p>
          <Table caption="Timetable definitions, not daily runs" columns={[
            { title: 'Feed' }, { title: 'Routes', num: true }, { title: 'Trips', num: true }, { title: 'Stop times', num: true },
          ]} rows={feeds.map(f => [t(f.name), ...[f.routes, f.trips, f.stop_times].map(value => f.available ? format(value) : '—')])} />
        </details>
      </section>
      <section className="lab-verification">
        <h3>{t('Routing index & measurements')}</h3>
        <dl className="lab-facts">{Object.entries(graphMetrics).map(([key, label]) => {
          const value = graph[key];
          return value != null && <div key={key}><dt>{t(label)}</dt>
            <dd>{typeof value === 'number' ? key === 'storage_bytes' ? mib(value) : format(value) : t(value)}</dd></div>;
        })}</dl>
        <details><summary>{t('Additional graph & acquisition measures')}</summary>
          <dl className="lab-facts">{Object.entries(graph).filter(([key]) => !Object.hasOwn(graphMetrics, key)).map(([name, value]) =>
            <div key={name}><dt title={name}>{t(name.replaceAll('_', ' '))}</dt><dd>{typeof value === 'number' ? format(value) : value}</dd></div>)}</dl>
        </details>
      </section>
    </div>}</QueryResult>
    <TransitEvidencePanel lab />
  </>;
}

const mib = (bytes: number) => format(bytes / 1048576);
function CurrentLab({ datasets, lab }: Catalogue) {
  const events = datasets.find(d => d.id === '311')!;
  const { spatial: s, baseline: b } = lab;
  const coverage = events.count ? `${format(100 * s.nta_unique / events.count)}%` : '—';
  return <>
    <div className="data-lab-head">
      <h2>{t('Research platform')}</h2><a href="#/data-status">{t('Source coverage & editions')} →</a>
    </div>
    <div className="data-lab">
      <section className="lab-inventory">
        <h3>{t('Active read models')}</h3>
        <p className="data-scroll-tip">{t('Scroll wide tables sideways to see more columns.')}</p>
        <Table caption="Dataset sizes and last refresh (UTC)" columns={[
          { title: 'Source' }, { title: 'Storage' }, { title: 'MiB', num: true }, { title: 'Count', num: true }, { title: 'Refresh · UTC' },
        ]} rows={datasets.map(d => {
          const [name, unit] = sources[d.id] ?? [d.id, 'observations'];
          const engine = d.id === '311' ? 'DuckDB' : market(d) || fiscal(d) ? 'JSON' : d.id === 'geography' ? 'Reference' : 'SQLite';
          const bytes = d.id === '311' ? lab.storage_bytes : d.sqlite_bytes;
          return [<>{t(name)}<small>{t(unit)}</small></>, t(engine), d.id === 'buildings' ? t('Shared') : bytes == null ? '—' : mib(bytes),
            format(d.count), clock(d.last_refresh).replace(' UTC', '')];
        })} />
        <p className="data-foot">{t('MiB covers database images only. HPD inventory shares the violations file. A dash means size not reported. Counts use different units.')}</p>
      </section>
      <section className="lab-verification">
        <h3>{t('311 integrity & spatial coverage')}</h3>
        <dl className="lab-facts">
          <div><dt>{t('Creation dates')}</dt><dd>{events.first} – {events.last}</dd></div>
          <div><dt>{t('Distinct IDs / accepted requests')}</dt><dd>{format(s.unique_ids)} / {format(events.count)}</dd></div>
          <div><dt>{t('Unique NTA assignments')}</dt><dd>{format(s.nta_unique)} · {coverage}</dd></div>
        </dl>
        <details><summary>{t('Ingestion, reconciliation & district checks')}</summary>
          <p>{t('{pages} checked pages · {size} MiB CSV. Source controls by month, day and reported borough. The read-only DuckDB image is ordered by creation time and ID, with a unique ID index.',
            { pages: format(lab.pages), size: mib(lab.transfer_bytes) })}</p>
          <p>{t('Academic comparison window: {matched} matched, {changed} changed, {added} added and {missing} no longer in scope. December 2024 is archived separately.',
            { matched: format(b.matched), changed: format(b.changed), added: format(b.added_before_cutoff), missing: format(b.missing_from_scope) })}</p>
          <p>{s.boundary} · {t('{joins} spatial joins, {missing} missing points. Reported and assigned districts differ for {diff} of {total} comparable requests.',
            { joins: format(s.joined), missing: format(s.missing), diff: format(s.district_disagreements), total: format(s.district_comparable) })}</p>
        </details>
        <h3>{t('DuckDB · local read latency')}</h3>
        {lab.measured.length ? <div className="data-timings">
          <Table caption="Recorded research edition query performance" columns={[
            { title: 'Query' }, { title: 'Runs', num: true }, { title: 'Median · ms', num: true },
          ]} rows={lab.measured.map(q => [t(q.label), q.runs, q.median_ms.toFixed(3)])} />
          <details><summary>{t('Timing method & individual runs')}</summary>
            <p>{t('Warm local reads for this edition, not live timers. Excludes HTTP, model calls and rendering.')}</p>
            {lab.measured.map(q => <p key={q.label}><strong>{t(q.label)}</strong> · {q.ms.join(', ')} ms</p>)}
          </details>
        </div> : <p>{t('No measurements recorded for this edition.')}</p>}
      </section>
    </div>
  </>;
}
export function ResearchLab() {
  const query = useApi('research/status', {}, catalogue);
  const [archive, showArchive] = useState(false);
  return <div className="research-lab">
    <div className="lab-switch" role="group" aria-label={t('Database edition')}>
      <button aria-pressed={!archive} onClick={() => showArchive(false)}>{t('Current research')}</button>
      <button aria-pressed={archive} onClick={() => showArchive(true)}>{t('Academic archive · PostgreSQL')}</button>
    </div>
    {archive ? <>
      <div className="data-lab-head"><h2>{t('Original PostgreSQL experiments')}</h2></div>
      <p className="data-intro">{t('Recorded course results only. These measurements describe the original PostgreSQL / PostGIS database, not the current research platform.')}</p>
      <p className="data-scroll-tip">{t('Scroll wide tables sideways to see more columns.')}</p>
      <LabPage archive />
    </> : <><QueryResult query={query}>{data => <CurrentLab {...data} />}</QueryResult><TransitLab /></>}
  </div>;
}
