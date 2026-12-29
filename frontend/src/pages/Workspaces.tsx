import { Database, Layers, LibraryBig } from 'lucide-react';
import type { Snapshot } from '../api/snapshot';
import type { Query } from '../api/useQuery';
import { EmptyState, QueryResult } from '../components/QueryResult';
import { locale, t } from '../i18n';

type Props = { snapshot: Query<Snapshot> };
const levels = [
  ['New York City', 'Citywide snapshot'],
  ['Borough', 'Reported borough totals'],
  ['Neighborhood', 'Reviewed boundaries required'],
  ['Street and local area', 'Approved local aggregates only'],
];

export function Explore({ snapshot }: Props) {
  return <div className="atlas-layout">
    <aside className="sheet regional" aria-labelledby="regional-heading">
      <div className="section-marker"><Layers aria-hidden="true" size={18} />{t('Regional statistics')}</div>
      <h2 id="regional-heading" className="place">{t('New York City')}</h2>
      <QueryResult query={snapshot}>{data => <>
        <dl className="metrics">
          <div><dt>{t('Accepted requests')}</dt><dd className="metric">{data.accepted.toLocaleString(locale())}</dd></div>
          <div><dt>{t('Creation range · source wall time')}</dt><dd>{data.coverage
            ? <>{data.coverage.first.replace('T', ' ')} <span className="range-to">{t('to')}</span> {data.coverage.last.replace('T', ' ')}</>
            : t('No dated records')}</dd></div>
        </dl>
        {data.accepted === 0 && <EmptyState title="Local snapshot is empty" />}
      </>}</QueryResult>
    </aside>
    <section className="index-section" aria-labelledby="levels-heading">
      <h2 id="levels-heading">{t('Geographic index')}</h2>
      <ol className="index-list">{levels.map(([unit, meaning], index) => <li key={unit}>
        <span aria-hidden="true" className="folio">0{index + 1}</span>
        <span className="unit">{t(unit)}</span><span className="muted">{t(meaning)}</span>
      </li>)}</ol>
      <p className="footnote">{t('Boundary navigation is not yet available. Individual request locations are not shown.')}</p>
    </section>
  </div>;
}

export function DetailedSearch({ snapshot }: Props) {
  return <section className="sheet text-sheet">
    <h2>{t('Service requests')}</h2>
    <QueryResult query={snapshot}>{data => data.accepted === 0
      ? <EmptyState title="No accepted requests">The local snapshot contains no records to search.</EmptyState>
      : <p className="message">{t('Request filters, results and detail are not yet available in this workspace.')}</p>
    }</QueryResult>
  </section>;
}

export function DatabaseLab() {
  return <section className="sheet text-sheet" aria-labelledby="evidence-title">
    <h2 id="evidence-title">{t('Evidence register')}</h2>
    <dl className="register">
      <div><dt><Database size={18} aria-hidden="true" />{t('Schema')}</dt><dd>{t('NYC snapshot')} · <code>0001_nyc311_snapshot</code></dd></div>
      <div><dt><LibraryBig size={18} aria-hidden="true" />{t('Query definitions')}</dt><dd>{t('Six SQL contracts in the repository')}</dd></div>
      <div><dt>{t('Plans and storage')}</dt><dd>{t('Real-data benchmark results pending')}</dd></div>
    </dl>
    <p className="footnote">{t('Repository evidence, not a live database inspection.')}</p>
  </section>;
}
