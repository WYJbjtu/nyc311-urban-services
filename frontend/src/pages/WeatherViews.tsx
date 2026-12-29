import { forChinese, t, useLabels } from '../i18n';
import { useState } from 'react';
import type { Reply } from '../api/assistant';
import { scaleFor, seriesColors } from '../analysis/palettes';
import { calendarDay, dayCount, variables, type Facts, type Series, type Station, type StudyResult } from '../api/weather';
import { boroughName, chartInk, districtName, seriesInk } from './AnalyticalViews';
import { sourceNote } from '../i18n/sources';
import { exact as fmt } from './numbers';
import './weather.css';

type Props = { study: StudyResult; zh: boolean };
const colors = seriesColors('weather');
const unit = (study: StudyResult, translate = t) => study.query.variable.startsWith('T') ? '°C' : translate('mm');
const variableNames = {
  TMAX: 'Daily high', TMIN: 'Daily low', TAVG: 'Mean temperature', PRCP: 'Precipitation', SNOW: 'Snowfall', SNWD: 'Snow depth',
};
const methods = {
  station: 'Station series', proxy: 'Station proxy', mean: 'Station mean estimate',
  idw: 'Distance-weighted estimate', grid: 'Gridded county estimate',
};
const origins = {
  landmark: 'public landmark', district_centroid: 'district centroid',
  borough_centroid: 'borough centroid', city_reference: 'mean of borough centroids',
};
const place = (s: Station, zh: boolean) => s.borough ? boroughName(s.borough, zh) : t('Outside NYC');
const source = (s: Station) => s.network ?? 'NOAA GHCN-Daily';
function display(label: string, zh: boolean) {
  const { t } = forChinese(zh);
  const [area, ...series] = label.split(' · ');
  const name = t(boroughName(districtName(area, zh), zh));
  return [name, ...series.map(part => part.replace(/^(mean|idw|grid|station|proxy|simultaneous range)\b/, key => t(key)))].join(' · ');
}
const available = (s: Series) => s.points.filter(p => p.value !== null).length;

function StationTable({ study, zh }: Props) {
  const { t } = useLabels();
  const title = t('Station coverage · usable days by variable');
  return <details><summary>{title} / {dayCount(study.query)}</summary>
    <div className="ai-scroll" tabIndex={0}><table aria-label={title}><thead><tr>
      <th>{t('Weather station')}</th><th>{t('Area')}</th>
      {variables.map(v => <th className="num" key={v}>{v}</th>)}
      <th className="num">{t('Of TAVG, derived')}</th><th>ID</th>
      <th>{t('Station network')}</th><th>{t('Latitude')}</th><th>{t('Longitude')}</th>
    </tr></thead><tbody>{study.stations.map(s => <tr key={s.id}>
      <td>{s.name}</td><td>{place(s, zh)}{!s.borough && ` · ${fmt(s.distance_km)} ${t('km')} ${t('to NYC boundary')}`}</td>
      {variables.map(k => <td className="num" key={k}>{s.days[k]}</td>)}
      <td className="num">{s.derived}</td><td>{s.id}</td><td>{source(s)}</td><td>{s.lat}</td><td>{s.lon}</td>
    </tr>)}</tbody></table></div>
    <p>{t('Zero days means no usable data, not a reading of zero.')}</p>
  </details>;
}

function Coverage({ study, zh, fixed }: Props & { fixed?: boolean }) {
  const { t } = useLabels();
  const [variable, choose] = useState(study.query.variable);
  const title = t('Station availability by area');
  return <>
    {!fixed && <label>{t('Coverage variable')}
      <select value={variable} onChange={e => choose(variables.find(v => v === e.target.value)!)}>
        {variables.map(v => <option key={v} value={v}>{t(variableNames[v])} · {v}</option>)}
      </select>
    </label>}
    <div className="ai-scroll" tabIndex={0}><table aria-label={title}>
      <thead><tr><th>{t('Area')}</th><th className="num">{t('All stations')}</th>
        <th className="num">{t('Any data')}</th><th className="num">{t('Complete')}</th>
        <th className="num">{t('Station-days')}</th></tr></thead>
      <tbody>{study.rows.map((r, i) => <tr key={i}><td>{display(r.label, zh)}</td>
        {['stations', variable + '_stations', variable + '_complete', variable + '_days'].map(k =>
          <td key={k} className="num">{fmt(r.metrics[k])}</td>)}
      </tr>)}</tbody>
    </table></div>
    <p>{t('Complete = all {days} days. Station-days sum usable days across stations. TAVG includes derived values.', { days: dayCount(study.query) })}</p>
  </>;
}

const metrics: Record<string, string> = {
  mean: 'Mean', min: 'Minimum', max: 'Maximum', n: 'Sample size', days: 'Days', stations: 'Station count', pearson: 'Pearson', spearman: 'Spearman',
  slope: 'Slope', intercept: 'Intercept', median: 'Median', derived: 'Derived', missing: 'Missing', available: 'Usable periods', gaps: 'Omitted periods',
  derived_periods: 'Periods with estimates', common_n: 'Common periods', mean_range: 'Mean range', max_range: 'Largest range',
  within_n: 'Within-group sample', within_month_weekday_r: 'Within month and weekday r', change_n: 'Differenced sample', change_r: 'Differenced r',
  mean_requests: 'Mean requests', sum_mm: 'Paired total (mm)',
  calendar_days: 'Calendar days', daily_n: 'Usable days', missing_days: 'Missing days', daily_mean: 'Daily mean',
  daily_sum_mm: 'Usable days total (mm)', partial_weeks: 'Partial weeks', edge_days: 'Days in partial weeks', km: 'Distance (km)',
};
function Results({ rows, zh, title }: { rows: Facts[]; zh: boolean; title: string }) {
  const { t } = useLabels();
  if (!rows.length) return null;
  const lag = rows.some(r => r.lag !== null);
  const columns = [...new Set(rows.flatMap(r => Object.keys(r.metrics)))];
  return <div className="ai-scroll" tabIndex={0}>
    <table aria-label={title}><thead><tr><th>{title}</th>{lag && <th className="num">{t('Lag')}</th>}
      {columns.map(k => <th key={k} className="num" title={k}>{Object.hasOwn(metrics, k) ? t(metrics[k]) : k}</th>)}
    </tr></thead><tbody>{rows.map((r, i) => <tr key={i}>
      <td>{display(r.label, zh)}</td>{lag && <td className="num">{fmt(r.lag)}</td>}
      {columns.map(k => <td className="num" key={k}>{fmt(r.metrics[k])}</td>)}
    </tr>)}</tbody></table>
  </div>;
}

type Dot = { x: number; y: number | null; tip: string; derived?: boolean };
type Layer = { color: string; dots: Dot[] };
function Chart({ title, layers, kind, step = 1 }: {
  title: string; layers: Layer[]; kind: 'timeline' | 'scatter' | 'lag' | 'bar'; step?: number;
}) {
  const xs = layers.flatMap(l => l.dots.map(p => p.x));
  const ys = layers.flatMap(l => l.dots.flatMap(p => p.y === null ? [] : [p.y]));
  if (!ys.length) return null;
  const timeline = kind === 'timeline', lag = kind === 'lag', bars = kind === 'bar';
  if (bars) ys.push(0);
  const xMin = xs.reduce((a, b) => Math.min(a, b)), xMax = xs.reduce((a, b) => Math.max(a, b));
  const low = lag ? -1 : ys.reduce((a, b) => Math.min(a, b));
  const high = lag ? 1 : ys.reduce((a, b) => Math.max(a, b));
  const x = (v: number) => xMin === xMax ? 257 : 61 + 392 * (v - xMin) / (xMax - xMin);
  const y = (v: number) => low === high ? 93 : 166 - 146 * (v - low) / (high - low);
  const ticks = low === high ? [low] : [low, low < 0 && high > 0 ? 0 : (high + low) / 2, high];
  const ends = xMin === xMax ? [xMin] : [xMin, xMax];
  const xTicks = lag && xs.includes(0) && xMin < 0 && xMax > 0 ? [xMin, 0, xMax] : ends;
  return <figure className="wx-chart">
    <figcaption>{title}</figcaption>
    <svg viewBox="0 0 510 207" role="img" aria-label={title}>
      {ticks.map(t => <g key={t}>
        <text x="52" y={y(t) + 5} textAnchor="end">{+t.toFixed(2)}</text>
        <line x1="61" x2="453" y1={y(t)} y2={y(t)} stroke={t === 0 ? 'var(--control-rule)' : 'var(--rule)'} />
      </g>)}
      {xTicks.map(t => <text key={t} x={x(t)} y="194" textAnchor="middle">
        {timeline || bars ? new Date(t * 86_400_000).toISOString().slice(0, 10) : +t.toFixed(2)}
      </text>)}
      {layers.map(({ dots, color }, i) => <g key={i} fill={color}>
        {timeline && <path fill="none" stroke={color} strokeWidth="1.8" d={dots.map((p, j) => {
          if (p.y === null) return '';
          const prev = dots[j - 1];
          const op = prev && prev.y !== null && p.x - prev.x === step ? 'L' : 'M';
          return `${op}${x(p.x)},${y(p.y)}`;
        }).join('')} />}
        {bars ? dots.map((p, j) => {
          if (p.y == null) return null;
          const bin = 300 / Math.max(1, (xMax - xMin) / step + 1);
          const width = Math.min(bin, 46) / layers.length;
          return <rect key={j} x={x(p.x) + width * (i - layers.length / 2)} width={width}
            y={Math.min(y(0), y(p.y))} height={Math.abs(y(0) - y(p.y))}><title>{p.tip}</title></rect>;
        }) : dots.map((p, j) => p.y !== null && <circle key={j} cx={x(p.x)} cy={y(p.y)} r={timeline ? 1.75 : 4}
          stroke={color} strokeWidth="1" fill={p.derived ? 'white' : color} opacity={kind === 'scatter' ? .66 : 1}>
          <title>{p.tip}</title></circle>)}
      </g>)}
    </svg>
  </figure>;
}

function Charts({ study, zh }: Props) {
  const { t } = useLabels();
  const { query, series, rows } = study;
  const color = seriesInk(query.variable);
  const [shown, setShown] = useState(() => series.flatMap((s, i) => available(s) ? [i] : []).slice(0, 3));
  const [focus, setFocus] = useState(shown[0] ?? 0);
  const selected = series[focus];
  const fx = `${query.variable} (${unit(study, t)})`;
  const lags = rows.filter(r => r.series === focus && r.lag !== null && ('pearson' in r.metrics || 'spearman' in r.metrics));
  const [chosenLag, chooseLag] = useState(0);
  const lag = lags.some(r => r.lag === chosenLag) ? chosenLag : lags[0]?.lag ?? 0;
  const excluded = new Set(selected.fit_excluded_dates);
  // Decoding guarantees a dense calendar (including explicit nulls), not a dense observation list.
  const scatter = selected.points.flatMap((p, i) => {
    const other = selected.points[i + lag];
    if (p.value === null || excluded.has(p.date) || other?.count == null) return [];
    return [{ x: p.value, y: other.count, derived: p.derived > 0,
      tip: `${p.date} · ${fmt(p.value)} ${unit(study, t)} → ${other.date} · ${other.count}` }];
  });
  const grain = t(query.grain);
  const pairing = lag === 0 ? t('Same-period pairs') : `${t('Lag')} ${lag} (${grain})`;
  return <>
    <fieldset className="wx-lines"><legend>{t('Compare series')}</legend>
      {series.map((s, i) => <label key={i}>
        <input type="checkbox" checked={shown.includes(i)} style={{ accentColor: color(i) }} onChange={() => {
          setShown(shown.includes(i) ? shown.filter(k => k !== i) : [...shown, i]);
        }} />
        <span><b style={{ color: color(i) }}>{display(s.label, zh)}</b> · {t(methods[s.method])} · {available(s)}/{s.points.length}</span>
      </label>)}
    </fieldset>
    <Chart kind="timeline" title={`${fx} · ${t('by {grain}', { grain })}`} step={query.grain === 'week' ? 7 : 1}
      layers={shown.map(i => ({ color: color(i), dots: series[i].points.map(p => ({
        x: calendarDay(p.date), y: p.value, derived: p.derived > 0, tip: `${display(series[i].label, zh)} · ${p.date} · ${fmt(p.value)} ${unit(study, t)}`,
      })) }))} />
    <p>{t(query.grain === 'week' ? 'Weekly plots and pairs use full weeks. Partial edge weeks do not imply missing observations.' :
      'Usable / total periods. Gaps are missing values.')}
      {query.variable === 'TAVG' && study.stations.some(s => s.derived) && ` ${t('Open markers include derived TAVG.')}`}</p>
    <label>{t('Inspect one series')}
      <select value={focus} onChange={e => setFocus(Number(e.target.value))}>
        {series.map((s, i) => <option key={i} value={i}>{display(s.label, zh)} · {t(methods[s.method])}</option>)}
      </select>
    </label>
    {lags.length > 1 && <label>{t('Scatter lag')} ({grain})
      <select value={lag} onChange={e => chooseLag(Number(e.target.value))}>
        {lags.map(r => <option key={r.lag} value={r.lag!}>{r.lag} · n = {fmt(r.metrics.n)}</option>)}
      </select>
    </label>}
    {scatter.length > 0 && <Chart kind="scatter" layers={[{ color: color(focus), dots: scatter }]}
      title={`${t(methods[selected.method])} · ${pairing} · x: ${fx} · y: ${t('311 requests')} · n = ${scatter.length}`} />}
    {lags.length > 0 && !scatter.length && <p>{t('No matching observations for this lag.')}</p>}
    {lags.length > 1 && <>
      <p><b style={{ color: colors[0] }}>● Pearson</b> · <b style={{ color: colors[1] }}>● Spearman</b></p>
      <Chart kind="lag" title={`${t(methods[selected.method])} · ${t('Correlation by lag')} (${grain})`}
        layers={['pearson', 'spearman'].map((metric, i) => ({ color: colors[i], dots: lags.map(r => ({
          x: r.lag!, y: r.metrics[metric] ?? null, tip: `${metric} · k = ${r.lag} · ${fmt(r.metrics[metric])} · n = ${fmt(r.metrics.n)}`,
        })) }))} />
    </>}
    <SeriesDetail series={selected} study={study} zh={zh} />
  </>;
}

function SeriesDetail({ series, study, zh, requested = false }: Props & { series: Series; requested?: boolean }) {
  const [page, choose] = useState(0);
  const size = 24, pages = Math.ceil(series.points.length / size);
  const { t } = useLabels();
  const stations = new Map(study.stations.map(s => [s.id, s]));
  const grid = series.method === 'grid';
  return <details open={requested}><summary>{t('Contributors & aligned values')} · {display(series.label, zh)}</summary>
    <p>{t(methods[series.method])} · {grid ? 'NOAA nClimGrid-Daily' : series.members.map(m => {
      const s = stations.get(m.id)!;
      return `${s.name} (${source(s)}, ${s.id}, ${place(s, zh)}${m.distance_km === null ? '' : `, ${m.distance_km} ${t('km')}`})`;
    }).join(' · ')}</p>
    <div className="ai-scroll" tabIndex={0}><table aria-label={display(series.label, zh)}><thead><tr>
      <th>{t('Date')}</th><th>{study.query.variable} ({unit(study, t)})</th>
      {!grid && <><th>{t('Contributors')}</th><th>{t('Derived station-days')}</th></>}
      <th>{t('Same-period requests')}</th>{!grid && <th>{t('Reporting station IDs')}</th>}
    </tr></thead><tbody>{series.points.slice(page * size, (page + 1) * size).map(p => <tr key={p.date}><td>{p.date}</td>
      {(grid ? [p.value, p.count] : [p.value, p.contributors, p.derived, p.count]).map((v, i) => <td key={i} className="num">{fmt(v)}</td>)}
      {!grid && <td>{p.ids?.join(', ') || '—'}</td>}
    </tr>)}</tbody></table></div>
    {pages > 1 && <div className="ai-next">
      <button type="button" disabled={!page} onClick={() => choose(page - 1)}>{t('Previous page')}</button>
      <span aria-live="polite">{page + 1} / {pages}</span>
      <button type="button" disabled={page + 1 >= pages} onClick={() => choose(page + 1)}>{t('Next page')}</button>
    </div>}
  </details>;
}

// Group verified daily points only, never report a partial precipitation sum as a monthly total.
export function monthly(s: Series, additive: boolean) {
  const months = new Map<string, number[]>();
  for (const p of s.points) {
    const key = p.date.slice(0, 7);
    if (!months.has(key)) months.set(key, []);
    if (p.value != null) months.get(key)!.push(p.value);
  }
  return Array.from(months, ([month, values]) => {
    const [y, m] = month.split('-').map(Number);
    const days = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const sum = values.reduce((a, b) => a + b, 0);
    return { month, value: values.length !== days ? null : additive ? sum : sum / days };
  });
}

export function WeatherOverview({ studies, zh, single }: { studies: StudyResult[]; zh: boolean; single?: boolean }) {
  const { t } = useLabels();
  const summaries = studies.filter(s => s.query.operation === 'summary' && ['TAVG', 'PRCP'].includes(s.query.variable));
  const first = summaries[0];
  if (!first) return null;
  const range = `${first.query.start} – ${first.query.end_inclusive}`;
  const basis = (study: StudyResult) => JSON.stringify([study.query.start, study.query.end_inclusive,
    study.distance_origin, study.series.map(s => s.label.split(' · ')[0])]);
  const paired = summaries.length === 2 && first.query.variable !== summaries[1].query.variable && basis(first) === basis(summaries[1]);
  if (!paired && summaries.length > 1) return summaries.map(s => <WeatherOverview key={s.id} studies={[s]} zh={zh} single={single} />);
  const monthlyView = summaries.every(s => s.series.length === 1 && s.query.grain === 'day' && dayCount(s.query) >= 56);
  const columns = summaries.map(study => {
    const rain = study.query.variable === 'PRCP';
    const title = t(rain ? 'Precipitation' : 'Mean temperature');
    const values = monthlyView ? monthly(study.series[0], rain).map(r => ({ area: r.month, value: r.value })) :
      study.series.map((s, i) => {
        const m = study.rows.find(r => r.series === i && 'daily_n' in r.metrics)?.metrics;
        const area = display(s.label.split(' · ')[0], zh);
        const value = m?.daily_n === dayCount(study.query) ? m[rain ? 'daily_sum_mm' : 'daily_mean'] : null;
        return { area, value };
      });
    const origin = study.series.map(s => {
      const station = s.members.length === 1 && study.stations.find(t => t.id === s.members[0].id);
      return [monthlyView && display(s.label.split(' · ')[0], zh), t(methods[s.method]), station && station.name].filter(Boolean).join(' · ');
    });
    const scale = scaleFor(rain ? 'rain' : 'temperature', values.map(r => r.value));
    return { title: `${title} (${unit(study, t)})`, values, origin: [...new Set(origin)].join(' / '), scale };
  });
  const rows = columns[0].values;
  if (rows.length < (single ? 1 : 2) || new Set(rows.map(r => r.area)).size !== rows.length || !columns.some(c => c.values.some(v => v.value != null))) return null;
  const label = t(monthlyView ? 'Monthly weather' : 'Weather by area');
  const origins = [...new Set(columns.map(c => c.origin))];
  return <figure className="ai-figure wx-overview" style={chartInk(paired ? 'weather' : first.query.variable)}><figcaption><b>{label} · {range}</b>
    <span>{origins.length === 1 ? origins[0] : columns.map(c => `${c.title}: ${c.origin}`).join(' / ')}</span></figcaption>
    <div className="ai-scroll" tabIndex={0}><table aria-label={label}>
      <thead><tr><th>{t(monthlyView ? 'Month' : 'Area')}</th>
        {columns.map(c => <th key={c.title} className="num">{c.title}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={r.area}><td>{r.area}</td>
        {columns.map(c => <td key={c.title} className="num" title={fmt(c.values[i].value)}>
          <i aria-hidden="true" style={{ background: c.scale.color(c.values[i].value) }} />
          {c.values[i].value == null ? '—' : String(+c.values[i].value.toFixed(2))}</td>)}</tr>)}</tbody>
    </table></div>
    <small>{summaries.map(s => t(s.query.variable === 'PRCP'
      ? 'Darker blue = more precipitation.' : 'Blue to orange = cold to warm.')).join(' ')}</small>
    {columns.some(c => c.values.some(v => v.value == null)) && <small>{t('— indicates an incomplete period.')}</small>}
  </figure>;
}

// Share a single station inventory across variables for the same stations and window.
export function WeatherStudies({ studies, zh, hideCharts, primary }: { studies: StudyResult[]; zh: boolean; hideCharts?: boolean; primary?: string[] }) {
  const { t } = useLabels();
  const inventories = new Map<string, string>();
  return studies.map(study => {
    const { query, stations } = study;
    const key = JSON.stringify([query.start, query.end_inclusive, stations.map(s => s.id).sort()]);
    const inventory = inventories.get(key);
    if (!inventory) inventories.set(key, study.id);
    const detail = <WeatherViews key={study.id} study={study} zh={zh} hideCharts={hideCharts} inventory={inventory} />;
    // Standalone station inventories and correlations are investigations in
    // their own right. Keep routine weather summaries behind one disclosure.
    if ((!primary || primary.includes(study.id)) && ((!stations.length && !study.series.length) || (studies.length === 1 && query.operation !== 'summary'))) return detail;
    const name = t(query.operation === 'coverage' ? 'Station coverage' : variableNames[query.variable]);
    return <details key={study.id} className="wx-inspection">
      <summary>{name} · {study.id} · {query.start} – {query.end_inclusive} · {t('Data & methods')}</summary>
      {detail}
    </details>;
  });
}

export default function WeatherViews({ study, zh, hideCharts, inventory }: Props & { hideCharts?: boolean; inventory?: string }) {
  const { t, categoryLabel } = useLabels();
  const { query, series, stations, notes, rows } = study;
  const coverage = query.operation === 'coverage';
  const label = coverage ? t('Station coverage') : `${t(variableNames[query.variable])} · ${query.variable} (${unit(study, t)})`;
  const association = query.operation === 'association' || query.operation === 'sensitivity';
  const networks = new Set<string>(stations.map(source));
  const grid = series.some(s => s.method === 'grid');
  if (grid) networks.add('NOAA nClimGrid-Daily');
  const periodKeys = ['calendar_days', 'daily_n', 'missing_days', 'daily_mean', 'daily_sum_mm', 'partial_weeks', 'edge_days'];
  const periods = rows.filter(r => 'daily_n' in r.metrics).map(r => ({ ...r,
    metrics: Object.fromEntries(periodKeys.filter(k => k in r.metrics).map(k => [k, r.metrics[k]])),
  }));
  const bins = rows.filter(r => r.lag === null).map(r => ({ ...r,
    metrics: Object.fromEntries(Object.entries(r.metrics).filter(([k]) => !periodKeys.includes(k) && !k.startsWith('month_'))),
  }));
  return <section className="wx-study" style={chartInk(coverage ? 'weather' : query.variable)} lang={zh ? 'zh' : 'en'}>
    <h3>{label}</h3>
    <p>{study.id} · {[...networks].join(' / ')} {association && '+ NYC 311'} · {query.start} – {query.end_inclusive}
      {stations.length > 0 && ` · ${t('{count} stations', { count: stations.length })}`}{query.categories.length > 0 && ` · ${query.categories.map(categoryLabel).join(' + ')}`}</p>
    {study.distance_origin && <p>{t('Station distances from')} · {t(origins[study.distance_origin])}</p>}
    {grid && <p>{t('County-area grid estimates are not station or landmark observations.')}</p>}
    {!!query.exclude?.length && <p>{t('Excluding')} · {query.exclude.map(categoryLabel).join(', ')}</p>}
    {!!query.agencies?.length && <p>{t('Agencies')} · {query.agencies.join(', ')}</p>}
    {coverage && rows.length > 0 && <Coverage study={study} zh={zh} />}
    {!coverage && <>
      <Results rows={periods} zh={zh} title={t('Full period · usable days')} />
      <Results rows={rows.filter(r => r.lag !== null && !('mean_requests' in r.metrics))} zh={zh} title={t('Association')} />
      <Results rows={rows.filter(r => 'mean_requests' in r.metrics)} zh={zh} title={t('By interval')} />
      <Results rows={bins} zh={zh} title={t(query.grain === 'week' ? 'Complete weeks' : 'Weather summary')} />
    </>}
    {association && <p>{t('Weather at t vs requests at t+k. Positive lag ({grain}) means weather first. Never sum station samples. Association is not causation.', { grain: t(query.grain === 'day' ? 'days' : 'weeks') })}</p>}
    {series.length > 1 && query.common_dates && <p>{t('Comparisons, fits and scatter plots use common weather dates within each area. Timelines show all available values.')}</p>}
    {!hideCharts && series.length > 0 && <Charts study={study} zh={zh} />}
    {hideCharts && series.map((s, i) => <SeriesDetail key={i} series={s} study={study} zh={zh} />)}
    {stations.length > 0 && (inventory ? <p>{t('Same station coverage as')} {inventory}</p> : <StationTable study={study} zh={zh} />)}
    <details><summary>{t('Methods & limitations')}</summary>
      <p>{t('— means unavailable or inapplicable, not zero. Station means are not area-weighted. A nearby station is a proxy, not a local measurement everywhere.')}</p>
      {association && <p>{t('Observation days may differ from local NYC request dates. Season, weekday and reporting behavior may confound the association.')}</p>}
      {!coverage && query.min_coverage !== undefined && <p>{t('Station eligibility threshold')} · {fmt(query.min_coverage * 100)}%</p>}
      {!coverage && query.variable === 'TAVG' && stations.some(s => s.derived) && <p>{t('Derived TAVG is the midpoint of daily extremes, not an hourly average.')}</p>}
      {query.grain === 'week' && <p>{t('Monday labels. Weekly plots and pairs omit partial edge weeks; those are not missing days. Sum requests, PRCP and SNOW; average other variables.')}</p>}
      {notes.map((text, i) => <p key={i}>{sourceNote(text, zh ? 'zh-CN' : 'en')}</p>)}
    </details>
  </section>;
}

// The conversation gets one selected projection. Station inventories, formulas
// and aligned daily rows stay in the local evidence inspector.
export function WeatherSelection({ studies, zh, kind, detail = false }: {
  studies: StudyResult[]; zh: boolean; kind: Reply['artifact_kind']; detail?: boolean;
}) {
  const { t, categoryLabel } = useLabels();
  const overview = studies.filter(s => (!kind || kind === 'table') && !detail &&
    s.query.operation === 'summary' && ['TAVG', 'PRCP'].includes(s.query.variable) &&
    s.series.length && s.series.every((_, i) => s.rows.some(r => r.series === i && r.metrics.daily_n === dayCount(s.query))) &&
    new Set(s.series.map(series => series.label.split(' · ')[0])).size === s.series.length);
  return <>
    <WeatherOverview studies={overview} zh={zh} single={kind === 'table'} />
    {studies.filter(s => !overview.includes(s)).map(s => {
      const { query: q, rows, series } = s;
      const variable = t(variableNames[q.variable]) + ' (' + unit(s, t) + ')';
      const title = q.operation === 'coverage' ? t('Station coverage') : variable;
      const lagged = rows.filter(r => r.lag != null && ('pearson' in r.metrics || 'spearman' in r.metrics));
      const label = lagged.length ? t('Association') : t('Weather summary');
      const columns = lagged.length ? ['n', 'pearson', 'spearman', 'change_r'] : ['n', 'mean', 'min', 'max', 'daily_sum_mm', 'mean_requests'];
      const facts = (lagged.length ? lagged : rows).map(r => ({ ...r, metrics: Object.fromEntries(
        columns.filter(key => Object.hasOwn(r.metrics, key)).map(key => [key, r.metrics[key] == null ? null : +r.metrics[key].toFixed(3)])) }));
      const layers = series.map((item, i) => ({ color: seriesInk(q.variable)(i), dots: item.points.map(p => ({
        x: calendarDay(p.date), y: p.value, tip: display(item.label, zh) + ' · ' + p.date + ' · ' + fmt(p.value) + ' ' + unit(s, t),
      })) }));
      const first = series[0];
      const lag = lagged.find(r => r.series === 0 && r.lag === 0)?.lag ?? lagged.find(r => r.series === 0)?.lag ?? 0;
      const excluded = new Set(first?.fit_excluded_dates);
      const scatter = first?.points.flatMap((p, i) => {
        const other = first.points[i + lag];
        return p.value == null || excluded.has(p.date) || other?.count == null ? [] :
          [{ x: p.value, y: other.count, tip: p.date + ' · ' + fmt(p.value) + ' → ' + other.date + ' · ' + other.count }];
      });
      const plot = kind === 'scatter' || (kind === 'chart' && lagged.length);
      const chart = kind && kind !== 'table' && layers.length > 0 && series.some(available);
      return <section key={s.id} className="wx-study ai-weather" style={chartInk(q.variable)}>
        <h3>{title} · {q.start} – {q.end_inclusive}</h3>
        <p>{[...new Set(series.map(item => t(methods[item.method])))].join(' / ')}
          {q.categories.length > 0 && ' · 311 · ' + q.categories.map(categoryLabel).join(' + ')}</p>
        {q.operation === 'coverage' ? <Coverage study={s} zh={zh} fixed /> :
          kind === 'table' && detail && first ? series.map((item, i) =>
            <SeriesDetail key={i} series={item} study={s} zh={zh} requested />) :
          plot && scatter?.length ? <Chart kind="scatter" title={[display(first.label, zh), t('Lag') + ' ' + lag + ' (' + t(q.grain) + ')',
            'x = ' + variable, 'y = ' + t('311 requests'), 'n = ' + scatter.length].join(' · ')}
            layers={[{ color: layers[0].color, dots: scatter }]} /> :
          chart && !plot ? <>
            <p>{series.map((item, i) => <span key={i} style={{ color: layers[i].color }}>● {display(item.label, zh)} </span>)}</p>
            <Chart kind={kind === 'bar' ? 'bar' : 'timeline'} title={variable + ' · ' + t('by {grain}', { grain: t(q.grain) })}
              step={q.grain === 'week' ? 7 : 1} layers={layers} />
          </> : <Results rows={facts} title={label} zh={zh} />}
      </section>;
    })}
  </>;
}
