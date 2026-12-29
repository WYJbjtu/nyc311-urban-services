// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { monthRange, recentMonth, type History, type HistoryStatus, type LiveResult } from '../src/api/transitIntel';
import { LiveService, liveSnapshot } from '../src/components/LiveService';
import { demandMarks, performanceMarks } from '../src/components/TransitInsights';
import { JourneyContext } from '../src/components/JourneyContext';
import { DemandCoverage, HourProfile } from '../src/components/TransitHistory';
import { TransitTrends } from '../src/components/TransitTrends';
import type { Journey } from '../src/api/transit';
import { dateLabel, initialLanguage, nyClock, preferenceKey, publicName, setLanguage, t, useLanguage } from '../src/i18n';

const edition = (last: string) => ({ available: true, sources: [{ id: '5wq4-mkjj', last }] }) as HistoryStatus;
const diagnostics = { retrieved: null, age_s: null, latency_ms: null, cache_hits: 0, requests: 1, bytes: 512, cached: false };
const prediction = { arrival: null, track: null, direction: null, stop_id: '117S' };
const live = (): LiveResult => ({
  station: 'subway:117', route: '1', checked_at: '2026-04-01T12:00:30-04:00', feeds: [
    { ...diagnostics, id: '1', kind: 'trips', name: '1', state: 'current', feed_time: '2026-04-01T12:00:00-04:00' },
    { ...diagnostics, id: '2', kind: 'alerts', name: '2', state: 'current', feed_time: '2026-04-01T12:00:10-04:00' },
    { ...diagnostics, id: '3', kind: 'trips', name: '3', state: 'stale', feed_time: '2026-04-01T11:57:00-04:00' },
  ], arrivals: [
    { ...prediction, feed: '1', route: '1', trip_id: 'A', direction: 'S', departure: '2026-04-01T12:01:15-04:00' },
    { ...prediction, feed: '1', route: '1', trip_id: 'B', departure: '2026-04-01T12:00:40-04:00' },
    { ...prediction, feed: '3', route: '3', trip_id: 'C', departure: '2026-04-01T12:00:55-04:00' },
  ], alerts: [{ id: 'notice', feed: '2', title: 'Notice', stations: [], routes: ['1'], effect: 'DETOUR', start: null, end: '2026-04-01T12:00:55-04:00' }],
  cancellations: [{ feed: '1', route: '1', trip_id: 'D', service_date: null }], outages: [],
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); setLanguage('en'); localStorage.clear(); });

it('uses a stored preference, the browser fallback and New York calendar/clock semantics', () => {
  expect(initialLanguage(null, 'zh-Hans')).toBe('zh-CN');
  expect(initialLanguage('en', 'zh-CN')).toBe('en');
  expect(initialLanguage('unknown', 'fr')).toBe('en');
  setLanguage('zh-CN');
  expect(localStorage.getItem(preferenceKey)).toBe('zh-CN');
  expect(document.documentElement.lang).toBe('zh-CN');
  expect(dateLabel('2026-01-01')).toBe('2026年1月1日');
  expect(nyClock('2026-01-01T01:02:03Z', false)).toBe('20:02:03');
  expect(nyClock('2026-07-01T01:02:03Z', false)).toBe('21:02:03');
  expect(publicName('Flushing · public reference point')).toBe('Flushing · 公共参考点');
  expect(publicName('Grand Central')).toBe('Grand Central');
  expect(t('unknown identifier')).toBe('unknown identifier');
});

it('does not treat a latest partial partition as the last whole month', () => {
  expect(recentMonth(edition('2026-01-16'), false)).toBe('2025-12');
  expect(recentMonth(edition('2026-02-28'), false)).toBe('2026-02');
  expect(recentMonth(edition('2026-02-28'), true)).toBe('');
  expect(monthRange('2028-02')).toEqual({ start: '2028-02-01', end: '2028-02-29' });
});

it('uses one complex total, excludes missing and ambiguous lines, and respects lower-is-better units', () => {
  const demand = demandMarks({ rows: [
    { complex_id: '611', station: 'subway:A', stations: ['subway:A','subway:B'], value: 130 },
    { complex_id: '612', station: 'subway:C', value: null },
  ] } as History);
  expect(demand.demand).toEqual({ '611': 130, 'subway:A': 130 });
  const sample = { better: 'lower', unit: 'minutes', rows: [
    { date: '2026-01-01', route: 'A', value: 1 }, { date: '2026-01-01', route: 'B', value: 3 },
    { date: '2026-01-01', route: 'C', value: 2 }, { date: '2026-01-01', route: 'C', value: 1 },
    { date: '2025-12-01', route: 'D', value: -7 },
  ] } as History;
  expect(performanceMarks(sample).performance).toEqual({ A: 1, B: 0 });
  expect(performanceMarks({ ...sample, unit: 'incidents' })).toEqual({});
});

it('keeps a selected hour on language switch and distinguishes an absent observation from zero', () => {
  function Profile() {
    useLanguage();
    return <HourProfile rows={[{ hour: 8, day: 'weekday', value: 0, average: 0 }]} />;
  }
  render(<Profile />);
  expect(screen.queryByText(/Busiest weekday hour/)).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'08:00 · 0 / —'}));
  act(()=>setLanguage('zh-CN'));
  expect(screen.getByRole('button',{name:'08:00 · 0 / —'}).getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByText('工作日')).toBeTruthy();
});

it('labels the incomplete hourly month only for results covering it', () => {
  const result = { kind: 'station', last: '2026-12-10', rows: [{ value: 10 }] } as History;
  const { rerender } = render(<DemandCoverage result={result} query={{ kind:'station', end:'2026-11-30' }} />);
  expect(screen.queryByText(/Partial month/)).toBeNull();
  rerender(<DemandCoverage result={result} query={{ kind:'station' }} />);
  expect(screen.getByText(/Partial month: Dec 2026.*Dec 10, 2026/)).toBeTruthy();
  setLanguage('zh-CN');
  rerender(<DemandCoverage result={result} query={{ kind:'station', end:'2026-12-31' }} />);
  expect(screen.getByText(/2026年12月数据不完整.*2026年12月10日/)).toBeTruthy();
});

it('does not include a hidden second station in an hourly profile', async () => {
  const urls: URL[] = [];
  vi.stubGlobal('fetch', async (path: string) => {
    const url = new URL(path, 'http://localhost');
    urls.push(url);
    return Response.json({ kind:url.searchParams.get('kind'), mode:'subway', rows:[], notes:[], places:[] });
  });
  render(<TransitTrends quick />);
  const series = screen.getByLabelText('Historical series');
  fireEvent.change(series, { target:{ value:'station' } });
  fireEvent.change(screen.getByLabelText('Station complex'), { target:{ value:'subway:117' } });
  fireEvent.change(screen.getByLabelText('Compare with'), { target:{ value:'subway:118' } });
  fireEvent.change(series, { target:{ value:'profile' } });
  fireEvent.click(screen.getByText('Show observations'));
  await screen.findByText(/No observations match/);
  expect(urls.find(u=>u.searchParams.get('kind')==='profile')?.searchParams.get('station')).toBe('subway:117');
});

it('expires predictions, alerts and cancellations on their own source clocks, never by a shared timestamp', () => {
  const data = live();
  expect(liveSnapshot(data, 0).arrivals.map(a => a.trip_id)).toEqual(['A','B']);
  expect(liveSnapshot(data, 10000).arrivals.map(a => a.trip_id)).toEqual(['A']);
  expect(liveSnapshot(data, 25000).alerts).toEqual([]);
  expect(liveSnapshot(data, 30000).arrivals).toEqual([]);
  expect(liveSnapshot(data, 30000).cancellations).toEqual([]);
  expect([...liveSnapshot(data, 30000).current]).toEqual(['2']);
  expect(liveSnapshot(data, 40000).current.size).toBe(0);
});

it('retires past arrivals and limits untimed equipment reports using retrieval, not a trip feed clock', () => {
  const data = live();
  data.arrivals[0].arrival = '2026-04-01T12:00:39-04:00';
  data.feeds.push({ ...diagnostics, id:'outages', kind:'outages', name:'Equipment', state:'untimed', feed_time:null,
    retrieved:'2026-04-01T12:00:25-04:00' });
  data.outages.push({ equipment:'1', type:'EL', location:'Station', reason:'Inspection', estimated_return:null });
  expect(liveSnapshot(data, 10000).arrivals[0].arrival).toBeNull();
  expect(liveSnapshot(data, 45000).outages.length).toBe(1);
  expect(liveSnapshot(data, 55000).outages.length).toBe(0);
});

it('uses manual refresh only; language changes neither contact a provider nor replace the snapshot', async () => {
  const reads = vi.fn(async () => Response.json(live()));
  vi.stubGlobal('fetch', reads);
  function Panel() { useLanguage(); return <LiveService station="subway:117" route="1" />; }
  render(<Panel />);
  await screen.findByText('Southbound');
  act(()=>setLanguage('zh-CN'));
  expect(screen.getByText(/12:01:15/)).toBeTruthy();
  expect(reads).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: t('Refresh service') }));
  await screen.findByText(/12:01:15/);
  expect(reads).toHaveBeenCalledTimes(2);
  expect(reads).toHaveBeenLastCalledWith(expect.stringContaining('refresh=true'),expect.anything());
});

it('compares alternatives without reranking or automatically fetching any context', () => {
  const legs = [{ route:'7', mode:'subway' }];
  const first = { minutes: 41, transfers: 2, legs } as Journey;
  const second = { minutes: 46, transfers: 1, legs } as Journey;
  const reads = vi.fn();
  vi.stubGlobal('fetch',reads);
  render(<JourneyContext itinerary={first} alternatives={[first,second]} />);
  expect(screen.getByText(/option 2 has fewer transfers/i)).toBeTruthy();
  expect(reads).not.toHaveBeenCalled();
});
