import { forChinese, t, useLabels } from '../i18n';
import { useState } from 'react';
import { researchText } from '../analysis/research';
import type { Reply } from '../api/assistant';
import type { ProfileResult, ProfileRow } from '../api/acs';
import { boroughName, chartInk, seriesInk } from './AnalyticalViews';
import { sourceNote } from '../i18n/sources';
import { compact, exact } from './numbers';
import './acs.css';

const groupNames = {
  age: 'Year built · housing units', tenure: 'Tenure · occupied units',
  structure: 'Units by size of structure', fuel: 'Heating fuel · occupied units',
  sex: 'Residents · sex', population_age: 'Residents · age',
};
const groupKeys: Record<string, string[]> = {
  age: ['age_pre1940', 'age_1940_59', 'age_1960_79', 'age_1980_99', 'age_2000_19', 'age_2020_plus'],
  structure: ['structure_single', 'structure_2_4', 'structure_5_19', 'structure_20_49', 'structure_50_plus', 'structure_other'],
  fuel: ['fuel_gas', 'fuel_bottled', 'fuel_electric', 'fuel_oil', 'fuel_other', 'fuel_none'],
  tenure: ['owner_share', 'renter_share'], sex: ['male_share', 'female_share'],
  population_age: ['under18_share', 'working_age_share', 'senior_share'],
};
const extras = {
  count: 'Requests', raw_rank: 'Raw rank', rate: 'Normalized', rate_rank: 'Rate rank',
  selected_days: 'Selected days', weather_days: 'Valid weather days', weather_mean: 'Selected mean',
  rate_per_day: 'Normalized / selected day',
  raw_delta: 'Change in requests', rate_delta: 'Change in rate', change_pct: 'Relative change (%)',
  raw_delta_rank: 'Rank by change in requests', rate_delta_rank: 'Rank by change in rate',
  raw_rank_move: 'Raw rank gain over time', rate_rank_move: 'Rate rank gain over time',
  normalization_shift: 'Rank gain after normalization', delta_rank_move: 'Rank gain after normalizing changes',
};
const binColor = seriesInk('acs');
const fmt = (n?: number | null) => compact(n);
const byArea = (p: ProfileResult) => p.rows.filter(r => r.label !== 'Across boroughs');
function area(r: ProfileRow, zh: boolean) {
  const { t } = forChinese(zh);
  if (r.borough) return boroughName(r.borough, zh);
  if (r.label === 'NYC') return t('New York City');
  return r.label.replace(/^(?:MN|BX|BK|QN|SI)\d{2} (.+) \(CD \d+ (?:Approximation|Equivalent)\)$/, '$1');
}
const label = (zh: boolean, p: ProfileResult, k: string) => forChinese(zh).t(p.definitions[k].label);
const wxUnit = (q: ProfileResult['query']) => q.exposure?.variable === 'PRCP' ? t('mm') : '°C';

function scope(zh: boolean, p: ProfileResult) {
  const { t, categoryLabel } = forChinese(zh);
  const q = p.query, w = q.exposure;
  if (!q.denominator) return '';
  const base = label(zh, p, q.denominator);
  const range = w && [w.at_least != null && `≥ ${w.at_least}`, w.below != null && `< ${w.below}`].filter(Boolean).join(' · ');
  return [q.categories.map(categoryLabel).join(' + ') || t('All 311 requests'),
    q.exclude.length && `${t('Excluding')} ${q.exclude.map(categoryLabel).join(', ')}`, q.agencies.join(' + '),
    `${q.start} – ${q.end_inclusive}`, w && `${w.variable} ${range} ${wxUnit(q)} · ${t(w.method === 'grid' ? 'NOAA county gridded estimate' : w.method)}`,
    t('Requests per {scale} {base}', { scale: fmt(q.scale), base }),
  ].filter(Boolean).join(' · ');
}

function estimate(zh: boolean, p: ProfileResult, row: ProfileRow, k: string) {
  const { t } = forChinese(zh);
  const value = row.metrics[k], moe = row.metrics[k + '_moe'];
  if (value == null) return '—';
  const percent = p.definitions[k].unit === '%';
  return `${exact(value)}${percent ? '%' : ''}${moe == null ? ' *' : ` ± ${exact(moe)}${percent ? ` ${t('pp')}` : ''}`}`;
}

type Props = { p: ProfileResult; zh: boolean };
function vintage(zh: boolean, p: ProfileResult) {
  const { t } = forChinese(zh);
  return t(p.vintage === 'acs1_2025' ? 'ACS 2025 one-year estimates' : 'ACS 2020–2024 five-year estimates');
}
function Uncertainty({ p }: { p: ProfileResult }) {
  const { t } = useLabels();
  const missing = byArea(p).some(r => Object.keys(p.definitions).some(k => r.metrics[k] != null && r.metrics[k + '_moe'] == null));
  if (!missing) return null;
  return <small>{t('* No numeric margin of error reported, not zero uncertainty. Controlled population estimates are not exact headcounts.')}</small>;
}
export function ProfileEvidence({ p, zh }: Props) {
  const { t } = useLabels();
  const q = p.query, rows = byArea(p), fit = p.rows.find(r => r.label === 'Across boroughs');
  const caption = t('Estimates & methods');
  const dollars = p.vintage === 'acs1_2025' ? 2025 : 2024;
  return <details className="acs-details" style={chartInk('acs')}><summary>{caption} · {vintage(zh, p)}
    {rows.length > 0 && ` · ${area(rows[0], zh)}${rows.length > 1 ? ` + ${rows.length - 1}` : ''}`}</summary>
    {q.denominator && <p>{scope(zh, p)} · {t('Period requests × scale / estimated base. Not annualized, unique people or share of defective units. No rate interval computed.')}</p>}
    {!!q.districts.length && <p>{t('CDTAs group whole tracts for context only, not Community Districts, reported 311 areas or radii. County medians are not local medians.')}</p>}
    <p>{t('US Census Bureau survey estimates, not exact counts. ± denotes the margin of error at 90% confidence. Derived margins are approximate. pp = percentage points; — = unavailable.')}</p>
    {p.definitions.rent && <p>{t('Gross rent in {year} dollars covers cash-paying renters and includes applicable utilities and fuel. Not a current listing price.', { year: dollars })}</p>}
    {p.definitions.income && <p>{t('Household income in the preceding 12 months, in {year} dollars.', { year: dollars })}</p>}
    <div className="ai-scroll" tabIndex={0}><table aria-label={caption}><thead><tr><th>{t('Measure')}</th>
      {rows.map(r => <th key={r.label} className="num">{r.borough || r.label === 'NYC' ? area(r, zh) : researchText(r.label, zh ? 'zh-CN' : 'en')}<br />{t(r.geography)}</th>)}
    </tr></thead><tbody>
      {Object.entries(extras).filter(([k]) => rows.some(r => Object.hasOwn(r.metrics, k))).map(([k, title]) =>
        <tr key={k}><td>{t(title)} {k === 'weather_mean' && wxUnit(q)}</td>{rows.map(r => <td key={r.label} className="num">{exact(r.metrics[k])}</td>)}</tr>)}
      {Object.entries(p.definitions).map(([k, d]) => <tr key={k}>
        <td>{label(zh, p, k)} · {t(d.unit)}</td>
        {rows.map(r => <td key={r.label} className="num">{estimate(zh, p, r, k)}
          {r.metrics[k + '_base'] != null && <small>{fmt(r.metrics[k + '_num'])} / {fmt(r.metrics[k + '_base'])}</small>}
        </td>)}
      </tr>)}
    </tbody></table></div>
    <Uncertainty p={p} />
    {fit && <p>{t(fit.label)} · n={fmt(fit.metrics.n)} · Pearson {exact(fit.metrics.pearson)} · Spearman {exact(fit.metrics.spearman)}</p>}
    {Object.entries(p.definitions).map(([k, d]) => <p key={k}><b>{label(zh, p, k)}</b> · {t(d.universe)} · {d.source}</p>)}
    {p.notes.map((note, i) => <p key={i}>{sourceNote(note, zh ? 'zh-CN' : 'en')}</p>)}
    <p>ACS · SHA-256 {p.edition_sha256}</p>
  </details>;
}

function Changes({ p, before, zh }: Props & { before: ProfileResult }) {
  const { t, numberLabel } = useLabels();
  const rows = byArea(p).sort((a,b) => a.metrics.rate_delta_rank! - b.metrics.rate_delta_rank!);
  const title = t('Change in requests vs change in rate');
  const change = (v: number | null) => v == null ? '—' : Math.abs(v) > 0 && Math.abs(v) < .01 ? v.toPrecision(2) : numberLabel(v);
  return <figure className="ai-figure ai-comparison" style={chartInk('311')}>
    <figcaption><b>{title}</b><span>{before.query.start} – {before.query.end_inclusive} → {scope(zh, p)} · {vintage(zh, p)}</span></figcaption>
    <div className="ai-scroll" tabIndex={0}><table aria-label={title}>
      <thead><tr><th>{t('Area')}</th>{['Change in rate', 'Change in requests', 'Rank by increase: raw → rate', 'Relative change (%)'].map(k => <th key={k} className="num">{t(k)}</th>)}</tr></thead>
      <tbody>{rows.map(r => <tr key={r.label}><td>{area(r, zh)}</td>
        <td className="num" title={exact(r.metrics.rate_delta)}><b>{change(r.metrics.rate_delta)}</b></td>
        <td className="num">{fmt(r.metrics.raw_delta)}</td>
        <td className="num">{r.metrics.raw_delta_rank} → {r.metrics.rate_delta_rank}
          {!!r.metrics.delta_rank_move && <small>{r.metrics.delta_rank_move > 0 ? '+' : ''}{r.metrics.delta_rank_move}</small>}</td>
        <td className="num" title={exact(r.metrics.change_pct)}>{change(r.metrics.change_pct)}</td></tr>)}</tbody>
    </table></div>
    <small>{t('Later minus earlier, using one survey base. Rank 1 is the largest signed change, not the highest level.')}</small>
  </figure>;
}

function Ranking({ p, zh }: Props) {
  const { t } = useLabels();
  const rows = byArea(p).sort((a, b) => (a.metrics.rate_rank ?? Infinity) - (b.metrics.rate_rank ?? Infinity));
  const max = Math.max(...rows.map(r => r.metrics.rate ?? 0));
  const changed = rows.some(r => r.metrics.raw_rank !== r.metrics.rate_rank);
  return <div className="ai-scroll" tabIndex={0}><table aria-label={t('Raw vs normalized')}>
    <thead><tr><th>{t('Area')}</th>
      <th className="num">{t(extras.rate)}</th><th className="num">{t(extras.count)}</th>
      {changed && <th className="num">{t('Rank change')}</th>}</tr></thead>
    <tbody>{rows.map(r => <tr key={r.label}><td>{area(r, zh)}</td>
      <td className="num"><b>{compact(r.metrics.rate, rows.map(row => row.metrics.rate))}</b><i className="acs-bar" style={{ width: `${max ? (r.metrics.rate ?? 0) / max * 100 : 0}%` }} /></td>
      <td className="num">{fmt(r.metrics.count)}</td>
      {changed && <td className="num">{fmt(r.metrics.raw_rank)} → {fmt(r.metrics.rate_rank)}</td>}
    </tr>)}</tbody>
  </table></div>;
}

function Scatter({ p, zh }: Props) {
  const { t } = useLabels();
  const x = p.query.associate!, y = p.query.exposure ? 'rate_per_day' : 'rate';
  const title = `${label(zh, p, x)} (${t(p.definitions[x].unit)}) × ${t(extras[y])}`;
  return <BoroughScatter data={byArea(p)} x={x} y={y} title={title} stats={p.rows.at(-1)!.metrics} zh={zh} />;
}

export function BoroughScatter({ data, x, y, title, stats, zh, source = 'acs' }: {
  source?: 'acs' | 'hpd'; data: Pick<ProfileRow, 'label' | 'borough' | 'metrics'>[]; x: string; y: string; title: string;
  stats: ProfileRow['metrics']; zh: boolean;
}) {
  const { t } = useLabels();
  const color = seriesInk(source);
  const rows = data.filter(r => r.metrics[x] != null && r.metrics[y] != null);
  const extent = (key: string) => {
    const values = rows.map(r => r.metrics[key]!);
    return [Math.min(...values), Math.max(...values)];
  };
  const [x0, x1] = extent(x), [y0, y1] = extent(y);
  if (rows.length !== stats.n || x0 === x1 || y0 === y1) return null;
  return <><b>{title}</b><div className="acs-plot">
    <svg viewBox="0 0 420 244" role="img" aria-label={title}>
      <path d="M80 24V206H364 M80 24H364" fill="none" stroke="var(--rule)" strokeWidth="2" />
      <text x="39" y="30">{fmt(y1)}</text><text x="39" y="212">{fmt(y0)}</text>
      <text x="80" y="236">{fmt(x0)}</text><text x="364" y="236">{fmt(x1)}</text>
      {rows.map(({ metrics: m, label: b }, i) => <circle key={b} cx={80 + 284 * (m[x]! - x0) / (x1 - x0)}
        cy={206 - 182 * (m[y]! - y0) / (y1 - y0)} r="8" fill={color(i)} stroke="white"><title>{boroughName(b, zh)} · {exact(m[x])}, {exact(m[y])}</title></circle>)}
    </svg>
    <div className="ai-parts">{rows.map((r, i) => <div key={r.label}><span><i style={{ background: color(i) }} />{boroughName(r.borough ?? r.label, zh)}</span>
      <b>{compact(r.metrics[x], rows.map(s => s.metrics[x]))}, {compact(r.metrics[y], rows.map(s => s.metrics[y]))}</b></div>)}</div>
  </div><small>n={fmt(stats.n)} · Pearson {exact(stats.pearson)} · Spearman {exact(stats.spearman)} · {t('One point per borough. Descriptive only, no significance or causal inference.')}</small></>;
}

// A valid ratio is not necessarily a valid partition. Never stretch incomplete
// metrics, mixed denominators or a subset of bins to look like a full distribution.
function partitions(rows: ProfileRow[], keys: string[]) {
  return rows.length > 0 && rows.every(({ metrics: m }) => {
    const base = m[keys[0] + '_base'];
    return !!base && keys.every(k => m[k] != null && m[k + '_base'] === base) &&
      keys.reduce((sum, k) => sum + m[k + '_num']!, 0) === base;
  });
}

function Composition({ p, keys, zh }: Props & { keys: string[] }) {
  const { t } = useLabels();
  const rows = byArea(p).filter(r => keys.some(k => r.metrics[k] != null));
  const [selected, select] = useState<string | null>(null);
  const [preview, hover] = useState<{ row: ProfileRow; key: string } | null>(null);
  const active = preview?.key ?? selected;
  const inspect = (m: ProfileRow['metrics'], k: string) =>
    `${label(zh, p, k)} · ${exact(m[k])}% (${exact(m[k + '_num'])} / ${exact(m[k + '_base'])})`;
  return <div className="acs-distribution" onKeyDown={e => { if (e.key === 'Escape') { select(null); hover(null); } }}>
    {rows.map(row => {
      const m = row.metrics;
      const older = keys === groupKeys.age && 100 * (m.age_pre1940_num! + m.age_1940_59_num!) / m.age_pre1940_base!;
      return <div key={row.label} className="acs-composition">
        <b>{area(row, zh)}{older !== false && <span> · {t('Before 1960')} ≈ {fmt(older)}%</span>}</b>
        <div className="ai-stack" role="group" aria-label={area(row, zh)}>{keys.map((k, i) => {
          const tip = inspect(m, k);
          return <button key={k} type="button" style={{ width: `${m[k]}%`, background: binColor(i) }}
            aria-label={tip} aria-pressed={active === k} tabIndex={m[k] ? 0 : -1}
            onMouseEnter={() => hover({ row, key: k })} onMouseLeave={() => hover(null)}
            onFocus={() => hover({ row, key: k })} onBlur={() => hover(null)} onClick={() => select(k)}>
            <i aria-hidden>{compact(m[k], rows.map(r => r.metrics[k]))}%</i>
          </button>;
        })}</div>
        {preview?.row === row && <output>{inspect(m, preview.key)}</output>}
      </div>;
    })}
    <div className="ai-parts">{keys.map((k, i) => <button key={k} type="button" aria-pressed={active === k}
      onClick={() => { hover(null); select(selected === k ? null : k); }}>
      <i style={{ background: binColor(i) }} />{label(zh, p, k)}{rows.length === 1 && ` · ${fmt(rows[0].metrics[k])}%`}
    </button>)}</div>
    {selected && <div className="acs-exact" aria-live="polite">{rows.map(r =>
      <p key={r.label}><b>{area(r, zh)}</b> · {inspect(r.metrics, selected)}</p>)}</div>}
    <small>{t('Each row totals 100%. Select a legend item for exact shares and bases across areas.')}</small>
  </div>;
}

interface Chart { title: string; p: ProfileResult; kind: 'rank' | 'scatter' | 'composition' | 'measure'; keys: string[]; group?: string }
function charts(zh: boolean, p: ProfileResult): Chart[] {
  const { t } = forChinese(zh);
  const areas = byArea(p), options: Chart[] = [];
  if (p.query.associate && p.rows.at(-1)?.metrics.pearson != null) options.push({ p, kind: 'scatter', keys: [], title: t('Across boroughs') });
  if (p.query.denominator && areas.filter(r => r.metrics.rate != null).length > 1)
    options.push({ p, kind: 'rank', keys: ['rate'], title: t('Requests adjusted for size') });
  const fields = Object.keys(p.definitions);
  const grouped = new Set<string>();
  for (const [group, title] of Object.entries(groupNames)) {
    const keys = groupKeys[group];
    if (!keys.every(k => p.definitions[k]?.unit === '%') || !partitions(areas.filter(r => keys.some(k => r.metrics[k] != null)), keys)) continue;
    options.push({ p, kind: 'composition', keys, group, title: t(title) });
    keys.forEach(k => grouped.add(k));
  }
  for (const k of fields) {
    if (grouped.has(k) || areas.filter(r => r.metrics[k] != null).length < 2) continue;
    const title = k === 'rent' ? t('Median monthly gross rent') : label(zh, p, k);
    options.push({ p, kind: 'measure', keys: [k], title: `${title} (${t(p.definitions[k].unit)})` });
  }
  return options;
}

// One profile may contain several different analyses. Rank the *available*
// views, not the tools or the answer, by the subject named in this turn.
const topics: Record<string, RegExp> = {
  age: /year built|housing age|building age|age (?:mix|composition)|built (?:before|in)|construction|老房|楼龄|房龄|建成|年代|建造/i,
  structure: /structure|units per|housing type|住房类型|户数|住宅类型|住房结构/i,
  tenure: /tenure|owner|renter|租住|租户|自住/i,
  fuel: /fuel|electric|gas|燃料|燃气|电力/i,
  sex: /gender|sex|性别/i, population_age: /age (?:group|distribution)|年龄/i,
  rent: /\brents?\b|rental (?:price|cost)|afford|budget|租金|房租|预算/i,
  income: /income|收入/i, burden_share: /burden|负担/i, population: /population|人口/i,
  rate: /per (?:capita|thousand|million|\d)|normaliz|rank|每千|每万|排名|折算|考虑.*规模/i,
};
function relevance(c: Chart, question: string) {
  if (c.kind === 'scatter') return 3;
  if (c.kind === 'rank' && (topics.rate.test(question) || topics[c.p.query.denominator!]?.test(question))) return 3;
  const topic = c.group ?? c.keys[0];
  if (topics[topic]?.test(question)) return 2;
  if (c.kind === 'rank') return 1;
  return topic === 'age' ? -1 : 0;
}

function ProfileTable({ p, zh }: Props) {
  const { t, numberLabel } = useLabels();
  const fields = Object.keys(p.definitions);
  return <figure className="ai-figure ai-comparison" style={chartInk('acs')}>
    <figcaption><b>{vintage(zh, p)}</b>{p.query.denominator && <span>{scope(zh, p)}</span>}</figcaption>
    <div className="ai-scroll" tabIndex={0}><table><thead><tr><th>{t('Area')}</th>
      {fields.map(k => <th key={k} className="num">{label(zh, p, k)} ({t(p.definitions[k].unit)})</th>)}
      {p.query.denominator && <><th>{t('Requests')}</th><th>{t('Normalized')}</th></>}</tr></thead>
      <tbody>{byArea(p).map(r => <tr key={r.label}><td>{area(r, zh)}</td>
        {[...fields, ...(p.query.denominator ? ['count', 'rate'] : [])].map(k =>
          <td key={k} className="num">{r.metrics[k] == null ? '—' : numberLabel(r.metrics[k])}</td>)}
      </tr>)}</tbody></table></div>
  </figure>;
}

export default function AcsViews({ results, zh, question, primary, artifact_kind }: {
  results: ProfileResult[]; zh: boolean; question: string; primary: string[]; artifact_kind?: Reply['artifact_kind'];
}) {
  const { t } = useLabels();
  const selected = results.filter(p => primary.includes(p.id));
  const paired = selected.filter(p => p.baseline_id && results.some(other => other.id === p.baseline_id));
  if (paired.length) return <section className="acs-views">{paired.map(p =>
    <Changes key={p.id} p={p} zh={zh} before={results.find(other => other.id === p.baseline_id)!} />)}</section>;
  if (artifact_kind === 'table') return selected.map(p => <ProfileTable key={p.id} p={p} zh={zh} />);
  const options = selected.flatMap(p => charts(zh, p)).sort((a, b) => relevance(b, question) - relevance(a, question));
  const choice = options[0];
  if (!choice) return null;
  const key = choice.keys[0];
  const rows = byArea(choice.p).filter(r => choice.kind !== 'measure' || Object.hasOwn(r.metrics, key));
  const max = Math.max(1, ...rows.map(r => r.metrics[key] ?? 0));
  const linked = choice.kind === 'rank' || choice.kind === 'scatter';
  const unit = choice.p.definitions[key]?.unit;
  const chart = <figure className="ai-figure" style={chartInk(choice.kind === 'rank' ? '311' : 'acs')}><figcaption>
      <b>{choice.title}</b>
      <span>{[linked && scope(zh, choice.p), vintage(zh, choice.p),
        key === 'rent' && t('Historical gross rent, not current listings'),
        choice.p.query.districts.length > 0 && rows.some(r => !r.borough) && t('Approximate census areas'),
      ].filter(Boolean).join(' · ')}</span>
    </figcaption>
    {choice.kind === 'rank' ? <Ranking p={choice.p} zh={zh} /> : choice.kind === 'scatter' ? <Scatter p={choice.p} zh={zh} /> :
      choice.kind === 'composition' ? <Composition key={choice.p.id} p={choice.p} keys={choice.keys} zh={zh} /> :
        <div className="acs-measure">{rows.map(r => <div key={r.label}>
          <span>{area(r, zh)}</span><b title={estimate(zh, choice.p, r, key)}>{r.metrics[key] == null ? '—' :
            `${unit.startsWith('USD') ? '$' : ''}${compact(r.metrics[key], rows.map(x => x.metrics[key]))}${unit === '%' ? '%' : ''}`}</b>
          <i className="acs-bar" style={{ width: `${100 * (r.metrics[key] ?? 0) / max}%` }} />
        </div>)}</div>}
  </figure>;
  return <section className="acs-views">{chart}</section>;
}
