import { useState } from 'react';
import { matchedRows, metrics, monthly, nameOf, periodText, type Metric } from '../analysis/research';
import { numberLabel, t } from '../i18n';
import { seriesColors, toneFor } from '../analysis/palettes';
import { format } from '../api/atlas';
import type { MetricRow, Projection } from '../api/research';
import { Table } from '../components/Report';
import { SelectField } from '../components/Filters';

const shown = (v?: number | null) => v == null ? '—' : format(v);
export const signed = (v: number | null) => v == null ? '—' : `${v > 0 ? '+' : ''}${format(v)}`;
const seriesName = (s: string) => Object.hasOwn(metrics, s) ? t(metrics[s as Metric][1]) : t('Class {code}', { code: s });
const unit = (p: Projection, series: string) => t(p.metric !== 'association' ? p.unit : series === 'temperature' ? '°C' : 'requests');
const dateOrder = (a: MetricRow, b: MetricRow) => b.period.localeCompare(a.period) || a.area.localeCompare(b.area) || a.series.localeCompare(b.series);

export function ValueTable({ data, metric }: { data: Projection; metric: Metric }) {
  const [page, setPage] = useState(0);
  const [series, setSeries] = useState('');
  const [order, setOrder] = useState('latest');
  const select = [...new Set(data.rows.map((r) => r.series))];
  // Sort the whole bounded projection, not one page. Do not rank °C against counts.
  const canRank = metric !== 'association' || !!series;
  const rows = data.rows.filter((r) => !series || series === r.series).sort((a, b) => {
    if (order === 'area') return a.area.localeCompare(b.area) || dateOrder(a, b);
    if (order === 'earliest') return a.period.localeCompare(b.period) || dateOrder(a, b);
    if (canRank && (order === 'high' || order === 'low')) {
      if (a.value == null || b.value == null) return a.value === b.value ? dateOrder(a, b) : a.value == null ? 1 : -1;
      return (order === 'high' ? b.value - a.value : a.value - b.value) || dateOrder(a, b);
    }
    return dateOrder(a, b);
  });
  const pageSize = 15, offset = page * pageSize;
  const normalized = metric === 'per_person' || metric === 'per_home';
  const severity = metric === 'severity';
  const climate = metrics[metric][0] === 'Weather';
  const moe = rows.some((r) => r.moe != null);
  const columns = ['Period', 'Borough', ...(select.length > 1 ? [severity ? 'Class' : 'Series'] : []),
    metric === 'association' ? 'Value' : data.unit,
    ...(normalized ? ['Requests', metric === 'per_person' ? 'Residents' : 'Housing units'] : []),
    ...(severity ? ['All classes', 'Share'] : []), ...(moe ? ['90% MOE'] : []),
    ...(monthly(metric) ? ['Months'] : []), ...(climate ? ['Observed days'] : []), 'Coverage'];
  const multiplePeriods = new Set(rows.map(r => r.period)).size > 1;
  return <div className="research-values">
    <div className="report-actions">
      <strong>{t('{count} aggregate rows', { count: format(rows.length) })}</strong>
      {select.length > 1 && <SelectField name={t(severity ? 'Violation class' : 'Series')} value={series}
        onChange={(s) => { setSeries(s); setPage(0); if (!s && metric === 'association') setOrder('latest'); }}>
        <option value="">{t('All')}</option>
        {select.map((s) => <option value={s} key={s}>{seriesName(s)}</option>)}
      </SelectField>}
      {rows.length > 1 && <SelectField name={t('Sort by')} value={order} onChange={(key) => { setPage(0); setOrder(key); }}>
        <option value="latest">{t(multiplePeriods ? 'Newest first' : 'Borough A–Z')}</option>
        {multiplePeriods && <><option value="earliest">{t('Oldest first')}</option><option value="area">{t('Borough A–Z')}</option></>}
        {canRank && <><option value="high">{t('Highest value')}</option><option value="low">{t('Lowest value')}</option></>}
      </SelectField>}
    </div>
    <Table key={`${series}:${order}:${page}`} caption={t('{metric} · source values', { metric: t(metrics[metric][1]) })}
      columns={columns.map((title, i) => ({ title: t(title), num: i >= (select.length > 1 ? 3 : 2) && i < columns.length - 1 }))}
      rows={rows.slice(offset, offset + pageSize).map((r) => [
        periodText(r.period), t(nameOf(r.area)), ...(select.length > 1 ? [seriesName(r.series)] : []),
        r.value == null ? t('Unavailable') : <strong title={String(r.value)}>{numberLabel(r.value, 6)}
          {metric === 'association' ? ` ${unit(data, r.series)}` : ''}</strong>,
        ...(normalized ? [shown(r.n), shown(r.base)] : []),
        ...(severity ? [shown(r.base), r.base && r.value != null ? `${format(100 * r.value / r.base)}%` : '—'] : []),
        ...(moe ? [r.moe == null ? '—' : `±${format(r.moe)}`] : []), ...(monthly(metric) ? [shown(r.n)] : []),
        ...(climate ? [r.series === 'requests' ? '—' : shown(r.n)] : []),
        t(r.value == null ? 'Missing' : r.partial ? 'Partial' : 'Available'),
      ])} />
    {rows.length > pageSize && <div className="pager">
      <button disabled={!page} onClick={() => setPage(page - 1)}>{t('Previous')}</button>
      <span role="status">{t('{start}–{end} of {total}', { start: offset + 1, end: Math.min(offset + pageSize, rows.length), total: rows.length })}</span>
      <button disabled={offset + pageSize >= rows.length} onClick={() => setPage(page + 1)}>{t('Next')}</button>
    </div>}
  </div>;
}

function scale(values: number[]) {
  const min = Math.min(0, ...values), max = Math.max(0, ...values);
  const pct = (v: number) => `${100 * v / (max - min || 1)}%`;
  return (v: number) => ({ width: pct(Math.abs(v)), marginLeft: pct(Math.min(v, 0) - min) });
}

type Magnitude = { label: string; value: number | null; partial?: boolean; moe?: number | null };
export function Magnitudes({ rows, title, change = false }: { rows: Magnitude[]; title: string; change?: boolean }) {
  const position = scale(rows.flatMap(r => r.value == null ? [] : [r.value]));
  return <figure className="research-rank">
    <figcaption>{title}{rows.some(r => r.moe != null) && ` · ± ${t('90% margin of error')}`}</figcaption>
    {rows.map((r, i) => <div className="research-bar" key={i}>
      <span>{r.label}</span>
      <div className="track">{r.value != null && <i style={position(r.value)} />}</div>
      <strong>{r.value == null ? t('Unavailable') : change ? signed(r.value) : shown(r.value)}{r.partial && r.value != null && '*'}
        {r.moe != null && <span> ±{shown(r.moe)}</span>}</strong>
    </div>)}
    {rows.some(r => r.partial) && <small>{t('* Partial observation.')}</small>}
  </figure>;
}

export function Regions({ data }: { data: Projection }) {
  const rows = data.rows.map(r => ({ ...r, label: t(nameOf(r.area)) + (data.metric === 'severity' ? ` · ${seriesName(r.series)}` : '') }));
  return <>
    <Magnitudes title={t(data.unit)} rows={rows} />
    <details className="research-detail"><summary>{t('Inspect source values and coverage')}</summary>
      <ValueTable metric={data.metric as Metric} data={data} />
    </details>
  </>;
}

export function Comparison({ before, after }: { before: Projection; after: Projection }) {
  const rows = matchedRows(before.rows, after.rows);
  const multiple = new Set(rows.map((r) => r.series)).size > 1;
  const position = scale(rows.flatMap((r) => [r.before, r.after].filter((v): v is number => v != null)));
  const ranked = rows.filter((r) => r.delta !== null).sort((a, b) => Math.abs(b.delta!) - Math.abs(a.delta!));
  const top = ranked[0];
  const tied = ranked.length > 1 && Math.abs(top.delta!) === Math.abs(ranked[1].delta!);
  const normalized = ['per_person', 'per_home'].includes(after.metric);
  return <>
    {top && !multiple && !tied && <p className="research-highlight">
      {t(ranked.length === 1 ? '{area} changed by' : '{area} had the largest absolute change among comparable boroughs:', { area: t(nameOf(top.area)) })}{' '}
      <strong>{signed(top.delta)} {t(after.unit)}</strong>{top.percent != null && ` (${signed(top.percent)}%)`}.
    </p>}
    <div className="legend"><span><i className="prior-period" />{t('Baseline period')}</span>
      <span><i className="selected-period" />{t('Selected period')}</span><span>{t(after.unit)} · {t('same scale')}</span></div>
    <div className="research-comparison">{rows.map((r) =>
      <div key={`${r.area}:${r.series}`}>
        <div>{t(nameOf(r.area))}{multiple && ` · ${seriesName(r.series)}`}</div>
        <div className="research-pair">{[r.before, r.after].map((v, i) => <div key={i}>
          <div className="track">{v != null && <i style={position(v)} />}</div>
          <span>{shown(v)}</span>
        </div>)}</div>
        <strong>{signed(r.delta)}{r.percent != null && ` (${signed(r.percent)}%)`}</strong>
      </div>)}</div>
    {rows.some((r) => r.delta == null) && <small>{t('No change calculated for missing or partial data, or a different denominator.')}</small>}
    {normalized && <small>{t('The same ACS estimate is used for each borough in both periods.')}</small>}
    <details className="research-detail"><summary>{t('Inspect both periods')}</summary>
      <ValueTable metric={before.metric as Metric} data={before} />
      <ValueTable metric={after.metric as Metric} data={after} />
    </details>
  </>;
}

const dashes = ['', '8 3', '2 2', '8 2 2 2', '12 4'];
function LinePanel({ rows, title, scale, periods, period, choose, colors }: {
  rows: MetricRow[]; title: string; scale: MetricRow[]; periods: string[]; period: string;
  choose: (s: string) => void; colors: string[];
}) {
  const values = scale.flatMap((r) => r.value == null ? [] : [r.value]);
  if (!rows.some((r) => r.value != null)) return <p>{title} · {t('No observations for this period.')}</p>;
  const areas = [...new Set(rows.map((r) => r.area))];
  const lo = Math.min(0, ...values), hi = Math.max(0, ...values);
  const y = (v: number) => 156 - 146 * (v - lo) / (hi - lo || 1);
  const x = (i: number) => `${periods.length < 2 ? 50 : 2 + 96 * i / (periods.length - 1)}%`;
  const inspect = (e: React.PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const fraction = ((e.clientX - box.left) / box.width - .02) / .96;
    choose(periods[Math.round(Math.min(1, Math.max(0, fraction)) * (periods.length - 1))]);
  };
  return <figure className="research-line">
    <figcaption>{title}</figcaption>
    <div className="research-markers">{areas.map((area, i) => {
      const r = rows.find(r => r.area === area && r.period === period);
      return <span key={area}><svg width="23" height="10" aria-hidden="true"><line x1="0" x2="23" y1="5" y2="5"
        stroke={colors[i]} strokeWidth={3} strokeDasharray={dashes[i]} /></svg>
        {t(nameOf(area))} <strong>{shown(r?.value)}{r?.partial ? '*' : ''}</strong></span>;
    })}</div>
    <div className="research-plot">
      <div><span>{shown(hi)}</span><span>{shown(lo)}</span></div>
      <svg height="166" role="img" aria-label={title} onPointerMove={inspect} onPointerDown={inspect}>
        {[hi, (hi + lo) / 2, lo].map((v, i) => <line key={i} x1="0" y1={y(v)} x2="100%" y2={y(v)} stroke="var(--rule)" />)}
        <line x1={x(periods.indexOf(period))} y1={7} x2={x(periods.indexOf(period))} y2={159} stroke="var(--control-rule)" />
        {areas.map((area, idx) => {
          const index = new Map(rows.filter((r) => r.area === area).map((r) => [r.period, r]));
          const points = periods.map((t) => index.get(t));
          const color = colors[idx];
          return <g key={area} stroke={color} fill={color}>{points.map((r, i) => {
            if (r?.value == null) return null;
            const prev = points[i - 1];
            return <g key={r.period}>
              {prev?.value != null && <line x1={x(i - 1)} x2={x(i)} y1={y(prev.value)} y2={y(r.value)} strokeWidth={2} strokeDasharray={dashes[idx]} />}
              <circle cx={x(i)} cy={y(r.value)} r={period === r.period ? 3.7 : 2} fill={r.partial ? 'white' : color} strokeWidth={1.6}>
                <title>{`${t(nameOf(area))} · ${periodText(r.period)}: ${shown(r.value)}${r.partial ? ` ${t('(partial)')}` : ''}`}</title>
              </circle>
            </g>;
          })}</g>;
        })}
      </svg>
    </div>
    <div className="research-ticks">{periods.filter((_, i) => i === 0 || i === periods.length - 1 ||
      (periods.length > 4 && i === Math.floor(periods.length / 2))).map((date) => <span key={date}>{periodText(date)}</span>)}</div>
  </figure>;
}

export function Trends({ data }: { data: Projection }) {
  const periods = [...new Set(data.rows.map(r => r.period))].sort();
  const [period, choose] = useState(periods.at(-1)!);
  return <>
    <div className="research-inspect">
      <SelectField name={t('Inspect period')} value={period} onChange={choose}>
        {periods.map(date => <option key={date} value={date}>{periodText(date)}</option>)}
      </SelectField>
      {data.rows.some((r) => r.partial) && <span>{t('○ or * Partial period')}</span>}
    </div>
    {[...new Set(data.rows.map((r) => r.series))].map((series) => {
      const rows = data.rows.filter((r) => r.series === series);
      const metric = data.metric === 'association' ? series : data.metric;
      const colors = new Set(rows.map(r => r.area)).size === 1 ? [toneFor(metric)] : seriesColors(data.metric);
      const label = seriesName(series), units = unit(data, series);
      return <LinePanel key={series} title={label.toLowerCase() === units.toLowerCase() ? label : `${label} · ${units}`}
        scale={data.metric === 'severity' ? data.rows : rows} {...{ rows, periods, period, choose, colors }} />;
    })}
    {data.correlations?.length ? <><p className="footnote">{t('Paired daily observations · Pearson correlation is not causal. Seasonality can affect both series.')}</p>
      <Table caption={t('Paired daily observations')}
        columns={[{ title: t('Borough') }, { title: t('Paired days'), num: true }, { title: t('Daily Pearson r'), num: true }]}
        rows={data.correlations.map((c) => [t(nameOf(c.area)), format(c.n), c.r === null ? t('Unavailable') : c.r.toFixed(3)])} /></> : null}
    <details className="research-detail"><summary>{t('Inspect source values and coverage')}</summary>
      <ValueTable metric={data.metric as Metric} data={data} />
    </details>
  </>;
}
