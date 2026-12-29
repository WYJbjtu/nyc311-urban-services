import { useCallback, useEffect, useMemo, useState } from 'react';
import { type InsightProps, type TransitEmphasis } from '../analysis/transitAtlas';
import { type History, type HistoryParams, type Metric, historyStatus, monthRange, recentMonth, transitMonths, useHistory } from '../api/transitIntel';
import { useQuery } from '../api/useQuery';
import { dateLabel, numberLabel as n, t } from '../i18n';
import { LiveService } from './LiveService';
import { QueryResult } from './QueryResult';
import { DemandCoverage, EmptyHistory, HistoricalDefinition, HistoryNote, isRail, journeyMetric, measure, MetricPicker, PeriodPicker, SelectedProfile, Trend, volume } from './TransitHistory';
import './transit-intel.css';

const EMPTY: TransitEmphasis = {};
export function demandMarks(result: History): TransitEmphasis {
  const demand: Record<string, number> = {};
  for (const row of result.rows) {
    if (row.value == null || !row.station) continue;
    // The same source total may identify a complex OR its representative, but never
    // allocate it once for every line, entrance, platform or member station.
    if (row.complex_id) demand[row.complex_id] = row.value;
    demand[row.station] = row.value;
  }
  return { demand };
}
export function performanceMarks(result: History): TransitEmphasis {
  // A map key represents a single published series in one month. Suppress ambiguous
  // bus service types, and do not colour stops with a line-level measurement.
  if (!result.better || result.unit === 'incidents') return EMPTY;
  const month = result.rows[0]?.date;
  const rows = result.rows.filter(r => r.date === month && r.route && r.value != null);
  const values = rows.map(r => r.value!);
  const low = Math.min(...values), high = Math.max(...values);
  const performance: Record<string, number> = {};
  for (const row of rows) {
    if (rows.filter(r => r.route === row.route).length !== 1) continue;
    const score = high === low ? .5 : (row.value! - low) / (high - low);
    performance[row.route!] = result.better === 'higher' ? score : 1 - score;
  }
  return { performance };
}
function More({ filters }: { filters: HistoryParams }) {
  const q = new URLSearchParams({ metric: 'transit', view: 'history' });
  for (const [k, v] of Object.entries(filters)) if (v && !['limit', 'offset'].includes(k)) q.set(k === 'metric' ? 'indicator' : k, String(v));
  return <a className="intel-more" href={'#/quick-analysis?' + q}>{t('Compare periods & routes')} →</a>;
}
function Demand({ props, filters }: { props: InsightProps; filters: HistoryParams }) {
  const { station, selectStation, selectRoute, onEmphasis } = props;
  const bus = filters.kind === 'bus';
  const query = useHistory(filters);
  const result = query.state.kind === 'ready' ? query.state.data : null;
  const marks = useMemo(() => result && !bus ? demandMarks(result) : EMPTY, [result, bus]);
  useEffect(() => { onEmphasis(marks); return () => onEmphasis(EMPTY); }, [marks, onEmphasis]);
  return <QueryResult query={query}>{r => {
    const selected = station && !bus ? r.rows.find(row => row.stations?.includes(station) || row.station === station) : null;
    const focused = bus ? filters.route : station;
    const profile: HistoryParams = { ...filters, station: !bus ? station : '', borough: '', district: '' };
    const rows = selected ? [selected] : r.rows.slice(0, 5);
    return <>
      <DemandCoverage result={r} query={filters} />
      <small>{bus ? t('Systemwide route totals, not stop counts.') : t('Larger circles mean more estimated entries at a complex, not crowding.')}</small>
      {station && !bus && !selected && <p>{t('No matched complex here for this period. Showing the area ranking.')}</p>}
      {rows.length ? <div className="intel-list">{rows.map(row => <button type="button" key={row.complex_id ?? row.route}
        disabled={bus ? !row.route || row.matched === false : !row.station} aria-pressed={selected === row || !!bus && row.route === filters.route}
        onClick={() => bus ? selectRoute(row.route!, 'bus') : selectStation(row.station!)}>
        <span>{row.name ?? row.route}{row.transfers != null && <small>{t('Includes {count} transfers', { count: n(row.transfers) })}</small>}</span>
        <strong>{measure(row.value, r.unit)}</strong></button>)}</div> : <EmptyHistory />}
      {focused && (selected || bus) && rows.length > 0 ? <SelectedProfile filters={profile} /> :
        <p>{t(bus ? 'Choose a route to see its hourly profile.' : 'Select a complex to compare weekday and weekend peaks.')}</p>}
      <More filters={selected ? { ...profile, kind: 'profile' } : filters} />
      <HistoryNote result={r} />
    </>;
  }}</QueryResult>;
}
function ObservationMonth({ value, change, latest = false }: { value: string; change: (value: string) => void; latest?: boolean }) {
  const [months] = useState(() => transitMonths());
  return <label>{t('Observation month')}<select value={value} onChange={e => change(e.target.value)}>
    {latest && <option value="">{t('Latest observation')}</option>}
    {months.map(m => <option key={m} value={m}>{dateLabel(m)}</option>)}
  </select></label>;
}
function Ridership({ props }: { props: InsightProps }) {
  const { mode, route, borough, district } = props;
  const bus = mode === 'bus';
  const [choice, select] = useState('');
  const [day, setDay] = useState('all');
  const status = useQuery(historyStatus);
  if (mode && !['subway', 'bus', 'sir'].includes(mode)) return <SystemDemand mode={mode} />;
  return <QueryResult query={status}>{data => {
    const month = choice || recentMonth(data, bus);
    if (!month) return <SystemDemand mode={bus ? 'bus' : mode || 'subway'} />;
    const filters: HistoryParams = { ...monthRange(month), kind: bus ? 'bus' : 'station', mode: mode || 'subway',
      ...(bus ? { route } : { borough, district }), day, limit: 500 };
    return <><h3>{volume(filters.mode!)}</h3>
      <div className="intel-fields"><ObservationMonth value={month} change={select} />
        <label>{t('Day type')}<select value={day} onChange={e => setDay(e.target.value)}><option value="all">{t('All days')}</option>
          <option value="weekday">{t('Weekdays')}</option><option value="weekend">{t('Weekends')}</option></select></label></div>
      <Demand props={props} filters={filters} />
    </>;
  }}</QueryResult>;
}
function SystemDemand({ mode }: { mode: string }) {
  const query = useHistory({ kind: 'monthly', mode });
  if (mode === 'ferry') return <p>{t('No MTA history for this service. Choose another mode.')}</p>;
  return <QueryResult query={query}>{r => <><p>{t('System totals only. No local series in this edition.')}</p>
    <Trend result={r} /><More filters={{ mode, kind: 'monthly' }} /><HistoryNote result={r} /></>}</QueryResult>;
}
function Reliability({ props }: { props: InsightProps }) {
  const { route, onEmphasis, selectRoute } = props;
  const mode = props.mode || 'subway';
  const [indicator, setMetric] = useState<Metric>('cjtp');
  const [period, setPeriod] = useState('peak');
  const [day, setDay] = useState('weekday');
  const [month, select] = useState('');
  const metric = isRail(mode) ? 'otp' : mode === 'bus' && !journeyMetric(indicator) ? 'cjtp' : indicator;
  const peak = journeyMetric(metric);
  const filters: HistoryParams = { kind: 'reliability', mode, metric, route, limit: 500, ...monthRange(month),
    ...(peak ? { period } : ['subway', 'sir'].includes(mode) ? { day } : {}) };
  const query = useHistory(filters);
  const result = query.state.kind === 'ready' ? query.state.data : null;
  const marks = useMemo(() => result ? performanceMarks(result) : EMPTY, [result]);
  useEffect(() => { onEmphasis(marks); return () => onEmphasis(EMPTY); }, [marks, onEmphasis]);
  return <>
    <div className="intel-fields"><MetricPicker mode={mode} value={metric} change={setMetric} />
      {(!isRail(mode) || mode === 'sir') && <PeriodPicker peak={peak} value={peak ? period : day} change={peak ? setPeriod : setDay} />}
      <ObservationMonth value={month} change={select} latest /></div>
    <HistoricalDefinition metric={metric} mode={mode} />
    <QueryResult query={query}>{r => {
      const latest = r.rows[0]?.date;
      const rows = r.rows.filter(row => row.date === latest);
      if (r.better) rows.sort((a, b) => a.value == null ? 1 : b.value == null ? -1 : (a.value - b.value) * (r.better === 'higher' ? -1 : 1));
      return <>{latest && <h3>{dateLabel(latest.slice(0, 7))} · {t('Historical routes')}</h3>}
        {rows.length ? <div className="intel-list">{rows.slice(0, 10).map((row, i) => <button type="button" key={i}
          disabled={!row.route || row.matched === false} onClick={() => selectRoute(row.route!, mode)}>
          <span>{row.route} {row.category && t(row.category)} {row.service && t(row.service)}</span><strong>{measure(row.value, r.unit)}</strong>
        </button>)}</div> : <EmptyHistory />}
        {Object.keys(marks.performance ?? {}).length > 1 && <small className="intel-scale">{t('Ochre to teal · lower to higher performance within this selection.')}</small>}
        {route && !month && <Trend result={r} />}
        <p>{t('Line-level history, not station measurements or live conditions.')}</p>
        <More filters={filters} /><HistoryNote result={r} /></>;
    }}</QueryResult>
  </>;
}
export function TransitInsights(props: InsightProps) {
  const { view, route, station, onEmphasis } = props;
  const onDisruptions = useCallback((disrupted: string[]) => onEmphasis({ disrupted }), [onEmphasis]);
  return <section className="atlas-summary transit-insights">
    <span className="atlas-eyebrow">{t(view === 'ridership' ? 'Ridership' : view === 'live' ? 'Live Service' : 'Reliability')}</span>
    {view === 'live' ? <LiveService {...{ route, station, onDisruptions }} /> : props.mode === 'ferry' ?
      <p>{t('No MTA history for this service. Choose another mode.')}</p> : view === 'ridership' ? <Ridership props={props} /> : <Reliability props={props} />}
  </section>;
}
