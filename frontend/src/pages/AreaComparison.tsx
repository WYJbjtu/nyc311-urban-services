import { numberLabel, t, usd, useLabels } from '../i18n';
import { useState } from 'react';
import { compareCandidates, districtLink, noiseShare, prepareQuick, priority, quickLink, timetable } from '../analysis/candidateAreas';
import { districtCodes } from '../analysis/scope';
import type { Candidate, Comparison, Offer } from '../api/areaComparison';
import type { TransitEvidence } from '../api/assistant';
import { modeName, type CompareRequest } from '../api/transit';
import { SelectField } from '../components/Filters';
import './area-comparison.css';

const money = (n: number) => usd(n, Number.isInteger(n) ? 0 : 2);
const number = (n: number | null) => n == null ? '—' : numberLabel(n);
const district = { noise: 'Noise share', heat: 'HPD heat / 100 buildings', maintenance: 'All HPD / 100 buildings', heat_requests: '311 heat requests' };
const indicators = ['noise', 'heat', 'maintenance', 'heat_requests'] as const;
const lines = (routes: string[], translate: typeof t) => routes.map(r => r === 'Walk' ? translate('Walk') : r).join(' / ');

const planName = (o: Offer, translate: typeof t) => `${o.bedrooms == null ? translate('All sizes') : o.bedrooms === 0 ? translate('Studio') : translate('{n} BR', { n: o.bedrooms })} · ${o.people === 1 ? translate('Solo') : translate('{n} people', { n: o.people })}`;

function OfferCell({ o }: { o: Offer }) {
  const { t, numberLabel } = useLabels();
  return <div className="area-offer">
    {planName(o, t)}
    <div>{o.asking == null ? '—' : <>{money(o.asking)}{o.people > 1 && o.share != null &&
      <> ÷ {o.people} = <b>{t('{amount} each', { amount: money(o.share) })}</b></>}</>}</div>
    {o.gap != null && <strong>{o.gap === 0 ? t('At budget') : t(o.status === 'over' ? '${amount} over' : '${amount} under',
      { amount: Math.abs(o.gap) < .005 ? '<0.01' : numberLabel(Math.abs(o.gap)) })}</strong>}
    {o.status === 'unknown' && <small>{t('No local benchmark')}</small>}
  </div>;
}

function Conditions({ row, data }: { row: Candidate; data: Comparison }) {
  const { t } = useLabels();
  return <>{indicators.filter(k => data.criteria[k]).map(key => {
    const value = key === 'noise' ? noiseShare(row) : row[key];
    // Regional analysis uses one exact request label. Heat combines two case variants.
    const href = value == null || key === 'heat_requests' ? null : districtLink(data, row, key);
    const label = `${t(district[key])}: ${number(value)}${key === 'noise' && value != null ? '%' : ''}`;
    return <div key={key}>
      {href ? <a href={href}>{label} →</a> : label}
      {key === 'noise' && value != null && <small>{number(row.noise)} / {number(row.requests)}</small>}
    </div>;
  })}</>;
}

function JourneySamples({ row, body }: { row: Candidate; body: CompareRequest }) {
  const { t } = useLabels();
  const link = quickLink({ ...body, origins: [row.origin.id], borough: undefined });
  return <>
    {row.median != null && <><b>{t('{n} min median', { n: number(row.median) })}</b> · {number(row.min)}–{number(row.max)} {t('min')}</>}
    {!row.within && <strong>{row.median == null ? t('Incomplete schedule') :
      t('Up to {n} min over', { n: number(row.max! - body.limit_min!) })}</strong>}
    <div>{lines(row.routes, t)} · {t('Max transfers')}: {number(row.transfers)}</div>
    <a href={link}>{t('Compare from this anchor')} →</a>
    <details><summary>{t('Departure samples')}</summary>
      {row.samples.map((duration, i) => <p key={i}>+{i * 15} · {duration == null ? '—' : <>
        {lines(row.sample_routes[i], t)} · {number(duration)} {t('min')}<br />
        {t('Walk {walk} · wait {wait} min · changes {changes}', {
          walk: number(row.sample_walk_min[i]), wait: number(row.sample_wait_min[i]), changes: number(row.sample_transfers[i]),
        })}</>}</p>)}
    </details>
  </>;
}

function Scope({ body, data }: { body: CompareRequest; data: Comparison }) {
  const { t } = useLabels();
  const c = data.criteria;
  const modes = body.modes?.length ? body.modes.map(m => t(modeName(m))).join(' / ') : t('All modes');
  const budget = c.budget_basis === 'person' ? 'Per person / mo' : 'Household / mo';
  return <>
    <p>{t(c.soft_commute ? 'Commute target' : 'Commute limit')}: {body.limit_min} {t('min')} · {t('Max transfers')}: {body.max_transfers} · {modes}
      {' · '}{t('Walk per end')}: {body.walk_m} {t('m')}{body.borough && ` · ${t(body.borough)}`}
      {c.rent && c.budget != null && <> · {t(c.soft_budget ? 'Budget target' : 'Budget limit')}: {money(c.budget)} ({t(budget)})</>}</p>
    <p>{t('{checked} public anchors checked.', { checked: data.checked })} {t('{complete} with all three trips · {within} within {limit} min', {
      complete: data.complete_samples, within: data.rows.filter(r => r.within).length, limit: body.limit_min,
    })}</p>
    {data.missing.length > 0 && <p role="status">{t('Missing evidence')}: {data.missing.map(k => k === 'rent' ? t('Median asking') :
      t(district[k as keyof typeof district])).join(' · ')}</p>}
  </>;
}

function Changes({ before, after, order }: { before: Comparison; after: Comparison; order: string }) {
  const { t, publicName } = useLabels();
  const old = compareCandidates(before, before.criteria.order);
  const current = compareCandidates(after, order);
  const matched = old.filter(item => item.meets);
  const known = new Map(old.map(item => [item.row.origin.id, item]));
  const eligible = current.filter(item => item.meets);
  const gained = eligible.filter(item => !known.get(item.row.origin.id)?.meets);
  const affordable = (rows: typeof old) => rows.filter(r => r.row.offers.some(o => o.status === 'within')).length;
  const describe = (item: typeof old[number]) => publicName(item.row.area || item.row.origin.name) + ' · ' + number(item.row.median) + ' ' + t('min');
  const budget = (c: Comparison['criteria']) => c.budget == null ? '—' :
    money(c.budget) + ' ' + t(c.budget_basis === 'person' ? 'Per person / mo' : 'Household / mo');
  return <div className="area-change">
    <strong>{budget(before.criteria)} → {budget(after.criteria)}</strong>
    <p>{t('Verified matches')} {matched.length} → {eligible.length} · {t('New matches')} {gained.length}
      {before.criteria.budget != null && after.criteria.budget != null && <> · {t('Within budget among returned anchors')} {affordable(old)} → {affordable(current)}</>}</p>
    {!!matched.length && !!eligible.length && <p>{t('First choice by priority')} · {describe(matched[0])} → {describe(eligible[0])}</p>}
    {!!gained.length && <details><summary>{t('New matches')} · {describe(gained[0])}</summary>
      {gained.map(item => <p key={item.row.origin.id}>{describe(item)} · {item.cost == null ? '—' : money(item.cost)}</p>)}</details>}
    {current.some(item => !known.has(item.row.origin.id)) && <small>{t('The set of returned anchors also changed.')}</small>}
  </div>;
}

export function AreaComparison({ card, data, previous }: { card: TransitEvidence; data: Comparison; previous?: Comparison }) {
  const { t, publicName } = useLabels();
  const c = data.criteria;
  const [order, setOrder] = useState<string>(c.order);
  const [all, showAll] = useState(false);
  const rent = c.rent, context = indicators.some(k => c[k]);
  const body = timetable(card, data);
  const edit = quickLink(body);
  const options = Object.entries(priority).filter(([key]) => key === 'time' || key === 'transfers' ||
    (key === 'budget' ? rent : c[key as keyof typeof district]));
  const by = options.some(([key]) => key === order) ? order : 'time';
  const rows = compareCandidates(data, by);
  const count = rows.filter(item => item.meets).length;
  const top = Math.min(3, count || rows.length);
  const first = rows[0]?.row;
  const plans = first?.offers ?? [];
  const displayed = all ? rows : rows.slice(0, top);
  const unknown = rent && c.budget != null ? rows.filter(item => item.cost == null).length : 0;
  return <section className="area-decision" aria-label={t('Local shortlist')}>
    {data.missing.length > 0 && <Scope body={body} data={data} />}
    {previous && previous.month === data.month && previous.criteria.rent && rent &&
      <Changes before={previous} after={data} order={by} />}
    {!!rows.length ? <>
      <p className="area-verdict" aria-live="polite"><b>{count ? t('Start near {area}', { area: publicName(first.area || first.origin.name) }) : t('No verified match under all hard limits.')}</b>
        {count > 0 && <> · {t(count === 1 ? '1 anchor meets the hard limits' : '{n} anchors meet the hard limits', { n: count })}</>}
        {rent && c.budget != null && !c.soft_budget && plans.length > 1 && plans.map((o, i) => {
          const fits = rows.filter(item => item.travel && item.row.offers.some(plan =>
            plan.people === o.people && plan.bedrooms === o.bedrooms && plan.status === 'within'));
          return <span key={i}>{planName(o, t)} · {t('{n} within budget', { n: fits.length })}
            {fits[0] && <> · {publicName(fits[0].row.area)}</>}</span>;
        })}
        {!count && <> {t('Check the exceptions below before changing a limit.')}</>}
        {unknown > 0 && <> · {t('Budget unknown at {n} anchors', { n: unknown })}</>}
      </p>
      <details><summary>{t('Scope & priorities')} · {t(priority[by as keyof typeof priority])}</summary>
      {!data.missing.length && <Scope body={body} data={data} />}
      <div className="area-choices">
        <SelectField name={t('Compare by')} value={by} onChange={setOrder}>
          {options.map(([key, label]) => <option key={key} value={key}>{t(label)}</option>)}
        </SelectField>
      </div>
      </details>
      {rent && <small>StreetEasy · Data Provided by Zillow Group · {data.month || t('no verified month')} · {t('Local display only.')}</small>}
      {context && <small>{t('District context, not a building score.')} {data.start && data.end && `${data.start} – ${data.end}`}</small>}
      <div className="ai-scroll" tabIndex={0} role="region" aria-label={t('Candidate comparison')}>
        <table><thead><tr>
          <th>{t('Area / anchor')}</th><th>{t('Scheduled commute')}</th>
          {rent && <th>{t('Median asking rent')}</th>}{context && <th>{t('Community district')}</th>}
        </tr></thead><tbody>{displayed.map(({ row, meets }, i) => <tr key={`${row.origin.id}:${i}`}>
          <td><b>{publicName(row.area || row.origin.name)}</b>
            <small>{row.area !== row.origin.name && publicName(row.origin.name)}</small>
            <small>{[row.origin.borough && t(row.origin.borough), row.origin.district && districtCodes(row.origin.borough ?? '').includes(String(row.origin.district)) &&
              t('District {n}', { n: row.origin.district % 100 })].filter(Boolean).join(' · ')}</small>
            <strong>{meets ? t('✓ Hard limits met') : t('Not confirmed')}</strong>
          </td>
          <td><JourneySamples row={row} body={body} /></td>
          {rent && <td data-column={t('Median asking rent')}>{row.offers.length ? <>
            <small>{row.offers.find(o => o.market)?.market}</small>
            {row.offers.map((o, j) => <OfferCell key={j} o={o} />)}</> : t('No local benchmark')}</td>}
          {context && <td data-column={t('Community district')}><Conditions row={row} data={data} /></td>}
        </tr>)}</tbody></table>
      </div>
      {rows.length > top && <button type="button" className="link-btn" onClick={() => showAll(!all)} aria-expanded={all}>
        {all ? t('Show first {n}', { n: top }) : t('Compare all {n} returned anchors', { n: rows.length })}</button>}
      <details><summary>{t('How to read this comparison')}</summary>
        <p>{t('Results apply at the named starting points, not every home in an area.')} {t('Three scheduled departures do not measure reliability or actual delays.')}</p>
        <p>{t('A target is a preference, not a limit. Missing preferences sort last; ties favor shorter medians.')}
          {rent && <> {t('When none fit, first check the smallest known cost within the commute limit, then shorter trips outside it.')}</>}</p>
        {rent && <p>{t('Unique same-name market in the same borough only. Market boundaries may differ. These are asking rents, not available apartments.')}
          {c.people > 1 && <> {t('Equal division before utilities and fees, not a room listing.')}</>}</p>}
        {c.noise && <p>{t('Noise - Residential as a share of requests in the reported district, not measured sound levels.')}</p>}
        {(c.heat || c.maintenance) && <p>{t('HPD: matched notices per 100 active buildings in the inventory district, not the percentage of unsafe homes.')}</p>}
      </details>
    </> : <p role="status">{t('No result with these constraints and coverage.')}</p>}
    {(!body.origins || body.origins.length > 0) && <a href={edit} onClick={e => {
      if (!e.defaultPrevented && !e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.button === 0)
        prepareQuick(edit, data, card.edition);
    }}>{t('Edit commute in Quick Analysis')} →</a>}
  </section>;
}
