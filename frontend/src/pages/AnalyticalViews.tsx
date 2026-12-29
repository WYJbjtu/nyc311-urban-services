import { forChinese, t, useLabels } from '../i18n';
import type { CSSProperties } from 'react';
import { seriesColors, toneFor } from '../analysis/palettes';
import { rowGroups, type Evidence, type Row, type View } from '../api/assistant';
import { boroughs, districtCodes } from '../analysis/scope';
import { compact, exact } from './numbers';

const labels = {
  daily_delta: 'Change / day', closed_percent_delta: 'Change (pp)', hours_delta: 'Change (hours)',
  before: 'Baseline', after: 'Compared', count: 'Requests', delta: 'Difference', change: 'Change',
  contribution: 'Of net change', before_rank: 'Prior rank', rank: 'Rank', rank_delta: 'Ranks gained',
  before_share: 'Prior share', share: 'Share', share_delta: 'Shift (pp)', before_base: 'Prior base',
  base: 'Share base', net: 'Net change', days: 'Days', daily: 'Requests / day', ratio: 'Multiple',
  closed_percent: 'Closed %', hours: 'Median hours', p25: 'P25 hours', p75: 'P75 hours',
  closed: 'Closed', eligible: 'Eligible', other_status: 'Other status', missing_close: 'Missing close',
  negative: 'Negative time', over_year: 'Over a year',
};
type Key = keyof typeof labels;
function value(r: Row, k: Key, e?: Evidence, fmt = compact) {
  const n = r[k];
  if (n == null) return '—';
  if (k === 'share_delta') return `${fmt(n)} ${t('pp')}`;
  if (e?.contrast && ['share', 'closed_percent'].includes(e.contrast.metric)) {
    if (k === 'delta') return `${fmt(n)} ${t('pp')}`;
    if (k === 'before' || k === 'after') return `${fmt(n)}%`;
  }
  if (k.endsWith('_delta') && k !== 'rank_delta') return (n > 0 ? '+' : '') + String(+n.toFixed(4));
  return fmt(n) + (['share', 'before_share', 'change', 'closed_percent', 'contribution'].includes(k) ? '%' : '');
}

export function boroughName(name: string, zh: boolean) {
  const { t } = forChinese(zh);
  if (name === 'NYC' && zh) return t('New York City');
  const borough = boroughs.find(b => b.toUpperCase() === name.toUpperCase());
  return borough ? (zh ? t(borough) : borough) : name;
}
export function districtName(code: string, zh: boolean) {
  const { t } = forChinese(zh);
  const borough = boroughs.find(b => districtCodes(b.toUpperCase()).includes(code));
  if (!borough) return code;
  const n = Number(code) % 100;
  return zh ? `${boroughName(borough, true)} · ${t('Community District {number}', { number: n })}` : `${borough} Community District ${n}`;
}
function facet(e: Evidence, index: number, label: string, zh: boolean) {
  const { t, categoryLabel } = forChinese(zh);
  const group = e.query?.group_by[index];
  if (group === 'quarter') return t('{year} Q{quarter}', { year: label.slice(0, 4), quarter: Math.ceil(Number(label.slice(5, 7)) / 3) });
  if (group === 'category') return categoryLabel(label);
  if (group === 'weekday') return t(label);
  return group === 'district' ? districtName(label, zh) : group === 'borough' ? boroughName(label, zh) : label;
}

export function scope(e: Evidence, short = false, zh = false) {
  const { t, categoryLabel } = forChinese(zh);
  const q = e.query;
  if (!q) return `${t(labels[e.contrast!.metric])} · ${e.contrast!.before} → ${e.contrast!.after}`;
  const dates = q.baseline ? `${q.baseline.start} – ${q.baseline.end_inclusive} → ` : '';
  const area = q.districts.length ? q.districts.map(code => districtName(String(code), zh)).join(' + ') : q.boroughs.map(b => boroughName(b, zh)).join(' + ') || 'NYC';
  const reported = q.districts.length && t('Reported area');
  return [area, reported && (short ? reported : `${reported} · ${t('code')} ${q.districts.join(' + ')}`), `${dates}${q.start} – ${q.end_inclusive}`,
    q.agencies.join(' + '), short && q.categories.length > 3 ? t('{n} selected categories', { n: q.categories.length }) : [...new Set(q.categories.map(categoryLabel))].join(' + '), q.all_categories_base && t('Base: all categories after exclusions'),
    q.exclude.length && `${t('Excluding')} ${q.exclude.map(categoryLabel).join(', ')}`, q.group_by.includes('district') && t('Regular boards only'),
    q.leaders && t('Top {n} in either period', { n: q.leaders }),
    short && e.reused && t('Reused'), e.coverage !== 'complete' && t(e.coverage)].filter(Boolean).join(' · ');
}

export function Grid({ e, metric, cited = [], zh = false }: { e: Evidence; metric?: Key; cited?: string[]; zh?: boolean }) {
  const { t, numberLabel } = useLabels();
  const readable = (n?: number | null) => n == null ? '—' : Math.abs(n) > 0 && Math.abs(n) < .1 ?
    compact(n) : numberLabel(n, metric === 'closed_percent' || Math.abs(n) < 1 ? 2 : 1);
  if (!e.rows.length) return <p>{t('No observations returned')} · {t(e.coverage)}</p>;
  const paired = e.query?.baseline;
  const summary = e.contrast ? ['before', 'after', 'delta', 'change'] :
    paired ? ['before', 'count', 'delta', 'change', ...(e.query?.order === 'rank_shift' ?
      ['before_rank', 'rank'] : e.query?.order === 'share_shift' ? ['share_delta'] : [])] :
    ['count', 'share', 'hours', 'closed_percent', 'change'];
  // For a single projected category the scope already names it. On mobile show
  // the comparison measure next to its group, before secondary columns.
  const projected = metric && e.query?.all_categories_base && e.query.categories.length === 1 &&
    e.query.group_by.at(-1) === 'category' && e.rows.every(r => r.labels.at(-1) === e.query!.categories[0]);
  const dims = projected ? e.query!.group_by.slice(0, -1) : e.query?.group_by;
  if (projected) summary.push('base');
  const supporting = metric === 'daily' ? ['count', 'days', 'daily_delta'] :
    metric === 'closed_percent' ? ['closed', 'count', 'closed_percent_delta'] : metric === 'hours' ? ['eligible', 'closed', 'hours_delta'] : summary;
  const keys = (Object.keys(labels) as Key[]).filter(k => e.rows.some(r => r[k] != null) &&
    (!metric || k === metric || supporting.includes(k)));
  if (metric && !paired) keys.sort((a, b) => Number(b === metric) - Number(a === metric));
  return <div className="ai-scroll" tabIndex={0}>
    <table aria-label={scope(e, true, zh)}><thead><tr>
      {!metric && <th>{t('Cell')}</th>}{dims?.map(d => <th key={d}>{t(d)}</th>)}
      {keys.map(k => <th className="num" key={k}>{t(labels[k])}</th>)}
    </tr></thead><tbody>{e.rows.map((row, i) => <tr key={i}>
      {!metric && <td>{e.id}.{i + 1}</td>}{dims?.map((d, j) => <td key={j} title={d === 'category' ? row.labels[j] : undefined}>
        {projected && d === 'month' ? row.labels[j].slice(0, 7) : facet(e, j, row.labels[j], zh)}</td>)}
      {keys.map(k => <td className="num" key={k} title={metric ? value(row, k, e, exact) : undefined}>{cited.includes(`${e.id}.${i+1}.${k}`) ?
        <mark>{value(row, k, e, exact)}</mark> : value(row, k, e, metric ? readable : exact)}</td>)}
    </tr>)}</tbody></table>
  </div>;
}

// Keep analytical ink local to each result, not the entire answer or composer.
export function chartInk(metric: string): CSSProperties & { '--chart-ink': string } {
  return { '--chart-ink': toneFor(metric) };
}

// A study may compare more series than boroughs. Keep the legend and marks in sync.
export function seriesInk(metric: string) {
  const colors = seriesColors(metric);
  return (i: number) => colors[i] ?? `hsl(${(i * 137.5) % 360} 60% 32%)`;
}

const requestInk = seriesInk('311');
function Groups({ e, view, max, zh }: { e: Evidence; view: View; max: number; zh: boolean }) {
  const { t } = useLabels();
  const mix = view.kind === 'composition';
  const series = [...new Set(e.rows.map(r => r.labels[1]))];
  const color = (r: Row) => requestInk(series.indexOf(r.labels[1]));
  return <div className="ai-groups">{[...rowGroups(e.rows)].map(([name, rows]) => <div key={name}>
    <h4>{facet(e, 0, name, zh)}{mix && <span> · {t('{count} requests', { count: exact(rows[0].base) })}</span>}</h4>
    {mix && <div className="ai-stack" aria-hidden>{rows.map(r => <i key={r.labels[1]} style={{
      background: color(r), width: `${100 * r.count! / r.base!}%`,
    }} />)}</div>}
    <div className={mix ? 'ai-parts' : 'ai-bars'}>{rows.map(r => <div key={r.labels[1]}>
      <span>{mix && <i style={{ background: color(r) }} />}{facet(e, 1, r.labels[1], zh)}</span>
      {!mix && <span><i style={{ width: `${100 * r[view.metric]! / max}%`, background: color(r) }} /></span>}
      <b>{value(r, view.metric)}</b>
    </div>)}</div>
  </div>)}{mix && <small>{t('Each bar is the full base. Gray = share not displayed, not zero.')}</small>}</div>;
}

export function Graphic({ e, view, zh = false }: { e: Evidence; view: View; zh?: boolean }) {
  const { t } = useLabels();
  const { metric, kind } = view;
  const max = Math.max(1, ...e.rows.map(r => r[metric]!));
  const point = (r: Row, i: number) => ({ x: 48 + i * 504 / (e.rows.length - 1), y: 154 - r[metric]! / max * 119 });
  const title = t('{metric} by {groups}', { metric: t(labels[metric]), groups: e.query!.group_by.map(group => t(group)).join(' / ') });
  return <figure className="ai-figure" style={chartInk('311')}>
    <figcaption><b>{title}</b><span>{scope(e, true, zh)}</span></figcaption>
    {kind === 'table' ? <Grid e={e} metric={metric} zh={zh} /> : kind === 'composition' || kind === 'grouped' ?
      <Groups e={e} view={view} max={max} zh={zh} /> : kind === 'bar' ? <div className="ai-bars">{e.rows.map((r, i) =>
      <div key={i}><span>{facet(e, 0, r.labels[0], zh)}</span><span><i style={{ width: `${100 * r[metric]! / max}%` }} /></span>
        <b>{value(r, metric)}</b></div>)}</div> :
      <div className="ai-plot" tabIndex={0}><svg viewBox="0 0 600 190" role="img" aria-label={title}>
        {[35, 94, 154].map(y => <line key={y} x1="48" x2="552" y1={y} y2={y} stroke="var(--rule)" />)}
        <polyline fill="none" stroke="var(--chart-ink)" strokeWidth="3" points={e.rows.map((r, i) => {
          const { x, y } = point(r, i); return `${x},${y}`;
        }).join(' ')} />
        {e.rows.map((r, i) => {
          const { x, y } = point(r, i);
          const every = Math.ceil((e.rows.length - 1) / 4);
          const show = i === 0 || i === e.rows.length - 1 || (i % every === 0 && i <= e.rows.length - 1 - every);
          return <g key={i}><circle cx={x} cy={y} r={show ? 4 : 2} fill="var(--chart-ink)">
            <title>{r.labels[0]} · {value(r, metric, e, exact)}</title></circle>
            {show && <><text x={x} y={y-12}>{value(r, metric, e, exact)}</text><text x={x} y={178}>
              {e.query!.group_by[0] === 'month' ? r.labels[0].slice(0, 7) : facet(e, 0, r.labels[0], zh)}</text></>}
          </g>;
        })}
      </svg></div>}
    {kind === 'line' && e.query?.group_by[0] === 'week' && <small>{t('Monday labels · first and last weeks include only days in the selected period.')}</small>}
    {e.truncated && <small>{t('Top groups only · full bases before ranking.')}{e.ties_cut && ` ${t('Tie at cutoff.')}`}</small>}
  </figure>;
}
