import { numberLabel, useLabels } from '../i18n';
import { validDay } from '../analysis/dates';
import { commuteLink, historyLink, stationLink } from '../analysis/transitHandoff';
import type { TransitEvidence, Reply } from '../api/assistant';
import { modeName } from '../api/transit';
import { timetableNote } from '../components/TransitInput';
import { transitNote } from '../i18n/assistant';
import { HistoricalDefinition, Trend } from '../components/TransitHistory';
import { conditionLabel } from './HousingViews';
import { AreaComparison } from './AreaComparison';

type Row = TransitEvidence['rows'][number];
const number = (n: number | null) => n == null ? '—' : numberLabel(n, 1);

function Journey({ row, index, expanded }: { row: Row; index: number; expanded: boolean }) {
  const { t, publicName } = useLabels();
  const m = row.metrics;
  return <section className="ai-trip">
    <b>{t('Option {n}', { n: index + 1 })} · {number(m.minutes)} {t('min')} · {row.routes.join(' → ') || t('Walk')}</b>
    <p>{t(m.transfers === 1 ? 'Walk {walk} · wait {wait} · ride {ride} min · {transfers} transfer' :
      'Walk {walk} · wait {wait} · ride {ride} min · {transfers} transfers', {
      walk: number(m.walk_min), wait: number(m.wait_min), ride: number(m.ride_min), transfers: m.transfers,
    })}</p>
    <details open={expanded}><summary>{t('Scheduled legs')}</summary>
      <ol>{row.legs.map((leg, i) => <li key={i}>
        <b>{leg.departure} – {leg.arrival} · {t(modeName(leg.mode))} {leg.route}</b>
        {leg.headsign && ` · ${t('towards')} ${leg.headsign}`}<br />
        {publicName(leg.from_name)} → {publicName(leg.to_name)}{leg.wait_min > 0 && ` · ${t('wait before boarding')} ${number(leg.wait_min)} ${t('min')}`}
      </li>)}</ol>
    </details>
  </section>;
}

function Location({ row, href }: { row: Row; href: string | null }) {
  const { publicName } = useLabels();
  return href ? <a href={href}>{publicName(row.label)} →</a> : publicName(row.label);
}

function TransitTable({ result, reply }: { result: TransitEvidence; reply: Reply }) {
  const { t, categoryLabel, usd } = useLabels();
  const compare = result.query.operation === 'compare', coverage = result.query.operation === 'coverage';
  // The join and prices never enter the planner, itinerary link or export. A district figure
  // describes the surrounding district; a market area is a separate named comparator.
  const rent = compare ? reply.rentals?.find(r => r.query.metric === 'asking' && new Set(r.rows.map(x => x.period)).size === 1 && r.rows.some(x => x.place)) : undefined;
  const hpd = compare ? reply.housing?.find(h => h.query.group_by.join() === 'district') : undefined;
  return <>
    {compare && <p>{t('{n} public anchors checked · ✓ all three departures within {limit} min.',
      { n: result.checked, limit: result.query.limit_min })}</p>}
    <div className="ai-scroll" tabIndex={0} role="region" aria-label={t('Transit table')}><table>
      <thead><tr><th scope="col">{t(compare ? 'Area · anchor' : 'Name')}</th>
        {coverage ? <><th>{t('Stops')}</th><th>{t('Routes')}</th><th>{t('Trips')}</th></> : compare ? <>
          <th>{t('Median min')}</th><th>{t('Depart +0 / 15 / 30 min')}</th><th>{t('All services · max transfers')}</th>
          {rent && <th>{t('Local median asking rent')} · {rent.rows[0].period}</th>}
          {hpd && <th>{t('District HPD / 100 buildings')}{hpd.query.compare_311.length > 0 && ' · 311'}</th>}
        </> : <><th>{t('Mode · services')}</th>{result.query.operation === 'nearby' && <th>{t('Straight-line')}</th>}</>}
      </tr></thead><tbody>{result.rows.map((row, i) => {
        const m = row.metrics, market = rent?.rows.filter(r => r.place === row.label);
        const housing = row.district && hpd?.rows.find(r => r.district === row.district);
        const href = compare ? commuteLink(result, i) : stationLink(row, result);
        return <tr key={i}><td><Location row={row} href={href} /></td>
          {coverage ? <><td>{number(m.stops)}</td><td>{number(m.routes)}</td><td>{number(m.trips)}</td></> : compare ? <>
            <td className="num">{row.within && '✓ '}{number(m.median)}</td><td>{row.samples.map(number).join(' / ')}</td>
            <td>{row.routes.join(' / ') || '—'} · {number(m.transfers)}</td>
            {rent && <td>{market?.length ? market.map((r,j) => <div key={j}>{r.label} · {r.bedrooms === 0 ? t('Studio') : r.bedrooms == null ? t('All') : t('{n} BR', { n: r.bedrooms })}{' '}
              {r.metrics.asking != null ? usd(r.metrics.asking, Number.isInteger(r.metrics.asking) ? 0 : 2) : '—'}{r.bedrooms === 2 && rent.query.people && rent.query.people > 1 && r.metrics.share != null && ` · ÷${rent.query.people} ${usd(r.metrics.share, Number.isInteger(r.metrics.share) ? 0 : 2)}`}</div>) : '—'}</td>}
            {hpd && <td>{housing ? `${t('CD {district}', { district: row.district })} · ${number(housing.metrics.per_100_buildings)}${hpd.query.compare_311.length ? ' · ' + number(housing.metrics.requests) : ''}` : '—'}</td>}
          </> : <><td>{t(modeName(row.mode ?? ''))} · {row.routes.join(' / ') || '—'}</td>{result.query.operation === 'nearby' && <td>{number(m.distance_m)} {t('m')}</td>}</>}
        </tr>;
      })}</tbody>
    </table></div>
    {hpd && <p>{hpd.query.start} – {hpd.query.end_inclusive} · HPD {hpd.query.conditions.map(k => conditionLabel(k, t)).join(', ') || t('selected violations')}
      {hpd.query.compare_311.length > 0 && ` · 311 ${hpd.query.compare_311.map(categoryLabel).join(' + ')} ${t('requests')}`}
      {' · '}{t('District context, not a building score.')}</p>}
  </>;
}

const historicLabels: Record<string, string> = {
  hour: 'Hour (NYC)', rides: 'Passenger demand', transfers: 'Transfer entries', months: 'Matched months', population: 'Reported passenger trips',
  average: 'Mean per observed day', days: 'Observed days', prior: 'Previous year', change_pct: 'YoY change',
  cjtp_pct: 'Customer journey time performance', otp_pct: 'Terminal on-time performance',
  wait_min: 'Additional waiting (min)', travel_min: 'Additional travel (min)', journey_min: 'Additional journey (min)',
  incidents: 'Delay-causing incidents', major: 'Major incidents',
};
const context: Record<string, string> = { weekday: 'Weekday', weekend: 'Weekend', peak: 'Peak', offpeak: 'Off-peak', all: 'All periods' };
function HistoricalChart({ result }: { result: TransitEvidence }) {
  const { kind, metric } = result.query;
  const mode = result.rows[0]?.mode;
  if (!kind || !mode || kind === 'bus' || kind === 'station') return null;
  const key = kind !== 'reliability' ? 'rides' : Object.keys(historicLabels).find(k => k.split('_')[0] === metric);
  if (!key) return null;
  // Keep monthly totals out of the chart: the first YoY row covers the entire period.
  const rows = result.rows.filter(r => kind === 'profile' || validDay(r.label)).map(r => ({
    date: r.label, route: r.routes[0], category: r.category ?? undefined, value: r.metrics[key] ?? null,
    prior: r.metrics.prior ?? undefined, average: r.metrics.average, hour: r.metrics.hour ?? undefined,
    day: r.day === 'weekday' || r.day === 'weekend' ? r.day : undefined,
  } as const));
  if (rows.length < 2) return null;
  const unit = key.endsWith('_min') ? 'minutes' : key.endsWith('_pct') ? 'percent' : key === 'rides' ? 'rides' : 'incidents';
  return <div className="intel-plots intel-context"><Trend result={{ rows, mode, kind, unit, metric: metric ?? key }} /></div>;
}

function HistoricalTable({ result, charts }: { result: TransitEvidence; charts: boolean }) {
  const { t, publicName, numberLabel } = useLabels();
  const keys = Object.keys(historicLabels).filter(k => result.rows.some(r => Object.hasOwn(r.metrics, k)));
  const details = result.rows.some(r => r.routes.some(route => route !== r.label) || r.category || r.day || r.period);
  const mode = result.rows[0]?.mode ?? '';
  const header = (k: string) => {
    if (k === 'population' && result.query.metric === 'otp') return t('Scheduled trips');
    if (k === 'rides' && ['station', 'bus', 'profile'].includes(result.query.kind ?? '')) {
      return t(mode === 'bus' ? 'Estimated boardings' : 'Estimated entries');
    }
    return t(historicLabels[k]);
  };
  return <>
    {charts && <HistoricalChart result={result} />}
    <details className={charts ? undefined : "ai-history"} open={!charts}><summary>{t('Monthly values and sources')}</summary>
    <div className="ai-scroll" tabIndex={0}><table aria-label={t('Transit table')}>
      <thead><tr><th>{t('Period or location')}</th>{details && <th>{t('Service or category')}</th>}
        {keys.map(k => <th className="num" key={k}>{header(k)}</th>)}
      </tr></thead><tbody>{result.rows.map((row, i) => <tr key={i}>
        <td>{publicName(row.label)}</td>
        {details && <td>{[row.routes.filter(route => route !== row.label).join(' / '),
          ...[row.day, row.period, row.category].filter((v): v is string => !!v).map(s => t(Object.hasOwn(context, s) ? context[s] : s))]
          .filter(Boolean).join(' · ') || '—'}</td>}
        {keys.map(k => {
          const n = row.metrics[k];
          return <td key={k} className="num">{n == null ? '—' : k === 'hour' ? `${String(n).padStart(2, '0')}:00` :
            `${numberLabel(n)}${k.endsWith('_pct') ? '%' : ''}`}</td>;
        })}
      </tr>)}</tbody>
    </table></div>
    {result.query.kind === 'reliability' && result.query.metric && <HistoricalDefinition metric={result.query.metric} mode={mode} />}
    <small>{t(result.query.kind === 'reliability' ? 'Historical route metrics are not predictions for an individual journey.' :
      'Demand counts rides, not unique passengers or crowding. Transfers are not added to ridership.')}</small>
    </details>
  </>;
}

const snapshotLabels: Record<string, string> = { alerts: 'Service alerts', cancellations: 'Cancellations', outages: 'Equipment outages' };
function ServiceTable({ result }: { result: TransitEvidence }) {
  const { t, publicName, nyClock } = useLabels();
  // This is a receipt at the original turn time. Never re-fetch on language
  // switch or run a countdown that could outlive the provider's timestamp.
  const predictions = result.rows.filter(r => r.category === 'prediction');
  return <>
    {!!predictions.length && <div className="ai-scroll" tabIndex={0}><table aria-label={t('Predictions')}>
      <thead><tr>{['Service or location', 'Direction', 'Predicted arrival', 'Predicted departure', 'Feed time'].map(label =>
        <th key={label}>{t(label)}</th>)}</tr></thead>
      <tbody>{predictions.map((row, i) => <tr key={i}>
        <td>{row.routes.join(' / ')} · {publicName(row.label)}</td><td>{row.direction ?? '—'}</td>
        <td>{nyClock(row.arrival)}</td><td>{nyClock(row.departure)}</td><td>{nyClock(row.feed_time)}</td>
      </tr>)}</tbody>
    </table></div>}
    {result.rows.map((row, i) => {
      const k = row.category;
      if (!k || !Object.hasOwn(snapshotLabels, k)) return null;
      return <p key={i}>{t(snapshotLabels[k])} · {number(row.metrics[k])}{row.routes.length > 0 && ` · ${row.routes.join(' / ')}`}
        {row.effects?.map(effect => <span key={effect}> · {t(effect.charAt(0) + effect.slice(1).toLowerCase().replaceAll('_', ' '))}</span>)}
        {' · '}{row.feed_time ? nyClock(row.feed_time) : t('Time not reported')}</p>;
    })}
  </>;
}

function routePair(results: TransitEvidence[]) {
  if (results.length !== 2) return null;
  const [a,b] = results;
  const q = a.query, other=b.query;
  if (q.operation !== 'history' || other.operation !== 'history' || q.kind !== 'reliability' ||
    other.kind !== q.kind || !q.metric || q.metric !== other.metric || q.period !== other.period ||
    !q.route || !other.route || q.route === other.route || a.edition !== b.edition || a.date !== b.date ||
    a.rows.length<2 || a.rows.length!==b.rows.length || a.rows[0].mode!==b.rows[0].mode) return null;
  const key = Object.keys(historicLabels).find(k=>k.split('_')[0]===q.metric);
  if (!key) return null;
  const points = [...a.rows].sort((l,r)=>l.label.localeCompare(r.label)).map(row=>{
    const match=b.rows.find(r=>r.label===row.label && r.period===row.period && r.day===row.day && r.category===row.category);
    return { date:row.label, x:row.metrics[key], y:match?.metrics[key] };
  });
  if (new Set(points.map(p=>p.date)).size!==points.length || points.some(p=>!validDay(p.date) || p.x==null || p.y==null)) return null;
  return { key, left:q.route, right:other.route, points, period:a.rows[0].period };
}

function SharedChart({ pair }: { pair: NonNullable<ReturnType<typeof routePair>> }) {
  const { t, numberLabel } = useLabels();
  const { points, key, left, right } = pair;
  const unit=key.endsWith('_pct')?'%':key.endsWith('_min')?' '+t('min'):'';
  const values=points.flatMap(p=>[p.x!,p.y!]), lo=Math.min(...values), hi=Math.max(...values);
  const path=(col:'x'|'y')=>points.map((p,i)=>[58+470*i/(points.length-1),150-122*(p[col]!-lo)/(hi-lo||1)].join(',')).join(' ');
  const better=key.endsWith('_pct')?1:-1;
  const wins=points.filter(p=>better*(p.x!-p.y!)>0).length;
  const losses=points.filter(p=>better*(p.y!-p.x!)>0).length;
  const gap=(i:number)=>Math.abs(points.at(i)!.x!-points.at(i)!.y!);
  const title=t(historicLabels[key]);
  return <figure className="ai-figure"><figcaption><b>{title} · {left} / {right}</b>
    <span>{pair.period && t(context[pair.period] ?? pair.period)}</span></figcaption>
    <p>{t('Months ahead')} · <b style={{color:'#136b68'}}>━ {left} {wins}</b> · <b style={{color:'#a34a23'}}>┄ {right} {losses}</b> · {t('Absolute gap, first → last')} {numberLabel(gap(0))} → {numberLabel(gap(-1))} {unit==='%'?t('pp'):unit}</p>
    <div className="ai-plot"><svg role="img" aria-label={title} viewBox="0 0 580 186">
      {[lo,(lo+hi)/2,hi].map((v,i)=><g key={i}><line x1="58" x2="528" y1={150-61*i} y2={150-61*i} stroke="var(--rule)" />
        <text x="28" y={154-61*i}>{numberLabel(v,1)}{unit}</text></g>)}
      <polyline fill="none" stroke="#136b68" strokeWidth="3" points={path('x')} />
      <polyline fill="none" stroke="#a34a23" strokeWidth="3" strokeDasharray="6 3" points={path('y')} />
      <text x="65" y="178">{points[0].date.slice(0,7)}</text><text x="515" y="178">{points.at(-1)!.date.slice(0,7)}</text>
    </svg></div>
  </figure>;
}

function Options({ journeys }: { journeys: TransitEvidence[] }) {
  const { t, publicName } = useLabels();
  const title = t('Journey options');
  const compare = new Set(journeys.map(j => j.destination)).size > 1;
  const rowsFor = (j: TransitEvidence) => compare ? [...j.rows].sort((a, b) =>
    (a.metrics.minutes ?? Infinity) - (b.metrics.minutes ?? Infinity)).slice(0, 1) : j.rows;
  return <figure className="ai-figure ai-comparison ai-journeys">
    <figcaption><b>{compare ? t('Fastest option per destination') : title}</b><span>{publicName(journeys[0].rows[0]?.label.split(' → ')[0])} · {journeys[0].date} · {journeys[0].query.time} NYC · {t('Not live')}</span></figcaption>
    <div className="ai-scroll" tabIndex={0}><table aria-label={title}>
      <thead><tr><th>{t('Destination')}</th><th>{t('Routes')}</th>
        {['Total', 'Walking', 'Waiting', 'Riding'].map(k => <th key={k} className="num">{t(k)} ({t('min')})</th>)}
        <th className="num">{t('Transfers')}</th></tr></thead>
      <tbody>{journeys.flatMap(j => rowsFor(j).map((r, i) => <tr key={j.id + '-' + i}>
        <td>{publicName(j.destination)}</td><td>{r.routes.join(' → ') || t('Walk')}</td>
        {['minutes', 'walk_min', 'wait_min', 'ride_min', 'transfers'].map(k => <td key={k} className="num">{number(r.metrics[k])}</td>)}
      </tr>))}</tbody>
    </table></div>
  </figure>;
}

function SnapshotComparison({ results }: { results: TransitEvidence[] }) {
  const { t, numberLabel } = useLabels();
  const measures = [...new Set(results.map(r => Object.keys(historicLabels).find(k => k.split('_')[0] === r.query.metric)!))];
  const routes = [...new Set(results.map(r => r.query.route))];
  const title = t('Historical reliability');
  return <figure className="ai-figure ai-comparison">
    <figcaption><b>{title}</b><span>{results[0].date}</span></figcaption>
    <div className="ai-scroll" tabIndex={0}><table aria-label={title}>
      <thead><tr><th>{t('Routes')}</th>{measures.map(k => <th key={k} className="num">{t(historicLabels[k])}</th>)}</tr></thead>
      <tbody>{routes.map(route => <tr key={route}><td>{route}</td>
        {measures.map(k => {
          const row = results.find(r => r.query.route === route && k.split('_')[0] === r.query.metric)?.rows[0];
          const value = row?.metrics[k];
          return <td key={k} className="num">{value == null ? '—' : numberLabel(value) + (k.endsWith('_pct') ? '%' : '')}
            {row?.period && ' · ' + t(context[row.period] ?? row.period)}</td>;
        })}
      </tr>)}</tbody>
    </table></div>
  </figure>;
}

const accessIssues = {
  origin_access: 'No verified walking access from this origin.',
  destination_access: 'No verified walking access to this destination.',
  service_calendar: 'No matching scheduled service for this date and time.',
};

export function AssistantTransit({ reply, previous, question = '' }: { reply: Reply; previous?: Reply; question?: string }) {
  const { t, publicName, nyClock, currentLanguage } = useLabels();
  const results = reply.transit ?? [];
  const table = reply.artifact_kind === 'table';
  const pair = !reply.hide_study_charts && !table && routePair(results);
  const journeys = results.filter(r => r.query.operation === 'journey');
  const context = results.filter(r => r.query.operation !== 'journey');
  if (!reply.hide_study_charts && journeys.length && context.length) return <>
    <AssistantTransit reply={{ ...reply, transit: journeys }} previous={previous} question={question} />
    <AssistantTransit reply={{ ...reply, transit: context }} previous={previous} question={question} />
  </>;
  const summary = !reply.hide_study_charts && !!journeys.length && journeys.length === results.length &&
    (table || journeys.reduce((sum, r) => sum + r.rows.length, 0) > 1) && journeys.every(r => r.rows.length &&
      r.date === journeys[0].date && r.query.time === journeys[0].query.time && r.edition === journeys[0].edition &&
      r.rows[0].label.split(' → ')[0] === journeys[0].rows[0].label.split(' → ')[0]);
  const snapshot = !reply.hide_study_charts && results.length > 1 && results.every(r =>
    r.query.operation === 'history' && r.query.kind === 'reliability' && r.query.route && r.rows.length === 1 &&
    r.rows[0].mode === results[0].rows[0].mode && r.rows[0].label === results[0].rows[0].label &&
    r.date === results[0].date && results.every(other => r.query.metric !== other.query.metric ||
      (r.edition === other.edition && r.rows[0].period === other.rows[0]?.period && r.rows[0].day === other.rows[0]?.day)) &&
    Object.keys(historicLabels).some(k => k.split('_')[0] === r.query.metric && Object.hasOwn(r.rows[0].metrics, k))) &&
    new Set(results.map(r => JSON.stringify([r.query.route, r.query.metric]))).size === results.length;
  const access = t('No access within 1 km. Checked walking connections up to 2.5 km per end.');
  const cards = reply.transit?.map(result => {
    const { operation, time, kind } = result.query;
    const history = operation === 'history', live = operation === 'live';
    const title = publicName(operation === 'journey' ? result.rows[0]?.label : result.destination);
    const heading = history ? (kind === 'reliability' ? 'Historical reliability' : 'Historical ridership') : live ? 'Service snapshot' : 'Scheduled transit';
    const action = !result.rows.length ? null : history ? historyLink(result) : live ? stationLink(result.rows[0], result) :
      operation === 'journey' ? commuteLink(result, 0) : null;
    return <section key={result.id} className="ai-transit ai-figure">
      <h3>{t(heading)}{title && ` · ${title}`}</h3>
      <p>{live ? t('Checked {time} · New York time. Ask again for a fresh snapshot.', { time: nyClock(result.date) }) :
        history ? [result.date, t(modeName(result.rows[0]?.mode ?? ''))].filter(Boolean).join(' · ') :
          <>{result.date}{['journey', 'compare'].includes(operation) && ` · ${time} NYC`} · {t('Not live')}</>}</p>
      {!summary && result.extended_access && <p>{access}</p>}
      {result.comparison ? <AreaComparison card={result} data={result.comparison} previous={previous?.transit?.find(a => a.comparison && a.comparison.destination.id === result.comparison?.destination.id && a.edition === result.edition)?.comparison ?? undefined} /> :
        !result.rows.length ? <p>{t(result.access_issue ? accessIssues[result.access_issue] : 'No result with these constraints and coverage.')}</p> :
        history ? <HistoricalTable result={result} charts={!pair && !table && !reply.hide_study_charts && !snapshot &&
          kind !== 'bus' && kind !== 'station' && result.rows.filter(r => r.mode && (kind === 'profile' || validDay(r.label))).length > 1} /> : live ? <ServiceTable result={result} /> :
          operation === 'journey' ? result.rows.map((row,i) => <Journey key={i} row={row} index={i} expanded={result.rows.length === 1} />) :
            <TransitTable result={result} reply={reply} />}
      {action && <p><a href={action}>{t(history ? 'Analyze this series' : live ? 'Current service' : 'Compare departure times')} →</a></p>}
      {live && <small>{t('Data obtained from MTA, served locally. Not guaranteed accurate, complete or timely. Delayed reports may not be real time.')}</small>}
      <details><summary>{t('Edition & coverage')}</summary>
        <p>{result.edition}</p>
        <p>{history || live ? transitNote(result.note, currentLanguage()) : timetableNote(result.note, currentLanguage())}</p>
      </details>
    </section>;
  });
  if (summary) return <><Options journeys={journeys} />
    {journeys.filter(j => j.extended_access).map(j => <p key={j.id}>{publicName(j.destination)} · {access}</p>)}
    <details><summary>{t('Trip details')}</summary>{cards}</details></>;
  if (snapshot) return <><SnapshotComparison results={results} />
    <details><summary>{t('Monthly values and sources')}</summary>{cards}</details></>;
  if (pair) return <><SharedChart pair={pair} /><details open={/table|表格|图和表/i.test(question)}><summary>{t('Monthly values and sources')}</summary>{cards}</details></>;

  return cards;
}
