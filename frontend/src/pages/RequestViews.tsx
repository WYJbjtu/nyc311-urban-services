import { useLabels } from '../i18n';
import type { Evidence, Reply } from '../api/assistant';
import { boroughName, chartInk, districtName, Graphic, Grid, scope } from './AnalyticalViews';
import { compact, exact } from './numbers';

// Some replies select E IDs without chart instructions. Align equivalent local
// series only, using the full pre-ranking base, never a sum of displayed rows.
function CategoryShares({ tables, places, zh }: { tables: Evidence[]; places?: Record<string, string>; zh: boolean }) {
  const { t, categoryLabel } = useLabels();
  const first = tables[0]?.query;
  if (!first || tables.length > 5) return null;
  const columns = new Map<string, Map<string, number>>();
  const labels = new Set<string>();
  let selection: string | undefined;
  for (const e of tables) {
    const q = e.query, base = e.rows[0]?.base;
    if (!q || q.baseline || q.closure || q.group_by.join() !== 'category' || (q.categories.length && !q.all_categories_base) ||
      e.coverage !== 'complete' || !Number.isSafeInteger(base) || !base || e.total == null || e.total > base ||
      q.districts.length > 1 || q.boroughs.length > 1 || (!q.categories.length && base !== e.total) ||
      e.rows.some(r => r.base !== base || r.share == null || Math.abs(100 * r.count! / base - r.share) > .005001) ||
      e.rows.reduce((n, r) => n + r.count!, 0) > e.total) return null;
    const key = JSON.stringify([e.edition, q.start, q.end_inclusive, q.districts.length, q.all_categories_base,
      ...[q.categories, q.exclude, q.agencies].map(a => [...a].sort())]);
    if (selection && selection !== key) return null;
    selection = key;
    const area = q.districts.length ? String(q.districts[0]) : q.boroughs[0] ?? 'NYC';
    if (columns.has(area)) return null;
    const cells = new Map<string, number>();
    for (const row of e.rows) {
      const label = row.labels[0];
      if (cells.has(label)) return null;
      cells.set(label, 100 * row.count! / base);
      labels.add(label);
    }
    columns.set(area, cells);
  }
  if (labels.size * columns.size < 2 || labels.size > 12) return null;
  const missing = [...columns.values()].some(c => c.size !== labels.size);
  // A subtotal covers the full filter before top N, not just the visible cells.
  const combined = first.all_categories_base && first.categories.length > 1
    ? tables.map(t => 100 * t.total! / t.rows[0].base!) : [];
  return <figure className="ai-figure ai-comparison" style={chartInk('311')}><figcaption>
    <b>{t('Share of local 311 requests')}</b>
    <span>{first.start} – {first.end_inclusive}{tables.some(e => e.truncated) && ` · ${t('Top categories only')}`}</span>
    {!!first.agencies.length && <span>{first.agencies.join(' + ')}</span>}
    {!!first.exclude.length && <span>{t('Excluding')} {first.exclude.map(categoryLabel).join(', ')}</span>}
  </figcaption>
    <div className="ai-scroll" tabIndex={0}><table><thead><tr><th>{t('Category')}</th>
      {[...columns.keys()].map((area, i) => <th key={area} scope="col" className="num">
        {places?.[tables[i].id] && <>{places[tables[i].id]}<br /></>}
        {first.districts.length ? districtName(area, zh) : boroughName(area, zh)}</th>)}</tr></thead>
      <tbody>{!!combined.length && <tr className="ai-subtotal">
        <td>{t('All {n} selected categories', { n: first.categories.length })}</td>
        {combined.map((value, i) => <td key={i} className="num" title={`${exact(value)}%`}>{compact(value, combined)}%</td>)}
      </tr>}
      {[...labels].map(label => {
        const values = [...columns.values()].map(c => c.get(label) ?? null);
        return <tr key={label}><td title={label}>{categoryLabel(label)}</td>
          {values.map((v, i) => <td className="num" key={i} title={v == null ? undefined : `${exact(v)}%`}>
            {v == null ? '—' : `${compact(v, values)}%`}</td>)}
        </tr>;
      })}</tbody>
    </table></div>
    {missing && <small>{t('— means not listed, not zero.')}</small>}
  </figure>;
}

// Compare only complete aligned periods with matching filters. Missing or
// top-cut category rows retain an explicit missing marker, never a zero.
function periods(a: Evidence, b: Evidence) {
  const x = a.query, y = b.query;
  if (!x || !y || a.edition !== b.edition || a.dataset !== b.dataset || x.baseline || y.baseline ||
    x.start.slice(0,4) !== x.end_inclusive.slice(0,4) || y.start.slice(0,4) !== y.end_inclusive.slice(0,4) ||
    x.start >= y.start || x.end_inclusive >= y.start || a.coverage !== 'complete' || b.coverage !== 'complete' ||
    x.start.slice(4) !== y.start.slice(4) || x.end_inclusive.slice(4) !== y.end_inclusive.slice(4) ||
    !['month', 'quarter', 'category', 'borough', 'borough,category'].includes(x.group_by.join())) return false;
  const signature = (q: NonNullable<Evidence['query']>) => JSON.stringify([q.group_by, q.boroughs, q.districts,
    q.agencies, q.categories, q.exclude, q.closure, q.all_categories_base, q.top]);
  return signature(x) === signature(y) && (x.group_by.at(-1) === 'category' || (!a.truncated && !b.truncated));
}

function Paired({ a, b, zh }: { a: Evidence; b: Evidence; zh: boolean }) {
  const { t, categoryLabel } = useLabels();
  const x = a.query!, y = b.query!;
  const temporal = ['month','quarter'].includes(x.group_by[0]);
  const key = (s: string) => temporal ? s.slice(4) : s;
  const categories = x.group_by.at(-1) === 'category';
  const regional = x.group_by.length === 2;
  function measurements(e: Evidence) {
    const entries = new Map<string, number | null>();
    for (const row of e.rows) {
      // The full prefix base was calculated before top-N, never sum visible leaders.
      entries.set(regional ? row.labels[0] : key(row.labels[0]), regional ? row.base : row.count);
    }
    return entries;
  }
  const prior = measurements(a), current = measurements(b);
  const cells = [...new Set([...current.keys(), ...prior.keys()])].map(k => ({
    name: temporal ? y.start.slice(0,4) + k : k,
    left: prior.get(k), right: current.get(k),
  }));
  return <figure className="ai-figure"><figcaption><b>{t('Change in requests')}</b>
    <span>{x.boroughs.map(s=>boroughName(s,zh)).join(' · ') || 'NYC'}{x.categories.length > 0 && ' · ' + x.categories.map(categoryLabel).join(' · ')}</span></figcaption>
    {categories && !regional && (a.truncated || b.truncated || cells.some(r => r.left == null || r.right == null)) &&
      <small>{t('— means not listed, not zero.')}</small>}
    <div className="ai-scroll"><table><thead><tr><th>{t(x.group_by[0])}</th><th>{x.start} – {x.end_inclusive}</th>
      <th>{y.start} – {y.end_inclusive}</th><th>{t('Difference')}</th></tr></thead>
      <tbody>{cells.map(r=><tr key={r.name}><td>{x.group_by[0]==='category'?categoryLabel(r.name):x.group_by[0]==='borough'?boroughName(r.name,zh):x.group_by[0]==='quarter'?'Q'+Math.ceil(Number(r.name.slice(5,7))/3):r.name.slice(5,7)}</td>
        <td>{exact(r.left)}</td><td>{exact(r.right)}</td><td>{r.right == null || r.left == null ? "—" : exact(r.right - r.left)}</td></tr>)}</tbody></table></div></figure>;
}

function RegionalChange({ table, zh }: { table: Evidence; zh: boolean }) {
  const { t, categoryLabel } = useLabels();
  const grouped = new Map<string, typeof table.rows>();
  for (const r of table.rows) {
    const area = r.labels[0];
    if (!grouped.has(area)) grouped.set(area, []);
    grouped.get(area)!.push(r);
  }
  return <figure className="ai-figure"><figcaption><b>{t('Change in requests')}</b>
    <span>{table.query!.baseline!.start} – {table.query!.baseline!.end_inclusive} → {table.query!.start} – {table.query!.end_inclusive}</span></figcaption>
    <div className="ai-scroll"><table><thead><tr><th>{t('Borough')}</th><th>{t('Previous period')}</th>
      <th>{t('Selected period')}</th><th>{t('Net change')}</th><th>{t('Largest opposing change shown')}</th></tr></thead>
      <tbody>{[...grouped].map(([area, rows])=>{
        const r=rows[0], other=rows.filter(v=>v.delta! * r.net! < 0).sort((a,b)=>Math.abs(b.delta!)-Math.abs(a.delta!))[0];
        return <tr key={area}><td>{boroughName(area,zh)}</td><td>{exact(r.before_base)}</td><td>{exact(r.base)}</td>
          <td>{exact(r.net)}</td><td>{other ? categoryLabel(other.labels[1])+' '+exact(other.delta) : '—'}</td></tr>;
      })}</tbody></table></div></figure>;
}

export function RequestViews({ reply, primary, zh, question = '' }: { question?: string; reply: Reply; primary: string[]; zh: boolean }) {
  const tables = reply.evidence.filter(e => primary.includes(e.id));
  const selection = tables;
  const views = reply.views.filter(v => primary.includes(v.source));
  const regional = selection.find(e => e.query?.baseline && e.query.group_by.join() === 'borough,category' &&
    !e.query.categories.length && !e.query.exclude.length && !e.query.agencies.length && e.rows.length);
  const [a,b] = [...selection].sort((a,b)=>(a.query?.start ?? '').localeCompare(b.query?.start ?? ''));
  const explicit = /折线|柱状|线图|图和表|chart|plot|graph/i.test(question);
  const paired = !explicit && selection.length===2 && periods(a,b) && views.every(v=>v.metric==='count') &&
    a.rows.length>0 && b.rows.length>0 && !a.query?.districts.length && !a.query?.all_categories_base && !a.query?.closure &&
    !a.query?.agencies.length && !a.query?.exclude.length && (a.query!.group_by.at(-1)==='category' ?
      !a.query?.categories.length && a.rows.some(r=>b.rows.some(s=>s.labels[0]===r.labels[0])) :
      a.rows.length === b.rows.length && (['month','quarter'].includes(a.query!.group_by[0]) ?
      a.rows.every((r,i)=>r.labels[0].slice(4)===b.rows[i].labels[0].slice(4)) :
      a.rows.every(r=>b.rows.some(s=>s.labels[0]===r.labels[0]))));
  if (!views.length && reply.artifact_kind === 'table' && !paired &&
      !tables.every(e => e.query?.group_by.join() === 'category')) {
    return tables.map(e => <figure className="ai-figure" key={e.id} style={chartInk('311')}>
      <figcaption>{scope(e, true, zh)}</figcaption><Grid e={e} metric="count" zh={zh} />
    </figure>);
  }
  const draw = (v: Reply['views'][number], i: number) => <Graphic key={i} view={v} zh={zh} e={reply.evidence.find(e => e.id === v.source)!} />;
  return <>
    {paired ? <Paired a={a} b={b} zh={zh} /> : regional && !explicit && views.every(v=>v.source===regional.id && v.metric==='count') && !/完整|全部|每个类别|full|all categories/i.test(question) ? <RegionalChange table={regional} zh={zh} /> :
      views.length ? views.map(draw) : <CategoryShares tables={tables} places={reply.place_names} zh={zh} />}
  </>;
}
