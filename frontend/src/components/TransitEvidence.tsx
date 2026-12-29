import { historyStatus, liveStatus, type HistoryStatus } from '../api/transitIntel';
import { useQuery } from '../api/useQuery';
import { numberLabel as n, nyClock, t } from '../i18n';
import { QueryResult } from './QueryResult';
import { feedStates } from './LiveService';
import { Table } from './Report';

const matches: Record<string, string> = {
  station: 'Station complexes', tram: 'Roosevelt Island Tramway', sir: 'Staten Island Railway', district: 'Unambiguous districts', bus: 'Bus ridership routes',
  platforms: 'Platform aliases', entrances: 'Entrance records', subway_performance: 'Subway performance lines',
  bus_performance: 'Bus performance routes', lirr: 'LIRR branches & totals', mnr: 'Metro-North branches & totals',
};
const displayed = (v: number | null) => v == null ? '—' : n(v);
function editionNote(text: string) {
  const [label, value] = text.split(': ');
  if (label === 'Partial coverage; missing months') return t('Partial coverage; missing months: {months}', { months: value });
  if (label === 'Missing dates') return t('Missing dates: {dates}', { dates: value });
  if (label === 'Source transfer exceptions retained') return t('Source transfer exceptions retained: {n}', { n: value });
  return t(text);
}
function Inventory({ data: d, lab }: { data: HistoryStatus; lab: boolean }) {
  if (!d.available) return <p className="data-gap">{t('No verified edition for this series. See Data Status.')}</p>;
  return <>
    <div className="data-entry"><p className="data-gaps"><strong>{t('Historical observations')}</strong> · DuckDB · {d.edition}</p>
      {lab && <p className="data-gaps">{t('Hourly estimates combine fare and payment classes once per complex or route. Transfers are a subset. Percentages stay with their original population.')}
        {' '}{t('Local queries this session: {count} · last query: {ms} ms', { count: n(d.queries), ms: displayed(d.last_ms) })}</p>}
    </div>
    {lab ? <div className="data-entry"><section className="data-climate">
      <Table caption={t('Source aggregation')} columns={['Source', 'Raw rows', 'Local rows', 'Compressed MiB'].map((title, i) => ({ title, num: i > 0 }))}
        rows={d.sources.map(s => [s.id, displayed(s.raw_rows), n(s.rows), s.bytes == null ? '—' : n(s.bytes / 1048576, 4)])} />
      <details className="data-notes"><summary>{t('Identifier matching')} · {d.static_edition}</summary>
        <p>{t('Distinct identifiers except for entrance records. A match does not imply unchanged historical service.')}</p>
        <Table caption={t('Matching coverage')} columns={['Source', 'Matched', 'Total', 'Unresolved'].map((title, i) => ({ title, num: i === 1 || i === 2 }))}
          rows={d.matching.map(m => [t(matches[m.kind] ?? m.kind), n(m.matched), n(m.total), m.unmatched.join(' · ') || '—'])} />
      </details>
      <details className="data-notes"><summary>{t('Geographic validation')} · {d.static_edition}</summary>
        {d.geography ? <>
          <p>{t('Rail stops intersecting mapped water: {count} of {total}. Ferry docks are excluded.', { count: n(d.geography.intersections), total: n(d.geography.rail) })}</p>
          <p>{t('Checked {samples} street windows and {vertices} route vertices against GTFS and TIGER/Line water polygons.', { samples: n(d.geography.samples), vertices: n(d.geography.vertices) })}</p>
          <small>{t('Checked')} · {d.geography.checked}</small>
        </> : <p>{t('No measurements recorded for this edition.')}</p>}
      </details>
    </section></div> : d.sources.map(s => <article className="data-entry" key={s.id}>
      <header><h3>{t(s.name)}</h3><span>{n(s.rows)} · {t('Local rows')}</span></header>
      <div className="data-period">{s.first} – {s.last}<p>{s.id === 'sayj-mze2' ? t('Preliminary daily estimates') :
        ['5wq4-mkjj', 'gxb3-akrn'].includes(s.id) ? t('Hourly estimates') : t('Monthly · dated on the first day')}</p></div>
      <div className="data-receipt"><p>{t('Published')} · {s.published ?? '—'}</p><p>{t('Acquired')} · {s.acquired ?? '—'}</p></div>
      <details className="data-notes"><summary>{t('Edition & source notes')} · {s.id}</summary>
        {s.notes.map(note => <p key={note}>{editionNote(note)}</p>)}<a href={'https://data.ny.gov/d/' + s.id}>{s.name}</a>
      </details>
    </article>)}
    <div className="data-entry"><p className="data-gaps">{t('Subway origin–destination estimates · selected pairs on demand, no local archive.')} · y2qv-fytt / 28vm-gjqr</p></div>
  </>;
}
const kinds = { trips: 'Trip updates', alerts: 'Service alerts', outages: 'Equipment outages', equipment: 'Equipment inventory' };
export function TransitEvidence({ lab }: { lab: boolean }) {
  const history = useQuery(historyStatus);
  const providers = useQuery(liveStatus);
  return <>
    <QueryResult query={history}>{data => <Inventory lab={lab} data={data} />}</QueryResult>
    <section className="data-entry"><div className="data-climate">
      <h3>{t('Live providers · last check')}</h3>
      <p>{t('Snapshot of provider checks in this session. Opening this table never contacts MTA. Times are New York local.')}</p>
      <QueryResult query={providers}>{({ feeds }) => <Table caption={t('Live providers · last check')}
        columns={['Feed', 'Status at check', 'Feed time', 'Retrieved', ...(lab ? ['Requests', 'Cache hits', 'Latency · ms'] : [])].map((title, i) => ({ title, num: i >= 4 }))}
        rows={feeds.map(f => [`${t(f.name)} · ${t(kinds[f.kind])}`, t(feedStates[f.state]), nyClock(f.feed_time), nyClock(f.retrieved),
          ...(lab ? [n(f.requests), n(f.cache_hits), displayed(f.latency_ms)] : [])])} />}</QueryResult>
      <a href="#/quick-analysis?metric=transit&view=live">{t('Check service now')} →</a>
    </div></section>
  </>;
}
