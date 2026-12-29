import { forChinese, t, useLabels } from '../i18n';
import { useState } from 'react';
import { toneFor } from '../analysis/palettes';
import { researchText } from '../analysis/research';
import { acsShares, axes, rates, housingMetrics, type HousingMetric, type HousingResult, type HousingRow } from '../api/housing';
import { sourceNote } from '../i18n/sources';
import { BoroughScatter } from './AcsViews';
import { boroughName, chartInk, districtName } from './AnalyticalViews';
import { compact, exact } from './numbers';
import './housing.css';

const labels: Record<HousingMetric, string> = {
  violations: 'HPD violations', buildings: 'Distinct buildings cited', covered: 'Active HPD buildings',
  matched_violations: 'Violations in active inventory', matched_buildings: 'Cited active buildings',
  per_100_buildings: 'Violations per 100 active buildings', affected_pct: 'Share of active buildings cited',
  housing_units: 'ACS housing units', per_1000_units: 'HPD per 1,000 housing units', share_pct: 'Share of selected violations',
  requests: '311 requests', requests_per_1000_units: '311 per 1,000 housing units', population: 'ACS residents',
  per_1000_people: 'HPD per 1,000 residents', requests_per_1000_people: '311 per 1,000 residents', base: 'Share base',
  raw_rank: 'HPD rank by count', rate_rank: 'HPD rank per 1,000 units', pre_1960_pct: 'Housing built before 1960',
  n: 'Boroughs', pearson: 'Pearson', spearman: 'Spearman',
  occupied: 'Occupied units', renter_occupied: 'Renter-occupied units',
  per_1000_occupied: 'HPD per 1,000 occupied units', per_1000_renter: 'HPD per 1,000 renter-occupied units',
  acs_pct: 'ACS share', context_pct: 'CDTA share', residual: 'Observed minus fitted', residual_rank: 'Residual rank',
  raw_pearson: 'Pearson · count', raw_spearman: 'Spearman · count',
  units_pearson: 'Pearson · per 1,000 units', units_spearman: 'Spearman · per 1,000 units',
};
function columnName(k: HousingMetric, p: HousingResult, zh: boolean) {
  const { t } = forChinese(zh);
  const metric = p.query.context_metric || p.query.associate;
  if (k === 'n' && p.query.context_metric) return t('HPD district');
  if (metric && (k === 'acs_pct' || k === 'context_pct')) return (k === 'context_pct' ? 'CDTA · ' : '') + t(acsShares[metric]);
  return t(labels[k]);
}
const classes: Record<string, string> = {
  A: 'Non-hazardous', B: 'Hazardous', C: 'Immediately hazardous', I: 'Information order',
};
const conditions: Record<string, string> = {
  heat: 'Heat', hot_water: 'Hot water', heat_hot_water: 'Heat & hot water', mold: 'Mold', leaks: 'Leaks', plumbing: 'Plumbing', pests: 'Pests',
};
export const conditionLabel = (key: string, translate = t) => translate(Object.hasOwn(conditions, key) ? conditions[key] : key);
function housingNote(note: string, zh: boolean) {
  const { t } = forChinese(zh);
  if (!zh) return note;
  if (note.includes('Descriptive only. residual')) return '残差为观测值减去带截距的一元线性拟合值，各区权重相同，残差越大排名越靠前。仅作描述性比较。';
  if (note.includes('Exposure proxy only')) return '以选定的 ACS 住房数量为基数换算每千套违规数，分子包含所有符合条件的违规记录，未按产权或租赁情况筛选。';
  if (note.startsWith('ACS 2020–2024 whole-tract')) return '按对应关系配对 CDTA 和 HPD 辖区，两者边界存在差异。仅供背景比较。';
  if (note.startsWith('No correlation:')) return '有效配对不足三个或两项指标中至少一项无变化，未计算相关性。';
  if (/^(?:context|acs|pre_1960)_pct: ACS /.test(note)) return 'ACS 占比 · ' + t(note.split(': ACS ')[1].split(', % of')[0]) + ' · ' + note.slice(note.lastIndexOf('('));
  const orders = note.match(/^Union of selected dictionary orders \(no double counting\): (.+)\. Official categories: (.+)$/);
  if (orders) return t('Order codes (combined without duplicates): {codes}. Official categories: {categories}', {
    codes: orders[1].split('; ').map(group => group.replace(/^\w+/, k => conditionLabel(k, t))).join('; '),
    categories: orders[2].split(', ').map(name => t(name)).join(', '),
  });
  return researchText(sourceNote(note, 'zh-CN'), 'zh-CN');
}
const groupNames: Record<string, string> = {
  borough: 'Borough', district: 'HPD district', class: 'Class', month: 'Issue month', status: 'Status at collection',
  detail: 'Detailed status at collection', notice: 'Notice type', category: 'Official category', order: 'Order number',
};
function rowName(r: HousingRow, p: HousingResult, zh: boolean) {
  const { t } = forChinese(zh);
  if (r.label === 'Across boroughs' || r.label === 'Across districts') return t(r.label);
  if (r.context_label && r.district) {
    const site = r.context_label.replace(/^[A-Z]{2}\d{2} (.+) \(CD .+\)$/, '$1');
    return districtName(String(r.district), zh) + ' · ' + site;
  }
  const place = r.district ? districtName(String(r.district), zh) : r.borough && boroughName(r.borough, zh);
  let group = r.group;
  if (group && p.query.group_by.includes('class') && Object.hasOwn(classes, group)) group += ` · ${t(classes[group])}`;
  else if (group) group = t(group);
  return [place, group].filter(Boolean).join(' · ') || r.label;
}
export function housingScope(p: HousingResult, zh: boolean) {
  const { t, categoryLabel } = forChinese(zh);
  const q = p.query;
  const areas = q.districts.length ? q.districts.map(d => districtName(String(d), zh)) : q.boroughs.map(b => boroughName(b, zh));
  const status = q.status && `${t('At collection')}: ${t(q.status)}`;
  return [areas.join(' + ') || 'NYC', q.group_by.map(g => t(groupNames[g])).join(' / '),
    `${t('Notice sent')} ${q.start} – ${q.end_inclusive}`, q.notice && t(q.notice), status,
    q.classes.length && `${t('Class')} ${q.classes.join(' + ')}`, q.categories.map(c => t(c)).join(' + '),
    q.conditions.length && `${t('Order group')}: ${q.conditions.map(k => conditionLabel(k, t)).join(' + ')}`,
    q.orders.length && `${t('Order number')} ${q.orders.join(' + ')}`,
    q.compare_311.length && `311: ${q.compare_311.map(categoryLabel).join(' + ')}`,
    q.request_agencies?.length && `${t('311 agencies')}: ${q.request_agencies.join(' + ')}`,
    q.top && t('Top {n}', { n: q.top })].filter(Boolean).join(' · ');
}
function display(m: HousingRow['metrics'], k: HousingMetric, peers?: (number | null)[]) {
  const n = m[k];
  return n == null ? '—' : (peers ? compact(n, peers) : exact(n)) + (k.endsWith('_pct') ? '%' : '');
}

export function HousingEvidence({ result: p, zh, cited = [] }: { result: HousingResult; zh: boolean; cited?: string[] }) {
  const { t } = forChinese(zh);
  const keys = housingMetrics.filter(k => p.rows.some(r => Object.hasOwn(r.metrics, k)));
  const title = t('Housing violations & methods');
  return <details className="hpd-details" style={chartInk('hpd')}><summary>{title} · HPD {p.id}</summary>
    <p>{housingScope(p, zh)}</p>
    {p.survey && <p>{t(p.survey === 'acs1_2025' ? 'ACS 2025 one-year estimates' : 'ACS 2020–2024 five-year estimates')} · SHA-256 {p.survey_sha256}</p>}
    <p>{t('Counts distinct violations by notice date, including reissues unless filtered. Status as collected, not a historical open inventory or proof of present conditions.')}</p>
    <p>{t('BuildingIDs are distinct within each row; do not add across rows. Building rates and affected shares use only matches to the active HPD Building inventory as collected, not all NYC buildings or a period-end census.')}</p>
    {p.rows.some(r => r.metrics.housing_units != null) && <p>{t('Per 1,000 = period count × 1,000 / matching ACS estimated total housing units or residents. Not annualized or a share of households.')}</p>}
    {(p.query.districts.length > 0 || p.query.group_by.includes('district')) && <p>{t('Districts from HPD building records are not reported 311 areas, ACS areas or landmark radii.')}</p>}
    <p>{t('— means unavailable.')}</p>
    {p.rows.length > 0 && <div className="ai-scroll" tabIndex={0}><table aria-label={`${title} ${p.id}`}><thead><tr>
      <th scope="col">{t('Scope')}</th>{keys.map(k => <th className="num" scope="col" key={k}>{columnName(k, p, zh)}</th>)}
    </tr></thead><tbody>{p.rows.map((r, i) => <tr key={r.label}>
      <td>{rowName(r, p, zh)}<br /><small>{p.id}.{i+1}</small></td>
      {keys.map(k => {
        const value = display(r.metrics, k);
        return <td className="num" key={k}>{cited.includes(`${p.id}.${i+1}.${k}`) ? <mark>{value}</mark> : value}</td>;
      })}
    </tr>)}</tbody></table></div>}
    {p.notes.map((note, i) => <p key={i}>{housingNote(note, zh)}</p>)}
    <p>NYC HPD · wvxf-dwi5 / kj4p-ruqc · {t('Observed')} {p.observed_at} · SHA-256 {p.edition_sha256}</p>
  </details>;
}

const measures = ['violations', 'per_1000_occupied', 'per_1000_renter', 'per_1000_units', 'per_1000_people', 'per_100_buildings', 'affected_pct', 'buildings', 'share_pct'] as const;
type Measure = typeof measures[number];
function preferred(q: HousingResult['query'], question: string): Measure {
  if (q.denominator) return rates[q.denominator];
  if (/每百栋|每\s*100\s*栋|per (?:100|hundred) buildings/i.test(question)) return 'per_100_buildings';
  if (/楼栋.*(?:占比|比例)|share of buildings/i.test(question)) return 'affected_pct';
  if (/每千人|人口(?:规模|数量)|per (?:1,?000|thousand) (?:residents|people)|per capita/i.test(question)) return 'per_1000_people';
  if (/每千套|每\s*1,?000\s*套|住房(?:规模|数量)|折算|normalize|per (?:1,?000|thousand) (?:homes|units|housing)/i.test(question)) return 'per_1000_units';
  return q.group_by.some(g => ['class', 'status', 'notice'].includes(g)) ? 'share_pct' : 'violations';
}

type Kind = 'table' | 'line' | 'scatter' | 'chart' | 'bar' | null;
type Display = { result: HousingResult; rows: HousingRow[]; zh: boolean };

function Comparison({ result, rows, zh, columns, extremes }: Display & { columns: HousingMetric[]; extremes: boolean }) {
  const { t, numberLabel } = forChinese(zh);
  const [page, setPage] = useState(0);
  const ordered = rows.filter(r => r.metrics.residual != null).sort((a,b) => b.metrics.residual! - a.metrics.residual!);
  const subset = extremes && ordered.length > 6;
  const list = subset ? [...ordered.slice(0, 3), ...ordered.slice(-3)] :
    result.query.context_metric ? [...rows].sort((a,b) => Math.abs(b.metrics.residual ?? 0) - Math.abs(a.metrics.residual ?? 0)) : rows;
  const keys = [...new Set(columns)].filter(k => list.some(r => r.metrics[k] != null));
  const size = 12;
  return <>
    {subset && <b>{t('Largest positive and negative residuals')}</b>}
    {!subset && result.query.context_metric && ordered.length > 0 && <b>{t('Largest deviations from the fitted rate first')}</b>}
    <div className="ai-scroll" tabIndex={0}><table>
      <thead><tr><th scope="col">{t('Area')}</th>
        {keys.map(k => <th className="num" scope="col" key={k}>{columnName(k, result, zh)}</th>)}
      </tr></thead>
      <tbody>{list.slice(page * size, (page + 1) * size).map(r => <tr key={r.label}>
        <th scope="row">{rowName(r, result, zh)}</th>
        {keys.map(k => <td key={k} className="num" title={display(r.metrics, k)}>
          {r.metrics[k] == null ? '—' : numberLabel(r.metrics[k]!, 2) + (k.endsWith('_pct') ? '%' : '')}
        </td>)}
      </tr>)}</tbody>
    </table></div>
    {list.length > size && <div className="ai-parts">
      <button type="button" disabled={!page} onClick={() => setPage(page - 1)}>{t('Previous')}</button>
      <span>{page + 1} / {Math.ceil(list.length / size)}</span>
      <button type="button" disabled={(page + 1) * size >= list.length} onClick={() => setPage(page + 1)}>{t('Next')}</button>
    </div>}
    {keys.includes('residual') && <small>{t('Residuals use the same units as the outcome. Positive values are above the fitted line.')}</small>}
  </>;
}

function DistrictScatter({ result, rows, zh }: Display) {
  const { t, numberLabel } = forChinese(zh);
  const fit = result.rows.at(-1)!.metrics;
  const x: HousingMetric = 'context_pct', y: HousingMetric = 'per_100_buildings';
  const points = rows.filter(r => r.metrics[x] != null && r.metrics[y] != null);
  const title = columnName(x, result, zh) + ' (%) × ' + columnName(y, result, zh);
  const top = Math.max(...points.map(r => r.metrics[y]!));
  if (!top || !points.length) return null;
  return <>
    <b>{title}</b>
    <svg viewBox="0 0 420 226" role="img" aria-label={title}>
      <path d="M56 16V196H396 M56 16H396" fill="none" stroke="var(--rule)" strokeWidth="1" />
      <text x="50" y="20" textAnchor="end">{numberLabel(top, 1)}</text>
      <text x="50" y="201" textAnchor="end">0</text>
      {[0, 25, 50, 75, 100].map(n => <text key={n} x={56 + n * 3.4} y="218" textAnchor="middle">{n}%</text>)}
      {points.map(r => <circle key={r.label} cx={56 + 3.4 * r.metrics[x]!} cy={196 - 180 * r.metrics[y]! / top}
        r="4.5" fill="var(--chart-ink)" opacity=".8" stroke="white"><title>{rowName(r, result, zh)} · {numberLabel(r.metrics[x]!)}%, {numberLabel(r.metrics[y]!)}</title></circle>)}
    </svg>
    <small>n={fit.n} · Pearson {numberLabel(fit.pearson!, 3)} · Spearman {numberLabel(fit.spearman!, 3)} · {t('Across districts')}</small>
  </>;
}

function Chart({ result: p, rows, zh, question, kind }: Display & { question: string; kind?: Kind }) {
  const { t } = forChinese(zh);
  const pair = axes(p.query);
  const fit = pair ? p.rows.at(-1) : null;
  const requested = preferred(p.query, question);
  const metric = pair?.y ?? (rows.some(r => r.metrics[requested] != null) ? requested : 'violations');
  const second = metric === 'violations' ? 'requests' : metric === 'per_1000_units' ? 'requests_per_1000_units' :
    metric === 'per_1000_people' ? 'requests_per_1000_people' : null;
  const series: HousingMetric[] = [metric];
  if (second && rows.some(r => r.metrics[second] != null)) series.push(second);
  if (kind === 'table' || (p.query.context_metric && kind !== 'scatter' && kind !== 'bar')) {
    const columns: HousingMetric[] = pair ? [pair.x, 'violations', 'per_1000_units', pair.y, 'residual'] : ['violations', ...series];
    return <Comparison result={p} rows={rows} zh={zh} columns={columns} extremes={kind !== 'table'} />;
  }
  if (pair && fit?.metrics.pearson != null && kind !== 'bar') {
    if (p.query.context_metric) return <DistrictScatter result={p} rows={rows} zh={zh} />;
    return <BoroughScatter source="hpd" data={rows} {...pair} stats={fit.metrics} zh={zh}
      title={columnName(pair.x, p, zh) + (pair.x.endsWith('_pct') ? ' (%)' : '') + ' × ' + columnName(pair.y, p, zh)} />;
  }
  const compactMonths = p.query.group_by.join() === 'month' && series.length === 1;
  const peers = series.flatMap(k => rows.map(r => r.metrics[k]));
  const maximum = metric.endsWith('_pct') ? 100 : Math.max(0, ...peers.map(n => n ?? 0));
  return <>
    <div className="ai-parts">{series.map(k => <span key={k}><i className={k.startsWith('requests') ? 'hpd-request' : ''} />{columnName(k, p, zh)}</span>)}</div>
    {kind === 'line' && compactMonths && peers.every(n => n != null) ? <svg viewBox="0 0 420 202" role="img" aria-label={columnName(metric, p, zh)}>
      <path d="M58 16V172H392" stroke="var(--rule)" fill="none" />
      <text x="52" y="22" textAnchor="end">{compact(maximum)}</text><text x="52" y="178" textAnchor="end">0</text>
      <text x="58" y="194">{rows[0].group}</text><text x="392" y="194" textAnchor="end">{rows.at(-1)?.group}</text>
      <polyline fill="none" stroke="var(--chart-ink)" strokeWidth={2.5}
        points={peers.map((v,i) => [58 + i*334/(rows.length-1), 172 - 156*v!/(maximum || 1)].join(',')).join(' ')} />
      {peers.map((v,i) => <circle key={i} cx={58 + i*334/(rows.length-1)} cy={172 - 156*v!/(maximum || 1)} r={3}
        fill="var(--chart-ink)"><title>{rows[i].group} · {compact(v)}</title></circle>)}
    </svg> : <div className={compactMonths ? 'hpd-bars hpd-months' : 'hpd-bars'} tabIndex={0}>{rows.map(r => <div key={r.label}>
      <span>{compactMonths && r.group ? r.group : rowName(r, p, zh)}</span>
      {series.map(k => {
        const v = r.metrics[k];
        return <div key={k} title={columnName(k, p, zh) + ' · ' + display(r.metrics, k)}>
          <i className={k.startsWith('requests') ? 'hpd-request' : ''} style={{ width: (maximum && v != null ? 100 * v / maximum : 0) + '%' }} />
          <b aria-label={columnName(k, p, zh) + ' · ' + display(r.metrics, k)}>{display(r.metrics, k, peers)}</b>
        </div>;
      })}
    </div>)}</div>}
    {series.length === 2 && <small>{t('Area and period comparisons, not matched cases.')}</small>}
    {['affected_pct', 'per_100_buildings'].includes(metric) && <small>{t('Matches to the active HPD inventory as collected, not historical stock.')}</small>}
  </>;
}

export function HousingViews({ results, primary, zh, question, artifact_kind }: {
  results: HousingResult[]; primary: string[]; zh: boolean; question: string; artifact_kind?: Kind;
}) {
  const { t } = forChinese(zh);
  const p = primary.map(id => results.find(r => r.id === id)).find(Boolean);
  if (!p) return null;
  const rows = p.rows.filter(r => !r.label.startsWith('Across '));
  if (!rows.length || (rows.length === 1 && artifact_kind !== 'table')) return null;
  const ink = { ...chartInk('hpd'), '--request-ink': toneFor('311') };
  return <figure key={p.id} className="ai-figure hpd-figure" style={ink}>
    <figcaption>{housingScope(p, zh)}{p.survey && <span>{t(p.survey === 'acs1_2025' ? 'ACS 2025 one-year estimates' : 'ACS 2020–2024 five-year estimates')}</span>}</figcaption>
    <Chart result={p} rows={rows} question={question} zh={zh} kind={artifact_kind} />
    {p.query.context_metric && <small>{t('CDTA context and HPD districts have different boundaries.')}</small>}
    {p.query.denominator === 'renter_occupied' && <small>{t('The numerator includes violations across all tenures.')}</small>}
  </figure>;
}
