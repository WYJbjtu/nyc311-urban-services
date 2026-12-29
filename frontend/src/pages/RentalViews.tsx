import { forChinese, locale, usd, useLabels } from '../i18n';
import { useState } from 'react';
import { seriesColors } from '../analysis/palettes';
import type { Reply } from '../api/assistant';
import type { HousingResult } from '../api/housing';
import type { RentalMetric, RentalResult, RentalRow } from '../api/rentals';
import { boroughName, chartInk } from './AnalyticalViews';
import { housingScope } from './HousingViews';
import { sourceNote } from '../i18n/sources';
import { exact } from './numbers';
import './rentals.css';

const labels: Record<string, string> = {
  zori: 'Zillow Observed Rent Index (ZORI)', asking: 'Median asking rent', inventory: 'Rental inventory',
  safmr: 'HUD Small Area Fair Market Rent', split: 'Hypothetical cost per person', discount_pct: 'Share with a price cut',
  mom_pct: 'MoM', yoy_pct: 'YoY', mom_delta: 'Monthly change', yoy_delta: 'Yearly change', vs_first: 'vs. first',
  rent: 'Supplied whole rent', budget: 'Budget', gap: 'Whole unit over budget (+)', share: 'Equal split',
  share_gap: 'Per person over budget (+)', annual: 'Whole unit × 12', annual_share: 'Per person × 12',
};
const cautions: Record<RentalMetric, string> = {
  zori: 'Smoothed, stock-weighted rent index, not a median or a listing.',
  asking: 'Monthly advertised rents, not signed leases or live offers.',
  inventory: 'Listings during the month, not homes available today.',
  safmr: 'HUD ZIP benchmark, not asking rent, a voucher entitlement or a local payment standard.',
  split: 'Hypothetical equal shares, not available room prices.',
};
const month = (period: string) => Number(period.slice(0, 4)) * 12 + Number(period.slice(-2));
const seriesKey = (r: RentalRow) => JSON.stringify([r.region_id, r.place, r.bedrooms]);
function format(n: number | null, k: string, metric: RentalMetric, full = false) {
  if (n == null) return '—';
  const pct = k.endsWith('_pct');
  const sign = n > 0 && (pct || k.endsWith('_delta') || k.endsWith('gap') || k === 'vs_first') ? '+' : '';
  if (pct) return (k === 'discount_pct' ? '' : sign) + (full ? exact(n) : n.toLocaleString(locale(), { maximumFractionDigits: 2 })) + '%';
  if (k === 'inventory' || metric === 'inventory') return sign + exact(n);
  if (full) return sign + (n < 0 ? '−' : '') + usd(0).replace('0', exact(Math.abs(n)));
  const cents = !Number.isInteger(n) && (Math.abs(n) < 10 || metric === 'split' || k.includes('share'));
  return sign + usd(n, cents ? 2 : 0);
}
function name(r: RentalRow, zh: boolean) {
  const { t } = forChinese(zh);
  if (r.period === 'scenario') return t('Per person');
  const b = r.bedrooms;
  const beds = b == null ? '' : b === 0 ? t('Studio') : t('{n} BR', { n: b });
  const label = r.borough === r.label.toUpperCase() ? boroughName(r.borough, zh) : r.label;
  return [r.place && !r.label.includes(r.place) && r.place, label, beds].filter(Boolean).join(' · ');
}
function period(p: RentalResult, zh: boolean) {
  const { t } = forChinese(zh);
  if (p.query.metric === 'split') return `${format(p.query.rent, 'rent', 'split')} ÷ ${p.query.people} ${t('people')}`;
  const periods = [...new Set(p.rows.map(r => r.period))].sort();
  return periods.length > 1 ? `${periods[0]} – ${periods.at(-1)}` : periods[0];
}

// Attach a historical rate only to an explicitly labelled, whole-borough comparison.
// A shared parent borough does not make a ZIP or a landmark a matching geography.
function alignedHousing(rows: RentalRow[], housing: HousingResult[]) {
  if (rows.length < 2 || rows.some(r => r.place || r.label.toUpperCase() !== r.borough) ||
      new Set(rows.map(r => r.borough)).size !== rows.length || new Set(rows.map(r => r.period)).size !== 1) return;
  const matches = housing.filter(h => h.query.group_by.join() === 'borough' && !h.query.districts.length &&
    rows.every(r => h.rows.filter(a => a.borough === r.borough && !a.district && !a.group && a.metrics.per_1000_units != null).length === 1));
  if (matches.length === 1) return matches[0];
}

function RentalTable({ p, zh, cited = [], housing = [], full = false }: {
  p: RentalResult; zh: boolean; cited?: string[]; housing?: HousingResult[]; full?: boolean;
}) {
  const { t } = useLabels();
  const { metric } = p.query;
  const h = full ? undefined : alignedHousing(p.rows, housing);
  const compact = metric === 'split' ? ['share_gap', 'annual_share'] : ['gap', 'share', 'share_gap', 'yoy_pct'];
  const keys = [metric, ...(full ? Object.keys(labels) : compact).filter(k => k !== metric &&
    !(metric === 'split' && k === 'share') && p.rows.some(r => Object.hasOwn(r.metrics, k)))];
  const rates = h ? ['per_1000_units', ...(h.query.compare_311.length ? ['requests_per_1000_units'] : [])] : [];
  return <>
    <div className="ai-scroll rent-grid" tabIndex={0}><table aria-label={`${t(labels[metric])} · ${p.id}`}>
      <thead><tr><th scope="col">{t('Area')}</th><th scope="col">{t('Period')}</th>
        {keys.map(k => <th className="num" key={k} scope="col">{t(k === metric && !full ? (metric === 'inventory' ? 'Listings' : 'USD / mo') : labels[k])}</th>)}
        {rates.map(k => <th key={k} className="num" scope="col">{k.startsWith('requests') ? '311' : 'HPD'} {t('/ 1k homes')}</th>)}
        {full && <th scope="col">{t('Source area ID')}</th>}
        {full && metric === 'safmr' && <th scope="col">{t('Effective dates · revision')}</th>}
        {full && metric !== 'split' && <th scope="col">{t('Released')}</th>}
      </tr></thead>
      <tbody>{p.rows.map((r, i) => <tr key={i}>
        <td>{name(r, zh)}{full && <><br /><small>{p.id}.{i + 1}</small></>}</td>
        <td>{r.period === 'scenario' ? t('Scenario') : r.period}</td>
        {keys.map(k => {
          const v = format(r.metrics[k], k, metric, full);
          return <td key={k} className="num">{cited.includes(`${p.id}.${i + 1}.${k}`) ? <mark>{v}</mark> : v}</td>;
        })}
        {rates.map(k => <td className="num" key={k}>{h?.rows.find(a => a.borough === r.borough)?.metrics[k]?.toFixed(2) ?? '—'}</td>)}
        {full && <td>{r.region_id}</td>}
        {full && metric === 'safmr' && <td>{r.effective ?? '—'} – {r.end ?? '—'} · {t(r.revision ?? '—')}</td>}
        {full && metric !== 'split' && <td>{r.release ?? '—'}</td>}
      </tr>)}</tbody>
    </table></div>
    {h && <small>{t('Historical context per 1,000 ACS homes, not conditions that month')} · {h.id} · {housingScope(h, zh)}</small>}
  </>;
}

export function RentalEvidence({ result: p, zh, cited }: { result: RentalResult; zh: boolean; cited?: string[] }) {
  const { t, usd } = useLabels();
  const { metric, people, budget } = p.query;
  return <details className="rent-details" style={chartInk('rental')}><summary>{t('Rent data & methods')} · {p.id} · {t(labels[metric])}</summary>
    <p>{metric === 'split' ? t(p.attribution) : p.attribution} · {period(p, zh)}</p>
    <p>{t(cautions[metric])} {t(p.definition)}</p>
    {p.rows.some(r => r.place) && <p>{t('Reference areas are not landmark radii. Postal ZIPs are distinct from Census ZCTAs.')}</p>}
    {people != null && people > 1 && metric !== 'split' && <p>{t('Hypothetical split among {people} people, not a quoted room price.', { people })}</p>}
    {budget != null && <p>{t(labels.budget)} {usd(budget)} · {t('Gap = monthly cost minus budget. Positive means over budget.')}</p>}
    {p.rows.some(r => r.metrics.annual != null || r.metrics.annual_share != null) && <p>{t('Annual costs assume an unchanged monthly amount.')}</p>}
    {metric === 'asking' && <p>{t('Price cuts measure the share of listings reduced in that month, not the size of the cut. Thin inventory can make the median volatile.')}</p>}
    <p>{t('— means unavailable, not zero.')}</p>
    {!!p.rows.length && <RentalTable p={p} zh={zh} cited={cited} full />}
    {p.notes.map((note, i) => <p key={i}>{sourceNote(note, zh ? 'zh-CN' : 'en')}</p>)}
    {p.observed_at && <p>{t('Acquired')} · {p.observed_at}</p>}
    {p.edition_sha256 && <p>SHA-256 · {p.edition_sha256}</p>}
  </details>;
}

const palette = seriesColors('rental');
function Trend({ p, zh }: { p: RentalResult; zh: boolean }) {
  const { t } = useLabels();
  const { metric, budget } = p.query;
  const groups = new Map<string, RentalRow[]>();
  for (const r of p.rows) {
    const key = seriesKey(r);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(r);
  }
  const [selected, choose] = useState('');
  const series = groups.size > palette.length ? [groups.get(selected) ?? [...groups.values()][0]] : [...groups.values()];
  const periods = [...new Set(p.rows.map(r => r.period))].sort();
  const start = month(periods[0]), end = month(periods.at(-1)!);
  const values = series.flatMap(rows => rows.map(r => r.metrics[metric]).filter(v => v != null));
  if (budget != null) values.push(budget);
  const min = Math.min(...values), max = Math.max(...values);
  const step = Math.max(1, Math.ceil((max - min) * .55));
  const lo = Math.max(0, Math.floor((min + max) / 2) - step);
  const x = (s: string) => 90 + (month(s) - start) / (end - start) * 345;
  const y = (v: number) => 165 - (v - lo) / (2 * step) * 145;
  const mid = periods.find(t => Math.abs((month(t) - start) / (end - start) - .5) < .12);
  return <>
    {groups.size > palette.length && <label>{t('Series')}<select value={selected || seriesKey(series[0][0])} onChange={e => choose(e.target.value)}>
      {[...groups].map(([id, rows]) => <option key={id} value={id}>{name(rows[0], zh)}</option>)}
    </select></label>}
    <div className="ai-parts">{series.map((rows, i) => {
      const last = rows.find(r => r.period === periods.at(-1));
      return <span key={seriesKey(rows[0])}><i style={{ background: palette[i] }} />{name(rows[0], zh)} · {periods.at(-1)} {format(last?.metrics[metric] ?? null, metric, metric)}</span>;
    })}</div>
    {values.length > Number(budget != null) && <svg viewBox="0 0 480 208" role="img" aria-label={`${t(labels[metric])} · ${period(p, zh)}`}>
      {[lo, lo + step, lo + step * 2].map(v => <g key={v}>
        <line x1="90" x2="435" y1={y(v)} y2={y(v)} stroke="var(--rule)" />
        <text x="81" y={y(v) + 5} textAnchor="end">{format(v, metric, metric)}</text>
      </g>)}
      {[periods[0], mid, periods.at(-1)].map(t => t && <text x={x(t)} y="195" key={t}>{t}</text>)}
      {budget != null && <line x1="90" x2="435" y1={y(budget)} y2={y(budget)} stroke="var(--ink)" strokeWidth="2" strokeDasharray="6 5" />}
      {series.map((rows, i) => {
        const sorted = [...rows].sort((a, b) => a.period.localeCompare(b.period));
        return <g key={seriesKey(rows[0])}>{sorted.map((r, j) => {
          const n = r.metrics[metric], prev = sorted[j - 1];
          if (n == null) return null;
          // No interpolation across absent months, including omitted calendar rows.
          const connected = prev && prev.metrics[metric] != null && month(r.period) === month(prev.period) + 1;
          return <g key={r.period}>
            {connected && <line x1={x(prev.period)} x2={x(r.period)} y1={y(prev.metrics[metric]!)} y2={y(n)} stroke={palette[i]} strokeWidth="2.5" />}
            <circle cx={x(r.period)} cy={y(n)} r="3.5" fill={palette[i]}><title>{name(r, zh)} · {r.period} · {format(n, metric, metric)}</title></circle>
          </g>;
        })}</g>;
      })}
    </svg>}
    <small>{t('Gaps indicate missing observations. No carry-forward.')}</small>
  </>;
}

function Comparison({ p, zh, perPerson }: { p: RentalResult; zh: boolean; perPerson: boolean }) {
  const { metric, budget } = p.query;
  const key = (r: RentalRow) => perPerson && (r.bedrooms ?? 0) >= 2 ? 'share' : metric;
  const max = Math.max(1, budget ?? 0, ...p.rows.map(r => r.metrics[key(r)] ?? 0));
  const periods = new Set(p.rows.map(r => r.period));
  const revised = metric === 'safmr' && new Set(p.rows.map(r => `${seriesKey(r)}:${r.period}`)).size < p.rows.length;
  return <div className="rent-bars" tabIndex={0}>{p.rows.map((r, i) => {
    const v = r.metrics[key(r)];
    return <div key={i}>
      <span>{name(r, zh)}{periods.size > 1 && ` · ${r.period}`}{revised && ` · ${r.effective} – ${r.end}`}</span>
      <div className="rent-track" aria-hidden="true">
        {v != null && <i style={{ width: `${100 * v / max}%` }} />}
        {budget != null && <em style={{ left: `${100 * budget / max}%` }} />}
      </div>
      <b>{format(v, key(r), metric)}</b>
    </div>;
  })}</div>;
}

function RentalChart({ p, housing, zh, table }: { p: RentalResult; housing: HousingResult[]; zh: boolean; table: boolean }) {
  const { t, usd } = useLabels();
  const { metric, budget } = p.query;
  const trend = !['safmr', 'split'].includes(metric) && new Set(p.rows.map(r => r.period)).size > 1;
  const [tabular, setTable] = useState(table);
  const [perPerson, setPerPerson] = useState(false);
  const canSplit = metric === 'asking' && !trend && (p.query.people ?? 0) > 1 &&
    p.rows.some(r => (r.bedrooms ?? 0) >= 2 && r.metrics.share != null);
  return <>
    <figcaption>
      <b>{t(labels[metric])} · {t(metric === 'inventory' ? 'Listings' : 'USD / month')}</b>
      <span>{period(p, zh)}</span>
      {budget != null && <span className="rent-limit">{t(labels.budget)} · {usd(budget)}</span>}
      <button type="button" onClick={() => setTable(!tabular)}>{t(tabular ? 'Chart' : 'Compare in table')}</button>
    </figcaption>
    {canSplit && !tabular && <label><input type="checkbox" checked={perPerson} onChange={e => setPerPerson(e.target.checked)} />
      {t('Per person: solo studio or 1 BR, hypothetical {people}-way split for 2 BR (not a room quote)', { people: p.query.people })}</label>}
    {tabular ? <RentalTable p={p} zh={zh} housing={housing} /> : trend ? <Trend p={p} zh={zh} /> : <Comparison p={p} zh={zh} perPerson={canSplit && perPerson} />}
    {metric === 'asking' && p.rows.some(r => (r.metrics.inventory ?? 0) > 0 && r.metrics.inventory! < 10) &&
      <small>{t('Some groups have fewer than 10 listings; those medians may be volatile.')}</small>}
    <small>{t(cautions[metric])} {metric === 'split' ? t(p.attribution) : p.attribution}</small>
  </>;
}

export function RentalViews({ results, housing, primary, zh, question, artifact_kind }: {
  results: RentalResult[]; housing: HousingResult[]; primary: string[]; zh: boolean; question: string;
  artifact_kind?: Reply['artifact_kind'];
}) {
  const selected = results.filter(p => primary.includes(p.id));
  return selected.map(p => {
    const table = artifact_kind ? artifact_kind === 'table' :
      /表格|对比表|列表|\btable\b/i.test(question) || !!alignedHousing(p.rows, housing);
    return <figure key={p.id} className="ai-figure rent-figure" style={chartInk('rental')}>
      <RentalChart p={p} housing={housing} zh={zh} table={table} />
    </figure>;
  });
}
