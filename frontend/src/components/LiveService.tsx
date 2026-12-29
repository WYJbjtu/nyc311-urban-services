import { useCallback, useEffect, useMemo, useState } from 'react';
import { checkLive, type LiveFeed, type LiveResult } from '../api/transitIntel';
import { useQuery } from '../api/useQuery';
import { nyClock, t } from '../i18n';
import { QueryResult } from './QueryResult';
import './transit-intel.css';

export const feedStates = {
  unchecked: 'Not checked', current: 'Current', stale: 'Out of date', untimed: 'Source time unverified', unavailable: 'Unavailable',
  invalid: 'Invalid response', rate_limited: 'Provider rate limit', key_required: 'Credential required',
};
export function FeedTimes({ feeds }: { feeds: LiveFeed[] }) {
  return <details className="intel-notes"><summary>{t('Provider times · New York')}</summary>
    {feeds.map(feed => <p key={feed.id}>{t(feed.name)} · {t(feedStates[feed.state])}<br />
      {t('Feed time')} {nyClock(feed.feed_time)} · {t('Retrieved')} {nyClock(feed.retrieved)}</p>)}
  </details>;
}
type Props = {
  station: string; route: string; onDisruptions?: (routes: string[]) => void;
};
const directions: Record<string, string> = { N: 'Northbound', S: 'Southbound', E: 'Eastbound', W: 'Westbound' };
const effects: Record<string, string> = { NO_SERVICE: 'No service', REDUCED_SERVICE: 'Reduced service', SIGNIFICANT_DELAYS: 'Significant delays',
  DETOUR: 'Detour', MODIFIED_SERVICE: 'Modified service', STOP_MOVED: 'Stop moved', ADDITIONAL_SERVICE: 'Additional service',
  ACCESSIBILITY_ISSUE: 'Accessibility issue', OTHER_EFFECT: 'Service notice', UNKNOWN_EFFECT: 'Service notice' };

/** Keep the age on the server's clock. Expiry is a UI update, never a network poll. */
export function liveSnapshot(data: LiveResult, elapsed: number) {
  const now = Date.parse(data.checked_at) + elapsed;
  const feeds = data.feeds.map(f => {
    const fresh = f.feed_time && Number.isFinite(Date.parse(f.feed_time)) && now - Date.parse(f.feed_time) < 60000;
    return f.state === 'current' && !fresh ? { ...f, state: 'stale' as const } : f;
  });
  const current = new Set(feeds.filter(f => f.state === 'current').map(f => f.id));
  const arrivals = data.arrivals.filter(a => current.has(a.feed) && Date.parse(a.departure ?? a.arrival ?? '') > now)
    .map(a => a.arrival && Date.parse(a.arrival) <= now ? { ...a, arrival: null } : a);
  // Equipment reports have no provider clock. Bound their display by the local
  // retrieval time, independently of whether any timed feed is still current.
  const report = feeds.find(f => f.kind === 'outages' && f.state === 'untimed');
  const retrieved = Date.parse(report?.retrieved ?? '');
  const outageExpiry = retrieved + 60000;
  const outages = now >= retrieved && now < outageExpiry ? data.outages : [];
  const alerts = data.alerts.filter(a => current.has(a.feed) && (!a.end || Date.parse(a.end) > now) && (!a.start || Date.parse(a.start) <= now));
  const cancellations = data.cancellations.filter(c => current.has(c.feed));
  return { feeds, arrivals, alerts, cancellations, current, outages, outageExpiry };
}
function Reports({ data, onDisruptions }: { data: LiveResult; onDisruptions?: Props['onDisruptions'] }) {
  const [start] = useState(() => Date.now());
  const [elapsed, setElapsed] = useState(0);
  const { feeds, arrivals, alerts, cancellations, current, outages, outageExpiry } = useMemo(() => liveSnapshot(data, elapsed), [data, elapsed]);
  useEffect(() => {
    if (!current.size && !outages.length) return;
    const next = Math.min(...feeds.filter(f => current.has(f.id)).map(f => Date.parse(f.feed_time!) + 60000),
      ...arrivals.map(a => Date.parse((a.arrival ?? a.departure)!)), ...alerts.flatMap(a => a.end ? [Date.parse(a.end)] : []),
      outages.length ? outageExpiry : Infinity);
    const update = () => setElapsed(Date.now() - start);
    const timer = setTimeout(update, Math.max(50, next - Date.parse(data.checked_at) - elapsed + 10));
    document.addEventListener('visibilitychange', update);
    return () => { clearTimeout(timer); document.removeEventListener('visibilitychange', update); };
  }, [current, feeds, arrivals, alerts, outages, outageExpiry, data.checked_at, start, elapsed]);
  useEffect(() => {
    onDisruptions?.([...new Set([...alerts.flatMap(a => a.routes), ...cancellations.map(c => c.route)])]);
    return () => onDisruptions?.([]);
  }, [alerts, cancellations, onDisruptions]);
  const newest = feeds.filter(f => current.has(f.id)).map(f => f.feed_time!).sort().at(-1);
  const has = (kind: LiveFeed['kind']) => feeds.some(f => f.kind === kind && current.has(f.id));
  return <>
    <p className="intel-stamp">{t('Checked')} {nyClock(data.checked_at)} · {t('New York time')}</p>
    {newest && <p>{t('Latest feed')} · {nyClock(newest)}</p>}
    {!feeds.length && <p role="status">{t('No live provider for this service. Use the scheduled network.')}</p>}
    {!!feeds.length && !current.size && <p className="intel-warn" role="status">{t('No current timed report. Refresh or use the schedule.')}</p>}
    {!!current.size && feeds.some(f => !['untimed', 'current'].includes(f.state)) && <p className="intel-warn">{t('Some sources are stale or unavailable. Only current timed reports are shown.')}</p>}
    {feeds.some(f => f.state === 'key_required') && <p>{t('Bus Time requires a server credential.')}</p>}
    {arrivals.length > 0 && <><h4>{t('Predictions · New York time')}</h4>
      <ul className="intel-arrivals">{arrivals.slice(0, 6).map((a, i) => <li key={a.trip_id + i}>
        <strong>{a.route}</strong><span>{a.direction ? t(directions[a.direction] ?? a.direction) : t('Direction unavailable')} {a.track && t('Track {track}', { track: a.track })}</span>
        <span>{a.arrival && <>{t('Arrive')} {nyClock(a.arrival, false)}</>}
          {a.departure && <>{a.arrival && <br />}{t('Depart')} {nyClock(a.departure, false)}</>}</span>
      </li>)}</ul></>}
    {has('trips') && !arrivals.length && <p>{t('No matching departure predictions in the current feed.')}</p>}
    {alerts.length > 0 && <h4>{t(onDisruptions ? 'Service notices · amber on the map' : 'Service alerts')}</h4>}
    {alerts.slice(0, 6).map(a => <details key={a.feed + a.id} className="intel-alert">
      <summary>{a.routes.join(' · ')} {t(effects[a.effect] ?? 'Service notice')}</summary>
      <p dir="auto">{a.title}</p>{(a.start || a.end) && <small>{nyClock(a.start)} – {nyClock(a.end)}</small>}
    </details>)}
    {has('alerts') && !alerts.length && <p>{t('No matching active notice. This does not guarantee normal service.')}</p>}
    {cancellations.length > 0 && <details><summary>{t('Reported trip cancellations')} · {cancellations.length}</summary>
      {cancellations.map((c, i) => <p key={c.trip_id + i}>{c.route} · {c.service_date} · {c.trip_id}</p>)}
    </details>}
    {outages.length > 0 && <details><summary>{t('Equipment reports · source time unverified')} · {outages.length}</summary>
      {outages.map((o, i) => <p key={o.equipment + i}>{t(o.type)} {o.equipment} · {o.location} · {o.reason}
        {o.estimated_return && <small>{t('Estimated return')} · {o.estimated_return}</small>}</p>)}
    </details>}
    {!!feeds.length && <FeedTimes feeds={feeds} />}
    <small>{t('Data obtained from MTA, served locally. Not guaranteed accurate, complete or timely. Delayed reports may not be real time.')}</small>
  </>;
}
function Request({ station, route, onDisruptions }: Props) {
  const [revision, refresh] = useState(0);
  const query = useQuery(useCallback((signal: AbortSignal) => checkLive(station, route, revision > 0, signal), [station, route, revision]));
  return <div className="intel-live">
    <button type="button" className="intel-refresh" disabled={query.state.kind === 'loading'} onClick={() => refresh(x => x + 1)}>{t('Refresh service')}</button>
    <QueryResult query={query}>{data => <Reports data={data} onDisruptions={onDisruptions} />}</QueryResult>
  </div>;
}
export function LiveService(props: Props) {
  if (!props.route && !props.station) return <p>{t('Select a station for predictions or a route for service alerts.')}</p>;
  return <Request key={`${props.station}/${props.route}`} {...props} />;
}
