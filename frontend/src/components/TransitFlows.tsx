import { useCallback, useState } from 'react';
import { Unavailable } from '../api/client';
import { transitMonths } from '../api/transitIntel';
import { useQuery } from '../api/useQuery';
import { dateLabel, numberLabel, nyClock, t, useLanguage } from '../i18n';
import { QueryResult } from './QueryResult';
import { TransitInput } from './TransitInput';

const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
type Pair = { month: string; origin: string; destination: string };
type Profile = Pair & {
  source: string; retrieved: string; cached: boolean; static_edition: string;
  names: { origin?: string; destination?: string };
  rows: { day: string; hour: number; average: number }[];
};

async function load(selection: Pair, signal: AbortSignal): Promise<Profile> {
  const response = await fetch('/api/v1/transit/flows?' + new URLSearchParams(selection), { signal, cache: 'no-store' });
  if (response.status === 422) throw new Unavailable('Choose two different subway complexes and a completed month.');
  if (response.status === 429) throw new Unavailable('Station-pair queries are busy. Please try again later.');
  if (!response.ok) throw new Unavailable('The MTA station-pair service is unavailable. Local ridership remains separate.');
  const profile: Profile = await response.json();
  if (selection.month !== profile.month || !profile.names || !Array.isArray(profile.rows) ||
      profile.rows.some(row => !days.includes(row.day) || !Number.isInteger(row.hour) || row.hour < 0 || row.hour > 23 || !Number.isFinite(row.average))) {
    throw new Unavailable('The source returned an unexpected station-pair profile.');
  }
  return profile;
}

const clock = (hour: number) => `${String(hour).padStart(2, '0')}:00`;
function HourlyProfile({ profile: p }: { profile: Profile }) {
  const peak = p.rows.reduce((best, row) => row.average > best.average ? row : best, p.rows[0]);
  const [day, pickDay] = useState(peak?.day ?? days[0]);
  const byHour = new Map(p.rows.filter(row => row.day === day).map(row => [row.hour, row.average]));
  return <>
    {!peak ? <p role="status">{t('No published cells for this pair and month. Try an earlier month or another pair.')}</p> : <>
      <p className="research-highlight"><strong>{p.names.origin} → {p.names.destination}</strong><br />
        {dateLabel(p.month)} · {t('Highest published average: {day} at {time} · {n} trips', {
          day: t(peak.day), time: clock(peak.hour), n: numberLabel(peak.average),
        })}</p>
      <div className="research-inspect"><label>{t('Day of week')}
        <select value={day} onChange={e => pickDay(e.target.value)}>
          {days.map(d => <option key={d} value={d}>{t(d)}</option>)}
        </select></label>
        {t('Estimated average trips by starting hour · New York time · — not reported')}
      </div>
      <figure className="bars">
        <figcaption>{t('Bars use the same scale for all seven days.')}</figcaption>
        {Array.from({ length: 24 }, (_, hour) => {
          const value = byHour.get(hour);
          return <div key={hour} className="bar-row" style={{ gridTemplateColumns: '3rem minmax(0,1fr) 5rem' }}><span>{clock(hour)}</span>
            <div className="track" aria-hidden><i style={{ width: `${peak.average ? 100 * (value ?? 0) / peak.average : 0}%` }} /></div>
            <strong style={{ textAlign: 'right' }}>{value === undefined ? '—' : numberLabel(value, 4)}</strong>
          </div>;
        })}
      </figure>
    </>}
    <p className="research-coverage">{t('Retrieved {time} · New York time', { time: nyClock(p.retrieved) })}
      {p.cached && <span>{t('Local cache')}</span>}<span>MTA · {p.source} · {p.month} · {p.origin} → {p.destination} · GTFS {p.static_edition}</span>
    </p>
  </>;
}

export function TransitFlows() {
  useLanguage();
  const [months] = useState(() => transitMonths(true));
  const [draft, setDraft] = useState<Pair>({ month: months[0], origin: '', destination: '' });
  const [selection, run] = useState<Pair | null>(null);
  const query = useQuery(useCallback((signal: AbortSignal) => selection ? load(selection, signal) : Promise.resolve(null), [selection]));
  const busy = !!selection && query.state.kind === 'loading';
  const ready = draft.month && [draft.origin, draft.destination].every(id => id.startsWith('subway:'));
  function edit(key: keyof Pair, value: string) {
    run(null);
    setDraft(previous => ({ ...previous, [key]: value }));
  }
  return <details className="research-detail transit-flows">
    <summary>{t('Estimated subway flows between two stations')}</summary>
    <section className="research-results sheet report-sheet">
      <p>{t('Choose two subway stations from the suggestions. Submitting sends only their complex IDs and month to NY Open Data.')}</p>
      <form className="research-controls" onSubmit={e => { e.preventDefault(); if (ready && !busy) run({ ...draft }); }}>
        <TransitInput required label="Origin station" placeholder="e.g. Times Sq-42 St" value={draft.origin} onChange={v => edit('origin', v)} />
        <TransitInput required label="Destination station" placeholder="e.g. Grand Central-42 St" value={draft.destination} onChange={v => edit('destination', v)} />
        <label>{t('Trip month')}<select required value={draft.month} onChange={e => edit('month', e.target.value)}>
          {months.map(month => <option key={month} value={month}>{dateLabel(month)}</option>)}
        </select></label>
        <button className="transit-run" type="submit" disabled={!ready || busy}>{t('Look up flows')}</button>
      </form>
      {[draft.origin, draft.destination].some(id => id.includes(':') && !id.startsWith('subway:')) &&
        <p role="status">{t('Select subway stops, not landmarks, rail or bus stops.')}</p>}
      <p className="research-coverage">{t('MTA infers destinations from subsequent OMNY taps and MetroCard swipes and scales the results. Monthly averages by weekday and hour, not totals, observed routes or unique riders.')}</p>
      {busy ? <p role="status">{t('Requesting the selected pair from NY Open Data. This can take several seconds…')}</p> :
        selection && <QueryResult query={query}>{p => p && <HourlyProfile profile={p} />}</QueryResult>}
    </section>
  </details>;
}
