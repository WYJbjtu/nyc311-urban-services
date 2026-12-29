import { useState } from 'react';
import { modeName, type Journey } from '../api/transit';
import { historyStatus, monthRange, recentMonth, useHistory } from '../api/transitIntel';
import { useQuery } from '../api/useQuery';
import { dateLabel, numberLabel as n, t } from '../i18n';
import { LiveService } from './LiveService';
import { QueryResult } from './QueryResult';
import { isRail, measure, metricName } from './TransitHistory';

export interface Service { mode: string; route: string; station?: string; name: string }
function RouteContext({ mode, routes }: { mode: string; routes: string[] }) {
  const metric = isRail(mode) ? 'otp' : 'cjtp';
  const q = useHistory({ kind: 'reliability', mode, route: routes.join(','), metric, limit: 500 });
  return <QueryResult query={q}>{result => {
    const rows = result.rows.filter(r => r.date === result.rows[0]?.date);
    return rows.length ? <div className="intel-line">
      <small>{t(modeName(mode))} · {metricName(metric, mode)}{metric === 'cjtp' && ` · ${t('Peak')}`} · {dateLabel(rows[0].date!.slice(0, 7))}</small>
      {rows.map((r, i) => <span key={i}>{r.route} {r.service && t(r.service)} <b>{measure(r.value, result.unit)}</b> </span>)}
    </div> : <p>{routes.join(' · ')} · {t('No matched line history.')}</p>;
  }}</QueryResult>;
}
function Entries({ mode, selection, month }: { mode: string; selection: string; month: string }) {
  const bus = mode === 'bus';
  const query = useHistory({ kind: bus ? 'bus' : 'station', mode, ...monthRange(month), ...(bus ? { route: selection } : { station: selection }) });
  return <QueryResult query={query}>{r => r.rows.length ? <div className="intel-line">
    <small>{t(bus ? 'Estimated boardings' : 'Estimated entries')} · {dateLabel(month)}</small>
    {r.rows.map(row => <span key={row.complex_id ?? row.route}>{row.name ?? row.route} <b>{measure(row.value, r.unit)}</b> </span>)}
  </div> : null}</QueryResult>;
}
export function ServiceContext({ services }: { services: Service[] }) {
  const [live, set] = useState('');
  const choices = services.filter(s => s.route && s.mode !== 'walk' && s.mode !== 'ferry');
  const modes = [...new Set(choices.map(s => s.mode))];
  const key = (s: Service) => [s.mode, s.route, s.station].join('/');
  const selected = choices.find(s => key(s) === live);
  const query = useQuery(historyStatus);
  return <div className="intel-context">
    <p>{t('Scheduled times stay unchanged. Compare lines separately; these are not odds for the trip.')}</p>
    <QueryResult query={query}>{status => status.available && modes.length ? <>
      {modes.map(mode => {
        const items = choices.filter(s => s.mode === mode);
        const routes = [...new Set(items.map(s => s.route))];
        const month = recentMonth(status, mode === 'bus');
        const demand = mode === 'bus' ? routes : [...new Set(items.map(s => s.station).filter(Boolean))];
        return <div key={mode}>
          <RouteContext mode={mode} routes={routes} />
          {month && demand.length > 0 && ['bus', 'subway', 'sir'].includes(mode) && <Entries mode={mode} month={month} selection={demand.join(',')} />}
        </div>;
      })}
      <small>{t('Passenger performance: within five minutes of schedule. Terminal performance counts trains. Higher is better. Demand is not crowding.')}</small>
    </> : <p>{t('No matched line history.')}</p>}</QueryResult>
    {choices.length > 0 && <><label>{t('Check service now')}<select value={selected ? live : ''} onChange={e => set(e.target.value)}>
      <option value="">{t('Choose a line or boarding stop')}</option>
      {choices.map((s, i) => <option key={i} value={key(s)}>{s.route} · {s.name}</option>)}
    </select></label>
    {selected && <LiveService station={selected.station ?? ''} route={selected.route} />}</>}
  </div>;
}
export function JourneyContext({ itinerary, alternatives = [] }: { itinerary: Journey; alternatives?: Journey[] }) {
  const [expanded, set] = useState(false);
  const legs = itinerary.legs.filter(l => !!l.route);
  const other = alternatives.find(j => Math.abs(j.minutes - itinerary.minutes) <= 5 && j.transfers !== itinerary.transfers);
  if (!legs.length) return null;
  const delta = other ? Math.abs(itinerary.minutes - other.minutes) : 0;
  return <div className="intel-journey">
    {other && <p>{t('Options within {minutes} min: option {option} has fewer transfers. Compare the walk and wait before choosing.', {
      minutes: n(delta), option: 1 + alternatives.indexOf(other.transfers < itinerary.transfers ? other : itinerary),
    })}</p>}
    <details onToggle={e => set(e.currentTarget.open)}><summary>{t('Route history, demand & service now')}</summary>
      {expanded && <ServiceContext services={legs.map(l => ({ name: l.from_name, station: l.from_id, route: l.route, mode: l.mode }))} />}
    </details>
  </div>;
}
