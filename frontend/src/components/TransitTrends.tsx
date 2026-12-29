import { useState } from 'react';
import { boroughs } from '../analysis/scope';
import { modeName } from '../api/transit';
import { type History, type HistoryParams, type HistoryRow, type Kind, type Metric, useHistory } from '../api/transitIntel';
import { dateLabel, numberLabel as n, t } from '../i18n';
import { QueryResult } from './QueryResult';
import { Export, Table } from './Report';
import { TransitFlows } from './TransitFlows';
import { DemandCoverage, EmptyHistory, HistoricalDefinition, HistoryNote, isRail, journeyMetric, measure, metricName, MetricPicker,
  metrics, PeriodPicker, Trend, volume } from './TransitHistory';
import { TransitInput } from './TransitInput';
import './transit-intel.css';

const questions = {
  yoy: 'Same months a year apart', monthly: 'Monthly system ridership', daily: 'Daily system ridership',
  station: 'Station-complex rankings', bus: 'Bus route rankings', profile: 'Hourly demand profile', reliability: 'Route performance',
};
const modesFor = (kind: Kind) => kind === 'bus' ? ['bus'] : kind === 'station' ? ['subway', 'sir'] :
  kind === 'profile' ? ['subway', 'bus', 'sir'] : ['subway', 'bus', 'lirr', 'mnr', 'sir'];
function profileLink(row: HistoryRow, result: History, query: HistoryParams) {
  const label = row.name || row.route || row.complex_id || t('Not reported');
  if (!row.matched || result.kind === 'reliability') return label;
  const q = new URLSearchParams({ metric: 'transit', view: 'history', kind: 'profile', mode: result.mode });
  if (row.station && /^subway:[a-z\d]+$/i.test(row.station)) q.set('station', row.station);
  else if (row.route && result.kind === 'bus') q.set('route', row.route);
  else return label;
  if (query.start) q.set('start', query.start);
  if (query.end) q.set('end', query.end);
  return <a href={'#/quick-analysis?' + q} title={t(questions.profile)}>{label} →</a>;
}
const signed = (v: number | null | undefined) => v == null ? '—' : `${v > 0 ? '+' : ''}${n(v)}%`;
function SeriesTable({ r, query }: { r: History; query: HistoryParams }) {
  const fields: [string, (row: HistoryRow) => React.ReactNode, boolean?][] = [];
  if (r.rows.some(row => row.date)) fields.push(['Observation', row => dateLabel(row.date!.slice(0, r.kind === 'daily' ? 10 : 7))]);
  if (r.kind === 'station') fields.push(['Station complex', row => profileLink(row, r, query)], ['Borough', row => t(row.borough || 'Not reported')]);
  if (r.kind === 'bus' || r.kind === 'reliability') fields.push(['Route', row => profileLink(row, r, query)]);
  if (r.rows.some(row => row.service)) fields.push(['Service', row => t(row.service ?? 'Not reported')]);
  if (r.rows.some(row => row.day)) fields.push(['Day type', row => t(row.day === 'weekday' ? 'Weekdays' : 'Weekends')]);
  if (r.rows.some(row => row.period)) fields.push(['Service period', row => t(row.period ?? 'Not reported')]);
  if (r.unit === 'incidents') fields.push(['Cause', row => t(row.category || 'Not reported')]);
  if (r.kind === 'profile') fields.push(['Hour · NYC', row => String(row.hour).padStart(2, '0') + ':00'],
    ['Per observed day', row => measure(row.average, 'rides'), true]);
  if (r.kind === 'yoy') fields.push(['Prior year', row => measure(row.prior, 'rides'), true]);
  fields.push([r.kind === 'reliability' ? metricName(r.metric as Metric, r.mode) :
    ['station', 'profile', 'bus'].includes(r.kind) ? volume(r.mode) : 'System ridership', row => measure(row.value, r.unit), true]);
  if (r.kind === 'yoy') fields.push(['Change', row => signed(row.change_pct), true]);
  if (r.rows.some(row => row.transfers != null)) fields.push(['Transfers included', row => measure(row.transfers, 'rides'), true]);
  if (r.rows.some(row => row.days != null)) fields.push(['Days observed', row => row.days, true]);
  return <Table caption={t(questions[r.kind])} columns={fields.map(([title, , num]) => ({ title, num }))}
    rows={r.rows.map(row => fields.map(([, render]) => render(row)))} />;
}
const exportKeys: (keyof HistoryRow)[] = ['date', 'observed_from', 'observed_through', 'day', 'hour', 'period', 'route', 'service', 'category',
  'complex_id', 'station', 'name', 'borough', 'district', 'value', 'transfers', 'days', 'average', 'prior', 'change_pct', 'population'];
function sourcePeriod(value: string | null, kind: Kind) {
  return value ? dateLabel(['monthly', 'yoy', 'reliability'].includes(kind) ? value.slice(0, 7) : value) : '—';
}
function Results({ query, quick }: { query: HistoryParams; quick: boolean }) {
  const [offset, page] = useState(0);
  const series = useHistory({ ...query, limit: query.kind === 'profile' ? 48 : quick && query.kind === 'reliability' && query.route ? 100 : 30, offset });
  return <section className="research-results research-values sheet report-sheet transit-series">
    <QueryResult query={series}>{r => <>
      <div className="section-head"><h2>{t(questions[r.kind])} · {t(modeName(r.mode))}</h2>
        <small>{t('Source coverage')} {sourcePeriod(r.first, r.kind)} – {sourcePeriod(r.last, r.kind)}</small></div>
      <DemandCoverage result={r} query={query} />
      {r.kind === 'reliability' && <HistoricalDefinition metric={r.metric as Metric} mode={r.mode} />}
      {r.kind === 'daily' && <small>{t('Preliminary daily estimates')}</small>}
      {r.summary && <p className="research-highlight">{t('{count} matched months', { count: r.summary.months })} · {n(r.summary.prior)} → {n(r.summary.value)} <strong>{signed(r.summary.change_pct)}</strong></p>}
      {!r.rows.length ? <EmptyHistory /> : <>
        {quick && <div className="intel-plots"><Trend result={r} /></div>}
        {['station', 'bus', 'profile'].includes(r.kind) && <p className="research-coverage">{t('Transfers are included. Estimates are neither unique riders nor evidence of crowding.')}</p>}
        <SeriesTable r={r} query={query} />
        <div className="intel-pages"><span>{n(offset + 1)}–{n(offset + r.rows.length)} / {n(r.total)}</span>
          {r.total > r.limit && <><button type="button" disabled={!offset} onClick={() => page(offset - r.limit)}>{t('Previous')}</button>
            <button type="button" disabled={offset + r.limit >= r.total} onClick={() => page(offset + r.limit)}>{t('Next')}</button></>}
          {!quick && <Export name={'mta-' + r.kind + '-' + r.offset} headers={['source', 'edition', 'mode', 'metric', 'unit', ...exportKeys]}
            rows={r.rows.map(row => [r.citation, r.edition, r.mode, r.metric, r.unit, ...exportKeys.map(k => {
              const value = row[k]; return typeof value === 'string' || typeof value === 'number' ? value : null;
            })])} />}
        </div>
      </>}
      <HistoryNote result={r} />
    </>}</QueryResult>
  </section>;
}
export function TransitTrends({ quick, params = new URLSearchParams(location.hash.split('?')[1]) }: { quick: boolean; params?: URLSearchParams }) {
  const [kind, question] = useState<Kind>(Object.keys(questions).find(k => k === params.get('kind')) as Kind || 'yoy');
  const [selected, modeChange] = useState(params.get('mode') || 'subway');
  const available = modesFor(kind);
  const mode = available.includes(selected) ? selected : available[0];
  const [station, choose] = useState(params.get('station') || '');
  const [other, compare] = useState('');
  const [route, line] = useState(params.get('route') || '');
  const [area, region] = useState(params.get('borough') || '');
  const [district, local] = useState(params.get('district') || '');
  const [day, shift] = useState(params.get('day') || 'all');
  const [hour, clock] = useState(params.get('hour') || '');
  const [period, time] = useState(params.get('period') || 'peak');
  const [indicator, setMetric] = useState<Metric>(Object.keys(metrics).find(k => k === params.get('indicator')) as Metric || 'cjtp');
  const metric = isRail(mode) ? 'otp' : mode === 'bus' && !journeyMetric(indicator) ? 'cjtp' : indicator;
  const [start, from] = useState(params.get('start') || '');
  const [end, through] = useState(params.get('end') || '');
  const hourly = ['bus', 'station', 'profile'].includes(kind);
  const needsStation = hourly && mode !== 'bus';
  // A hidden comparison must not silently turn a single-station profile into a sum.
  const target = (kind === 'station' && station ? [station, other] : [station]).filter(Boolean);
  const valid = !needsStation || target.every(id => /^subway:[a-z\d]+$/i.test(id));
  const performance = kind === 'reliability';
  const filters: HistoryParams = { kind, mode, start, end,
    ...(hourly && { day, hour, ...(needsStation ? { station: target.join(','), borough: area, district } : { route }) }),
    ...(performance && { route, metric, ...(journeyMetric(metric) ? { period } : ['subway', 'sir'].includes(mode) ? { day: day === 'weekend' ? day : 'weekday' } : {}) }),
  };
  const [query, run] = useState<HistoryParams | null>(valid ? filters : null);
  const changed = JSON.stringify(query) !== JSON.stringify(filters);
  return <>
    <form className="research-controls intel-filters" onSubmit={e => { e.preventDefault(); if (valid) run(filters); }}>
      <label>{t('Historical series')}<select value={kind} onChange={e => { question(e.target.value as Kind); line(''); }}>
        {Object.entries(questions).map(([value, label]) => <option key={value} value={value}>{t(label)}</option>)}
      </select></label>
      {available.length > 1 && <label>{t('Mode')}<select value={mode} onChange={e => { modeChange(e.target.value); line(''); choose(''); compare(''); }}>
        {available.map(m => <option key={m} value={m}>{t(modeName(m))}</option>)}
      </select></label>}
      {needsStation && <>
        <TransitInput label="Station complex" value={station} onChange={choose} placeholder="All complexes" />
        {kind === 'station' && station && <TransitInput label="Compare with" value={other} onChange={compare} placeholder="Optional second station" />}
        <label>{t('Borough')}<select value={area} onChange={e => { region(e.target.value); local(''); }}>
          <option value="">{t('All NYC')}</option>{boroughs.map(b => <option key={b} value={b.toUpperCase()}>{t(b)}</option>)}
        </select></label>
        {district && <button type="button" onClick={() => local('')}>{t('District')} {Number(district) % 100} ×</button>}
      </>}
      {(performance || hourly && mode === 'bus') && <label>{t('Routes · comma-separated')}<input type="search" value={route} maxLength={250} onChange={e => line(e.target.value)}
        placeholder={mode === 'bus' ? 'B41, M4' : mode === 'subway' ? '7, F' : t('All routes')} /></label>}
      {performance && <><MetricPicker mode={mode} value={metric} change={setMetric} />
        {(!isRail(mode) || mode === 'sir') && (journeyMetric(metric) ? <PeriodPicker peak value={period} change={time} /> :
          <PeriodPicker value={day === 'weekend' ? day : 'weekday'} change={shift} />)}</>}
      {hourly && <><label>{t('Day type')}<select value={day} onChange={e => shift(e.target.value)}>
        <option value="all">{t('All days')}</option><option value="weekday">{t('Weekdays')}</option><option value="weekend">{t('Weekends')}</option>
      </select></label><label>{t('Hour · NYC')}<select value={hour} onChange={e => clock(e.target.value)}>
        <option value="">{t('All hours')}</option>{Array.from({ length: 24 }, (_, h) => <option value={h} key={h}>{String(h).padStart(2, '0')}:00</option>)}
      </select></label></>}
      <label>{t('From')}<input type="date" min="2025-01-01" value={start} onChange={e => from(e.target.value)} /></label>
      <label>{t('Through (inclusive)')}<input type="date" min={start || '2025-01-01'} value={end} onChange={e => through(e.target.value)} /></label>
      <button type="submit" className="transit-run" disabled={!valid}>{t('Show observations')}</button>
    </form>
    <p className="research-coverage">{!valid ? t('Choose a subway station from the suggestions.') : changed ? t('Apply your selection to update the results.') :
      t('Blank filters use all available observations. Monthly series are dated on the first day.')}</p>
    {query && <Results key={JSON.stringify(query)} query={query} quick={quick} />}
    <TransitFlows />
  </>;
}
