import { useState } from 'react';
import { type History, type HistoryParams, type HistoryRow, type Metric, monthRange, useHistory } from '../api/transitIntel';
import { useLabels, dateLabel, numberLabel as n, t } from '../i18n';
import { QueryResult } from './QueryResult';
import './transit-intel.css';

export const metrics: Record<Metric, string> = {
  cjtp: 'Customer journey time performance', wait: 'Extra waiting time', travel: 'Extra time on board',
  journey: 'Extra journey time', otp: 'Terminal on-time performance', incidents: 'Delay-causing incidents', major: 'Major incidents',
};
export const isRail = (mode: string) => ['sir', 'lirr', 'mnr'].includes(mode);
export const journeyMetric = (metric: Metric) => ['cjtp', 'wait', 'travel', 'journey'].includes(metric);
export function metricName(metric: Metric, mode: string, translate = t) {
  if (metric === 'wait') return translate(mode === 'bus' ? 'Additional bus stop time' : 'Additional platform time');
  if (metric === 'travel') return translate(mode === 'bus' ? 'Additional travel time' : 'Additional train time');
  return translate(metrics[metric]);
}
export function MetricPicker({ mode, value, change }: { mode: string; value: Metric; change: (value: Metric) => void }) {
  return <label>{t('Performance measure')}<select value={value} onChange={e => change(e.target.value as Metric)}>
    {(Object.keys(metrics) as Metric[]).filter(key => isRail(mode) ? key === 'otp' : mode !== 'bus' || journeyMetric(key))
      .map(key => <option value={key} key={key}>{metricName(key, mode)}</option>)}
  </select></label>;
}
export function PeriodPicker({ peak, value, change }: { peak?: boolean; value: string; change: (value: string) => void }) {
  return <label>{t(peak ? 'Service period' : 'Day type')}<select value={value} onChange={e => change(e.target.value)}>
    {peak ? <><option value="peak">{t('Peak')}</option><option value="offpeak">{t('Off-peak')}</option></> : <>
      <option value="weekday">{t('Weekdays')}</option><option value="weekend">{t('Weekends')}</option></>}
  </select></label>;
}
export function measure(value: number | null | undefined, unit: History['unit']) {
  if (value == null) return '—';
  if (unit === 'percent') return n(value) + '%';
  if (unit === 'minutes') return t('{value} min', { value: n(value) });
  return n(value);
}
export const volume = (mode: string) => t(mode === 'bus' ? 'Estimated boardings' : 'Estimated entries');
export function DemandCoverage({ result, query }: { result: History; query: HistoryParams }) {
  const last = result.last;
  if (!last || !['station', 'bus', 'profile'].includes(result.kind) || !result.rows.length) return null;
  const month = last.slice(0, 7);
  if (monthRange(month).end === last || (query.end && query.end.slice(0, 7) < month)) return null;
  return <p className="research-coverage">{t('Partial month: {month}. Source observations through {date}.', {
    month: dateLabel(month), date: dateLabel(last),
  })}</p>;
}
export function HistoryNote({ result: r }: { result: History }) {
  return <details className="intel-notes"><summary>{t('Source & calculations')} · MTA</summary>
    <p>{r.first} – {r.last} · {t('Source coverage')}</p>
    {r.notes.map((note, i) => <p key={i}>{t(note)}</p>)}
    {r.citation && <p>{/^[a-z0-9]{4}-[a-z0-9]{4}$/.test(r.citation) ?
      <a href={'https://data.ny.gov/d/' + r.citation} target="_blank" rel="noreferrer">{r.citation}</a> : r.citation} · {r.edition}</p>}
  </details>;
}
export function HistoricalDefinition({ metric, mode }: { metric: Metric; mode: string }) {
  const { t } = useLabels();
  const message = {
    cjtp: 'Share of passenger journeys completed within five minutes of schedule. Higher is better.',
    wait: 'Extra waiting compared with the schedule, in minutes per customer. Lower is better.',
    travel: 'Extra time on board compared with the schedule, in minutes per customer. Lower is better.',
    journey: 'Extra waiting plus extra time on board, in minutes per customer. Lower is better.',
    otp: ['mnr', 'lirr'].includes(mode) ? 'Share of trains arriving within 5 min 59 s of schedule at their terminal. Higher is better.' :
      'Share of trains on time at the terminal, not a passenger measure. Higher is better.',
    incidents: 'Incidents causing train delays, by reported cause. Counts alone do not measure reliability.',
    major: 'Incidents delaying 50 or more trains, by reported cause. Not a count of affected passengers.',
  };
  return <small>{t(message[metric])}</small>;
}
export function EmptyHistory() {
  return <p role="status">{t('No observations match. Try a different month, route or station. Missing is not zero.')}</p>;
}

/** Native observations only. The scale starts at zero, includes negative values and leaves gaps for missing hours. */
export function MiniBars({ points, label, unit }: {
  points: { name: string; value: number | null; comparison?: number | null }[];
  label: string; unit: History['unit'];
}) {
  const [focus, set] = useState<number>();
  const values = points.flatMap(p => [p.value ?? 0, p.comparison ?? 0]);
  const high = Math.max(...values, unit === 'percent' ? 100 : 0);
  const low = Math.min(...values, 0);
  const range = high - low || 1;
  const bar = (v: number | null | undefined, second = false) => v != null && <i className={second ? 'alt' : ''}
    style={{ bottom: `${(Math.min(v, 0) - low) / range * 100}%`, height: `${Math.abs(v) / range * 100}%` }} />;
  const describe = (p: typeof points[number]) => p.name + ' · ' + measure(p.value, unit) +
    (p.comparison !== undefined ? ' / ' + measure(p.comparison, unit) : '');
  const chosen = points[focus ?? -1] ?? points.at(-1);
  if (!chosen) return null;
  return <figure className="intel-chart"><figcaption>{label}</figcaption>
    <div className="intel-bars" style={{ gridTemplateColumns: `repeat(${points.length}, minmax(0, 1fr))` }}>
      <span style={{ bottom: `${-low / range * 100}%` }} />
      {points.map((p, i) => <button type="button" key={p.name + i} onClick={() => set(i)} onFocus={() => set(i)} onMouseEnter={() => set(i)}
        aria-pressed={chosen === p} aria-label={describe(p)} title={describe(p)}>{bar(p.value)}{bar(p.comparison, true)}</button>)}
    </div>
    <div className="intel-axis"><span>{points[0].name}</span><span>{points.at(-1)?.name}</span></div>
    <output>{describe(chosen)}</output>
  </figure>;
}
export function HourProfile({ rows }: { rows: HistoryRow[] }) {
  const { t } = useLabels();
  if (!rows.length) return <EmptyHistory />;
  const points = Array.from({ length: 24 }, (_, h) => {
    const average = (day: string) => rows.find(row => row.hour === h && row.day === day)?.average ?? null;
    return { name: `${String(h).padStart(2, '0')}:00`, value: average('weekday'), comparison: average('weekend') };
  });
  const weekdays = rows.filter(r => r.day === 'weekday' && r.average != null);
  const peak = weekdays.length === 24 ? weekdays.sort((a, b) => b.average! - a.average!)[0] : null;
  return <div className="intel-hourly"><MiniBars points={points} unit="rides" label={t('Per observed day · New York time')} />
    <div className="intel-key"><span>{t('Weekdays')}</span><span>{t('Weekends')}</span></div>
    {peak && <p>{t('Busiest weekday hour: {hour} · {rides} per observed day', { hour: `${String(peak.hour).padStart(2, '0')}:00`, rides: n(peak.average!, 0) })}</p>}</div>;
}
export function SelectedProfile({ filters }: { filters: HistoryParams }) {
  const query = useHistory({ ...filters, kind: 'profile', day: 'all', hour: '', offset: 0, limit: 48 });
  return <QueryResult query={query}>{r => <HourProfile rows={r.rows} />}</QueryResult>;
}
export function Trend({ result: r }: { result: Pick<History, 'rows' | 'kind' | 'unit' | 'mode' | 'metric'> }) {
  const { t } = useLabels();
  if (!r.rows.length) return <EmptyHistory />;
  if (r.kind === 'profile') return <HourProfile rows={r.rows} />;
  if (r.unit === 'incidents') {
    // A page may contain only part of a month. Do not calculate shares from incomplete pages.
    const latest = r.rows[0].date;
    const observations = r.rows.filter(row => row.date === latest && row.value != null);
    const max = Math.max(1, ...observations.map(row => row.value!));
    return observations.length ? <figure className="intel-chart intel-incidents">
      <figcaption>{metricName(r.metric as Metric, r.mode, t)} · {dateLabel(latest?.slice(0, 7) ?? '')} · {t('Rows on this page')}</figcaption>
      {observations.map((row, i) => <div key={i}><span>{row.route} · {t(row.category || 'Not reported')}</span>
        <span><i style={{ width: `${100 * row.value! / max}%` }} /></span><b>{n(row.value!)}</b></div>)}
    </figure> : null;
  }
  if (r.kind === 'bus' || r.kind === 'station') return null;
  const lines = [...new Set(r.rows.map(row => row.route))];
  return <>{lines.slice(0, 4).map(line => {
    const rows = r.rows.filter(row => row.route === line).slice().reverse();
    if (rows.length < 2 || new Set(rows.map(row => row.date)).size !== rows.length) return null;
    return <MiniBars key={line || 'system'} points={rows.map(row => ({ name: dateLabel(row.date?.slice(0, r.kind === 'daily' ? 10 : 7) ?? ''),
      value: row.value, comparison: row.prior }))} unit={r.unit}
      label={[line, r.kind === 'yoy' ? t('Matched months · selected / prior year') : r.kind === 'reliability' ?
        metricName(r.metric as Metric, r.mode, t) : t('System ridership')].filter(Boolean).join(' · ')} />;
  })}</>;
}
