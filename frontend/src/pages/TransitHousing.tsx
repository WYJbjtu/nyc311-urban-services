import { useCallback, useState } from 'react';
import { RESEARCH_DAYS, windowFor, type DayRange } from '../analysis/dates';
import type { QuickSetup } from '../analysis/candidateAreas';
import { extent, nameOf, reconciled } from '../analysis/research';
import { boroughs, lastDay } from '../analysis/scope';
import { format, groupRows, useApi } from '../api/atlas';
import { getJson } from '../api/client';
import { decodeLayer, type MapRow } from '../api/mapLayers';
import { catalogue, projection, type Dataset } from '../api/research';
import type { CommuteRow } from '../api/transit';
import { useQuery } from '../api/useQuery';
import { CommuteContext } from '../components/CommuteContext';
import { SelectField } from '../components/Filters';
import { QueryResult } from '../components/QueryResult';
import { Table } from '../components/Report';
import { numberLabel, publicName, t } from '../i18n';

// Monetary inputs and derived results stay in this browser. Keep preferences
// alive while comparing a different destination; never put them in the URL.
export function useHousingPreferences(setup: QuickSetup | null = null) {
  const c = setup?.criteria;
  const [unit, setUnit] = useState(c ? c.people > 1 ? 'split' : String(c.bedrooms[0] ?? '') : '0');
  const [size, setSize] = useState(String(c?.bedrooms[0] ?? 2));
  const [budget, setBudget] = useState(String(c?.rent ? c.budget ?? '' : ''));
  const [roommates, setRoommates] = useState(String(Math.max(1, (c?.people ?? 2) - 1)));
  const [basis, setBasis] = useState<string>(c?.budget_basis ?? 'person');
  const [heat, setHeat] = useState(!!c?.heat);
  const [quiet, setQuiet] = useState(!!c?.noise);
  const [maintenance, setMaintenance] = useState(!!c?.maintenance);
  const [order, setOrder] = useState<string>(c?.order ?? 'time');
  const [expanded, setExpanded] = useState(!!(c?.rent || c?.heat || c?.noise || c?.maintenance));
  return { setup, unit, setUnit, size, setSize, budget, setBudget, roommates, setRoommates, basis, setBasis,
    heat, setHeat, quiet, setQuiet, maintenance, setMaintenance, order, setOrder, expanded, setExpanded };
}
type Preferences = ReturnType<typeof useHousingPreferences>;
type HousingProps = { rows: CommuteRow[]; prefs: Preferences; plan: (row: CommuteRow) => string };
const districts = (rows: CommuteRow[]) => [...new Set(rows.map(r => r.origin.borough?.toUpperCase())
  .filter((b): b is string => boroughs.some(name => b === name.toUpperCase())))];
const mapRows = async (params: Record<string, string>, signal: AbortSignal) =>
  (await getJson('/api/v1/research/map', signal, decodeLayer, new URLSearchParams(params))).rows;

async function rents(month: string, bedrooms: string, areas: string[], signal: AbortSignal) {
  const series = { metric: 'asking', month, ...(bedrooms && { bedrooms }) };
  const broad = await mapRows({ ...series, level: 'borough' }, signal);
  const local: MapRow[] = [];
  for (const borough of areas) local.push(...await mapRows({ ...series, level: 'provider', borough }, signal));
  return { broad, local };
}
// A split DCP area can share one provider label. Ambiguous labels never
// qualify; take neither an average nor an arbitrary first market.
export function marketContext(r: CommuteRow, local: MapRow[], broad: MapRow[]) {
  const borough = r.origin.borough?.toUpperCase();
  // Explicit origins can be names of stations, not sampled residential areas.
  const anchor = r.origin as CommuteRow['origin'] & { area?: string };
  const region = anchor.area ?? (r.area === r.origin.name ? '' : r.area);
  const area = region.replace(/ \((North|South|East|West|Central)\)/g, '').toLowerCase();
  const candidates = local.filter(m => m.borough === borough && m.name.toLowerCase() === area);
  if (candidates.length === 1 && !candidates[0].partial) return { row: candidates[0], label: 'Same-name market' };
  return { row: broad.find(m => m.code === borough), label: 'Borough only' };
}
function reportingYear(datasets: Dataset[], metric: 'requests' | 'violations', setup: QuickSetup | null) {
  const span = extent(metric, datasets);
  if (!span?.complete) return null;
  if (setup?.start && setup.end) {
    const range = { from: setup.start, through: setup.end };
    return reconciled(range, span) ? range : null;
  }
  const start = new Date(`${span.complete.slice(0, 7)}-01T00:00:00Z`);
  start.setUTCMonth(start.getUTCMonth() - 11);
  const range = { from: start.toISOString().slice(0, 10), through: span.complete };
  return reconciled(range, span) ? range : null;
}
async function noise(range: DayRange, areas: string[], signal: AbortSignal) {
  const values = new Map<number, { reports: number; total: number }>();
  const dates = windowFor(range, undefined, RESEARCH_DAYS)!;
  for (const borough of areas) {
    const counts = (category?: string) => getJson('/api/v1/atlas/groups/areas', signal, groupRows,
      new URLSearchParams({ ...dates, borough, ...(category ? { category_label: category } : {}) }));
    const all = await counts();
    const residential = await counts('Noise - Residential');
    for (const row of all) {
      if (!row.district || !row.count) continue;
      const reports = residential.find(r => r.district === row.district)?.count ?? 0;
      values.set(row.district, { reports, total: row.count });
    }
  }
  return values;
}
const printPeriod = (range: DayRange | null) => range ? `${range.from} – ${range.through}` : t('not available');

// These figures describe whole boroughs. Do not attribute them to a building,
// use survey rents to fill missing asking prices or rank by the weather.
function BoroughContext({ rows, datasets }: { rows: CommuteRow[]; datasets: Dataset[] }) {
  const query = useQuery(useCallback(async (signal: AbortSignal) => {
    const weather = extent('temperature', datasets);
    const end = weather?.complete;
    const year = Number(end?.slice(0, 4)) - Number(end?.slice(5, 7) === '01');
    const winter = end ? { from: `${year - 1}-12-01`, through: lastDay(`${year}-02-01`) } : null;
    const [survey, climate] = await Promise.all([
      datasets.some(d => d.id === 'acs1' && d.available !== false) ?
        mapRows({ metric: 'acs_rent', level: 'borough', vintage: 'acs1_2025' }, signal).catch(() => null) : null,
      weather && winter && reconciled(winter, weather) ? getJson('/api/v1/research/metrics', signal, projection,
        new URLSearchParams({ metric: 'temperature', start: winter.from, end: winter.through, grain: 'borough' }))
        .catch(() => null) : null,
    ]);
    return { survey, climate, winter };
  }, [datasets]));
  return <QueryResult query={query}>{({ survey, climate, winter }) => <>
    <Table caption={t('Borough context · not individual homes')} columns={[
      { title: t('Borough') }, { title: t('ACS 2025 · gross rent / mo'), num: true }, { title: t('Winter mean °C'), num: true },
    ]} rows={districts(rows).map(area => {
      const rent = survey?.find(r => r.code === area && !r.partial);
      const temp = climate?.rows.find(r => r.area === area && r.series === 'temperature' && !r.partial);
      return [t(nameOf(area)), rent?.value == null ? '—' : `$${format(rent.value)}${rent.moe == null ? '' : ` ± $${format(rent.moe)}`}`,
        temp?.value == null ? '—' : format(temp.value)];
    })} />
    <p className="research-coverage">{t('ACS one-year median including applicable utilities, with 90% margins where available. Not asking rent.')}</p>
    <p className="research-coverage">NOAA nClimGrid · {climate ? printPeriod(winter) : '—'} · {t('County estimates, not indoor conditions. Missing or incomplete figures are omitted.')}</p>
  </>}</QueryResult>;
}

type ContextRow = {
  commute: CommuteRow; row?: MapRow; label: string; price: number | null; gap: number | null;
  rate?: number | null; allRate?: number | null; count?: { reports: number; total: number };
};
function Shortlist({ data, prefs, plan }: Omit<HousingProps, 'rows'> & { data: ContextRow[] }) {
  const { order, setOrder, heat, quiet, maintenance } = prefs;
  const by = (order === 'heat' && !heat) || (order === 'noise' && !quiet) || (order === 'maintenance' && !maintenance) ? 'time' : order;
  const value = (item: ContextRow) => {
    if (by === 'heat') return item.rate;
    if (by === 'maintenance') return item.allRate;
    if (by === 'noise') return item.count ? 100 * item.count.reports / item.count.total : null;
    if (by === 'transfers') return item.commute.transfers;
    if (by === 'budget') return item.price;
    return item.commute.median;
  };
  const eligible = data.filter(d => d.commute.within && d.label === 'Same-name market'
    && d.gap != null && d.gap <= 0);
  eligible.sort((a, b) => (value(a) ?? Infinity) - (value(b) ?? Infinity) || a.commute.median! - b.commute.median! || a.price! - b.price!);
  const nearest = eligible.length ? null : data.filter(d => d.commute.within && d.gap != null).sort((a, b) => a.gap! - b.gap!)[0];
  const picks = eligible.slice(0, 3);
  const [inspect, setInspect] = useState(false);
  return <section className="transit-shortlist" aria-label={t('Local shortlist')}>
    <div className="research-controls"><SelectField name={t('Prioritize within budget & commute limit')} value={by} onChange={setOrder}>
      <option value="time">{t('Shorter median commute')}</option><option value="transfers">{t('Fewer transfers')}</option>
      <option value="budget">{t('Lower rent')}</option>
      {quiet && <option value="noise">{t('Lower district noise share')}</option>}
      {heat && <option value="heat">{t('Fewer district heat notices per 100 buildings')}</option>}
      {maintenance && <option value="maintenance">{t('Fewer district violations per 100 buildings')}</option>}
    </SelectField></div>
    {eligible.length ? <>
      <p><strong>{t('Start with these anchors')}</strong> · {t(eligible.length === 1 ? '1 match with published figures' : '{n} matches with published figures', { n: eligible.length })}</p>
      <ol>{picks.map(({ commute: c, price, rate, allRate, count }, i) => <li key={i}>
        <b>{publicName(c.area || c.origin.name)}</b> · <a href={plan(c)} target="_blank" rel="noreferrer">{publicName(c.origin.name)} ↗</a> · {t('${price}/mo · {time} min median · {transfers} transfers max',
          { price: numberLabel(price!), time: format(c.median!), transfers: c.transfers ?? '—' })}
        {prefs.unit === 'split' && <> · {t('Per person / mo')}</>}
        {quiet && <span> · {t('District noise share: {share}', { share: count ? `${format(100 * count.reports / count.total)}%` : '—' })}</span>}
        {heat && <span> · {t('HPD heat / 100 buildings')}: {rate == null ? '—' : format(rate)}</span>}
        {maintenance && <span> · {t('All HPD / 100 buildings')}: {allRate == null ? '—' : format(allRate)}</span>}
      </li>)}</ol>
      <details onToggle={e => setInspect(e.currentTarget.open)}>
        <summary>{t('Compare service on the shortlisted routes')}</summary>
        {inspect && <CommuteContext rows={picks.map(p => p.commute)} />}
      </details>
    </> : <p>{t('No same-name benchmark met both limits.')}
      {nearest && <> {t('Closest published option under the commute limit:')} <a href={plan(nearest.commute)} target="_blank" rel="noreferrer">{publicName(nearest.commute.area)}</a>
        {' · '}{t('${amount} over', { amount: numberLabel(nearest.gap!) })}</>}</p>}
    {eligible.some(row => value(row) == null) && <p>{t('Missing preferences sort last, not out.')}</p>}
    <p className="research-coverage">{t('Same-name markets only, all three trips within the limit. Ties favor shorter median commutes, then lower cost. Check the actual walk, street noise and heating history before signing.')}</p>
  </section>;
}
function LocalTable({ rows, prefs, plan, datasets }: HousingProps & { datasets: Dataset[] }) {
  const { setup, unit, setUnit, size, setSize, budget, setBudget, roommates, setRoommates, basis, setBasis, heat, setHeat, quiet, setQuiet } = prefs;
  const { maintenance, setMaintenance } = prefs;
  const people = unit === 'split' ? Number(roommates) + 1 : 1;
  const sharedBudget = unit === 'split' && basis === 'person';
  const [regional, showRegion] = useState(false);
  const month = setup?.criteria.month ?? extent('asking', datasets)?.complete?.slice(0, 7);
  const bedrooms = unit === 'split' ? size : unit;
  const sizes = <><option value="0">{t('Studio')}</option><option value="1">{t('1 bedroom')}</option>
    <option value="2">{t('2 bedrooms')}</option>{Number(bedrooms) > 2 && <option value={bedrooms}>{t('{n} BR', { n: bedrooms })}</option>}</>;
  const marketQuery = useQuery(useCallback(async (signal: AbortSignal) => {
    const areas = districts(rows);
    return month && Number(bedrooms) <= 2 && areas.length ? rents(month, bedrooms, areas, signal).catch(() => null) : null;
  }, [rows, month, bedrooms]));
  const query = useQuery(useCallback(async (signal: AbortSignal) => {
    const notices = reportingYear(datasets, 'violations', setup);
    const reports = reportingYear(datasets, 'requests', setup);
    const violations = (category?: string) => notices ? mapRows({ metric: 'per_100_buildings', level: 'district',
      start: notices.from, end: notices.through, ...(category && { category }) }, signal).catch(() => null) : null;
    const [hpd, all, requests] = await Promise.all([
      heat ? violations('HEAT AND HOT WATER') : null, maintenance ? violations() : null,
      quiet && reports ? noise(reports, districts(rows), signal).catch(() => null) : null,
    ]);
    return { notices, reports, hpd, all, requests };
  }, [rows, datasets, heat, maintenance, quiet, setup]));
  return <>
    <div className="research-controls">
      <SelectField name={t('Housing plan')} value={unit} onChange={setUnit}>
        {sizes}<option value="split">{t('Share with roommates')}</option><option value="">{t('All sizes')}</option>
      </SelectField>
      {unit === 'split' && <>
        <SelectField name={t('Shared home')} value={size} onChange={setSize}>{sizes}</SelectField>
        <SelectField name={t('Roommates besides you')} value={roommates} onChange={setRoommates}>
          {Array.from({ length: 99 }, (_, i) => <option key={i} value={i + 1}>{i + 1}</option>)}
        </SelectField>
        <SelectField name={t('Budget applies to')} value={basis} onChange={setBasis}>
          <option value="person">{t('Per person / mo')}</option><option value="household">{t('Household / mo')}</option>
        </SelectField>
      </>}
      <label>{t(sharedBudget ? 'Monthly share budget ($)' : 'Monthly rent budget ($)')}
        <input type="number" min={1} placeholder={t('Optional')} value={budget} onChange={e => setBudget(e.target.value)} /></label>
    </div>
    <div className="transit-checks">
      <label><input type="checkbox" checked={heat} onChange={e => setHeat(e.target.checked)} />{t('HPD heat & hot water')}</label>
      <label><input type="checkbox" checked={maintenance} onChange={e => setMaintenance(e.target.checked)} />{t('All HPD violations')}</label>
      <label><input type="checkbox" checked={quiet} onChange={e => setQuiet(e.target.checked)} />{t('311 residential noise')}</label>
    </div>
    <QueryResult query={marketQuery}>{market => <QueryResult query={query}>{({ notices, reports, hpd, all, requests }) => {
      const data: ContextRow[] = rows.map(commute => {
        const { row, label } = marketContext(commute, market?.local ?? [], market?.broad ?? []);
        const price = row?.value == null ? null : row.value / people;
        const cost = sharedBudget ? price : row?.value;
        const gap = label === 'Same-name market' && cost != null && Number(budget) > 0 && Number.isFinite(Number(budget)) ? cost - Number(budget) : null;
        const district = commute.origin.district;
        const match = (m: MapRow) => !m.partial && m.code === String(district) && m.borough === commute.origin.borough?.toUpperCase();
        const count = district ? requests?.get(district) : undefined;
        return { commute, row, label, price, gap, rate: hpd?.find(match)?.value, allRate: all?.find(match)?.value, count };
      });
      return <div className="research-values">
      <p className="research-coverage">StreetEasy · Data Provided by Zillow Group · {month || t('no verified month')} · {t('Local display only.')}</p>
      {!market && <p role="status">{t('No verified asking rents for this comparison.')}</p>}
      {((heat && !hpd) || (maintenance && !all)) && <p role="status">{t('HPD coverage unavailable.')}</p>}
      {quiet && !requests && <p role="status">{t('311 coverage unavailable.')}</p>}
      {market && Number(budget) > 0 && (setup?.criteria.soft_budget || setup?.criteria.soft_commute ?
        <p>{t('Targets remain flexible. Compare the gaps in the table; no hard-limit shortlist is applied.')}</p> :
        <Shortlist {...{ data, prefs, plan }} />)}
      <details className="transit-options" onToggle={e => showRegion(e.currentTarget.open)}>
        <summary>{t('Borough context · survey rents and winter temperatures')}</summary>
        {regional && <BoroughContext {...{ rows, datasets }} />}
      </details>
      <Table caption={t('Scheduled commute and housing context')} columns={[
        { title: t('Area / anchor') }, { title: t('Median min'), num: true }, { title: t('Market context') },
        { title: t(unit === 'split' ? 'Monthly rent / person' : 'Median asking'), num: true },
        ...(heat ? [{ title: t('HPD heat / 100 buildings'), num: true }] : []),
        ...(maintenance ? [{ title: t('All HPD / 100 buildings'), num: true }] : []),
        ...(quiet ? [{ title: t('Noise share'), num: true }] : []),
      ]} rows={data.map(({ commute: r, row, label, price, gap, rate, allRate, count }) => {
        const district = r.origin.district;
        return [
          <>{publicName(r.area || r.origin.name)}<small>{[r.origin.borough && t(nameOf(r.origin.borough)), district && t('District {n}', { n: district % 100 })].filter(Boolean).join(' · ')}</small></>,
          r.median == null ? '—' : format(r.median), row ? <>{t(row.name)}<small>{t(label)}</small></> : '—',
          price == null ? '—' : <>${numberLabel(price)}{people > 1 && <small>${numberLabel(row!.value!)} ÷ {people}</small>}
            {gap != null && <small>{gap === 0 ? t('At budget') : t(gap > 0 ? '${amount} over' : '${amount} under', { amount: numberLabel(Math.abs(gap)) })}</small>}</>,
          ...(heat ? [rate == null ? '—' : format(rate)] : []),
          ...(maintenance ? [allRate == null ? '—' : format(allRate)] : []),
          ...(quiet ? [count ? <>{format(100 * count.reports / count.total)}%<small>{format(count.reports)} / {format(count.total)}</small></> : '—'] : []),
        ];
      })} />
      <p className="research-coverage">{t('Asking rents, not available units. Same-name markets need not follow the sampled area’s boundaries. Other rows use borough context only. Missing values are not zero.')}
        {unit === 'split' && t('Equal division before utilities and fees, not a room listing.')}</p>
      {heat && <p className="research-coverage">HPD · {printPeriod(notices)} · {t('Heat and hot water notices matched to active buildings per 100 in the inventory district. Not a percentage of unsafe buildings.')}</p>}
      {maintenance && <p className="research-coverage">HPD · {printPeriod(notices)} · {t('HPD: matched notices per 100 active buildings in the inventory district, not the percentage of unsafe homes.')}</p>}
      {quiet && <p className="research-coverage">311 · {printPeriod(reports)} · {t('Noise - Residential as a share of requests in the reported district, not measured sound levels.')}</p>}
    </div>;
    }}</QueryResult>}</QueryResult>
  </>;
}
function Context(props: HousingProps) {
  const query = useApi('research/status', {}, catalogue);
  return <QueryResult query={query}>{datasets => <LocalTable {...props} datasets={datasets} />}</QueryResult>;
}
export function TransitHousing(props: HousingProps) {
  const { expanded, setExpanded } = props.prefs;
  if (!districts(props.rows).length) return null;
  return <details className="transit-options transit-housing" open={expanded} onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary>{t('Compare rents, heating & noise alongside commutes')}</summary>
    {expanded && <Context {...props} />}
  </details>;
}
