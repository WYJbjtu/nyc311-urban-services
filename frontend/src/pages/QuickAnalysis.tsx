import { useState } from 'react';
import { preset, windowFor } from '../analysis/dates';
import type { DayRange } from '../analysis/dates';
import type { Snapshot } from '../api/snapshot';
import type { Query } from '../api/useQuery';
import { EmptyState, QueryResult } from '../components/QueryResult';
import { ProblemFilter, ScopedProblemFilter } from '../components/ProblemFilter';
import { t } from '../i18n';

const boroughs = ['Bronx', 'Brooklyn', 'Manhattan', 'Queens', 'Staten Island'] as const;
const views = ['Problems', 'Agencies', 'Areas', 'Closure time', 'Trends', 'Cross-tabulation'] as const;
type View = typeof views[number];
type Period = '7' | '30' | 'custom';

function viewAvailability(view: View, borough: string, category: string) {
  if (view === 'Problems' || view === 'Agencies') {
    return 'A ranked totals endpoint is required for this view.';
  }
  if (borough && view !== 'Areas') return 'The current report does not support a borough filter.';
  if (category && (view === 'Closure time' || view === 'Cross-tabulation')) {
    return 'The current report does not support a problem filter.';
  }
  return 'This report is not yet connected.';
}

export function QuickAnalysis({ snapshot }: { snapshot: Query<Snapshot> }) {
  // A single filter owner for every view. No report receives a subset of these filters.
  const [view, setView] = useState<View>('Problems');
  const [borough, setBorough] = useState('');
  const [category, setCategory] = useState('');
  const [period, setPeriod] = useState<Period>('30');
  const [custom, setCustom] = useState<DayRange>({ from: '', through: '' });
  const coverage = snapshot.state.kind === 'ready' ? snapshot.state.data.coverage : null;
  const range = coverage ? period === 'custom' ? custom : preset(coverage, period === '7' ? 7 : 30) : null;
  const bounds = coverage && range ? windowFor(range, coverage) : null;
  const first = coverage?.first.slice(0, 10), last = coverage?.last.slice(0, 10);

  return <>
    <fieldset className="sheet filter-sheet"><legend>{t('Filters')}</legend>
      <div className="filter-grid">
        <label>{t('Borough')}<select value={borough} onChange={e => setBorough(e.target.value)}>
          <option value="">{t('All NYC')}</option>
          {boroughs.map(b => <option key={b} value={b.toUpperCase()}>{t(b)}</option>)}
        </select></label>
        {bounds ? <ScopedProblemFilter selected={category} onSelect={setCategory} borough={borough} {...bounds} />
          : <ProblemFilter selected={category} onSelect={setCategory} note="A dated cohort is required for category counts." />}
        <div><label>{t('Date range')}<select disabled={!coverage} value={coverage ? period : ''}
          onChange={e => {
            const value = e.target.value as Period;
            if (value === 'custom' && !custom.from && range) setCustom(range);
            setPeriod(value);
          }}>
          {!coverage && <option value="">{t(snapshot.state.kind === 'ready' ? 'No dated coverage' : snapshot.state.kind === 'loading' ? 'Loading coverage…' : 'Coverage unavailable')}</option>}
          <option value="7">{t('Latest 7 calendar days')}</option><option value="30">{t('Latest 30 calendar days')}</option>
          <option value="custom">{t('Custom dates')}</option>
        </select></label>
        {coverage && period !== 'custom' && range && <small>{range.from} {t('through')} {range.through} · {t('observed dates may be partial')}</small>}
        </div>
      </div>
      {coverage && period === 'custom' && <div className="custom-dates">
        <label>{t('From')}<input type="date" value={custom.from} min={first} max={last}
          onChange={e => setCustom({ ...custom, from: e.target.value })} /></label>
        <label>{t('Through (inclusive)')}<input type="date" value={custom.through} min={first} max={last}
          onChange={e => setCustom({ ...custom, through: e.target.value })} /></label>
        <small>{t('Coverage: {first} through {last}. Observed dates may be partial.', { first, last })}</small>
        {!bounds && <p role="status">{t('Choose an ordered range within the available dates.')}</p>}
      </div>}
    </fieldset>
    <div className="view-switch" role="group" aria-label={t('Analysis view')}>
      {views.map(v => <button type="button" key={v} aria-pressed={v === view} onClick={() => setView(v)}>{t(v)}</button>)}
    </div>
    <section className="sheet report-sheet" aria-labelledby="report-heading"><h2 id="report-heading">{t(view)}</h2>
      <QueryResult query={snapshot}>{data => data.accepted === 0
        ? <EmptyState title="No accepted requests">The local snapshot is empty.</EmptyState>
        : !coverage ? <EmptyState title="No dated requests" />
        : <p className="message">{t(bounds ? viewAvailability(view, borough, category) : 'A valid date range is required.')}</p>
      }</QueryResult>
    </section>
  </>;
}
