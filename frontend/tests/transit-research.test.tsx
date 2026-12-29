// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { ResearchWorkspace } from '../src/pages/ResearchWorkspace';
import { timetableNote } from '../src/components/TransitInput';
import { setLanguage, useLanguage } from '../src/i18n';
import { marketContext } from '../src/pages/TransitHousing';

const station = { id: 'subway:S', name: 'Long Station Name', mode: 'subway', routes: ['1'], lon: -73.9, lat: 40.7,
  borough: 'MANHATTAN', district: 107, accessible: 'Partial' };
const reference = { ...station, id: 'place:X', name: 'Museum · public reference point', mode: 'place', routes: [] };
const row = { origin: station, area: 'Sample (North)', min: 15, median: 18, max: 23, transfers: 0,
  within: true, samples: [15, 23, 18], routes: ['1'] };
const market = { name: 'Sample', code: '123', borough: 'MANHATTAN', value: 3678 };
const broad = { ...market, code: 'MANHATTAN', name: 'Manhattan', value: 4444 };
const status = { edition: 'fixture', default_date: '2026-12-22', graph: {}, feeds: [] };
function setup(route: string, pending = false) {
  const calls: { path: string; params: URLSearchParams; body: string; signal?: AbortSignal | null }[] = [];
  window.history.replaceState(null, '', `#/${route}`);
  vi.stubGlobal('fetch', vi.fn(async (url: string, settings: RequestInit) => {
    const { pathname: path, searchParams: params } = new URL(url, location.href);
    const body = String(settings.body ?? '');
    calls.push({ path, params, body, signal: settings.signal });
    if (path === '/api/v1/transit/status') return Response.json(status);
    if (path === '/api/v1/transit/compare') {
      if (pending) return new Promise<Response>(() => {});
      const { time, date } = JSON.parse(body);
      const departures = time === '23:50' ? ['23:50:00', '00:05:00', '00:20:00'] : ['08:00:00', '08:15:00', '08:30:00'];
      return Response.json({ destination: reference, date, time, departures, checked: 31, note: 'Static timetable', rows: [row] });
    }
    if (path === '/api/v1/transit/search' && params.get('route') === 'Q') return Response.json({
      places: Array.from({ length: 13 }, (_, i) => ({ ...station, name: `Station ${i + 1}`, id: `subway:${i}` })), routes: [],
    });
    if (path === '/api/v1/transit/search') return Response.json({ places: [station], routes: [{ mode: 'subway', name: 'Broadway', route: '1', feed: 'subway' }] });
    if (path === '/api/v1/transit/station') return Response.json({ ...station, transfers: [], directions: ['1 → Downtown'], entrances: 4, feed: 'subway', edition: 'fixture' });
    if (path === '/api/v1/transit/nearby') return Response.json({ places: [{ ...station, distance_m: 325 }] });
    if (path === '/api/v1/research/status') return Response.json({ datasets: ['311', 'hpd', 'streeteasy', 'acs1', 'weather'].map(id => ({ id,
      first: '2025-01-01', last: '2026-11-30', complete_through: '2026-11-30', edition: 'fixture', notes: [] })) });
    if (path === '/api/v1/research/metrics' && params.get('metric') === 'temperature') return Response.json({
      metric: 'temperature', source: 'Fixture', unit: '°C', notes: [], rows: [
        { area: 'MANHATTAN', series: 'temperature', period: '2025-12/2026-02', value: -0.34, n: 90, partial: false },
      ],
    });
    if (path === '/api/v1/research/map' && params.get('metric') === 'acs_rent') return Response.json({
      source: 'Fixture', unit: 'USD', notes: [], rows: [{ ...broad, value: 1111, moe: 20 }],
    });
    if (path === '/api/v1/research/map') return Response.json({ source: 'Fixture', unit: 'unit', notes: [],
      rows: [params.get('level') === 'district' ? { ...market, code: '107', value: 1.23 } : params.get('level') === 'provider' ? market : broad] });
    if (path === '/api/v1/atlas/groups/areas') return Response.json({ items: [
      { label: '07 MANHATTAN', secondary: null, count: params.has('category_label') ? 7 : 50, district: 107 },
    ] });
    throw Error('Unexpected request');
  }));
  function Localized() {
    const language = useLanguage();
    return <><button onClick={() => setLanguage(language === 'en' ? 'zh-CN' : 'en')}>Switch</button>
      <ResearchWorkspace page={route.split('?')[0]}><p>Unrelated records</p></ResearchWorkspace></>;
  }
  render(<Localized />);
  return calls;
}
afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });

it('discovers areas without guessed origins and maps the exact departure and constraints, including rollover', async () => {
  const calls = setup('quick-analysis?metric=transit&destination=Museum&time=23:50&modes=subway&typical=false&max_transfers=0');
  fireEvent.click(await screen.findByRole('button', { name: 'Find reachable areas' }));
  await screen.findByText('1 within 40 min');
  const payload = JSON.parse(calls.find(c => c.path.endsWith('/compare'))!.body);
  expect(payload).toMatchObject({ destination: 'Museum', time: '23:50', typical: false, modes: ['subway'], max_transfers: 0 });
  expect(payload.origins).toBeUndefined();
  const url = screen.getByRole('link', { name: '00:05 → 23' }).getAttribute('href')!;
  const params = new URLSearchParams(url.split('?')[1]);
  expect(['metric', 'origin', 'destination', 'date', 'time', 'modes', 'max_transfers', 'typical'].map(k => params.get(k)))
    .toEqual(['transit', 'subway:S', 'place:X', '2026-12-23', '00:05', 'subway', '0', 'false']);
  expect(calls.every(c => c.path.includes('/transit/'))).toBe(true);
  fireEvent.change(screen.getByLabelText('Limit (minutes)'), { target: { value: '45' } });
  expect(screen.queryByText('1 within 40 min')).toBeNull();
});

it('sends named origins explicitly and cancels a pending comparison', async () => {
  const calls = setup('quick-analysis?metric=transit&destination=Museum&origin=Flushing&origin=Harlem&modes=', true);
  fireEvent.click(await screen.findByRole('button', { name: 'Compare commutes' }));
  const call = calls.find(c => c.path.endsWith('/compare'))!;
  expect(JSON.parse(call.body).origins).toEqual(['Flushing', 'Harlem']);
  expect(JSON.parse(call.body).modes).toHaveLength(6);
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
  expect(call.signal?.aborted).toBe(true);
});

it('combines opt-in local-only rent, heat and noise context without sending prices, shares or budget back', async () => {
  const calls = setup('quick-analysis?metric=transit&destination=Museum');
  fireEvent.click(await screen.findByRole('button', { name: 'Find reachable areas' }));
  fireEvent.click(await screen.findByText('Compare rents, heating & noise alongside commutes'));
  await screen.findByText('$3,678');
  expect(calls.every(c => !c.path.includes('/atlas/') && c.params.get('level') !== 'district')).toBe(true);
  fireEvent.change(screen.getByLabelText('Housing plan'), { target: { value: 'split' } });
  fireEvent.change(screen.getByLabelText('Monthly share budget ($)'), { target: { value: '2019' } });
  await screen.findByText('$180 under');
  fireEvent.click(screen.getByLabelText('HPD heat & hot water'));
  fireEvent.click(screen.getByLabelText('311 residential noise'));
  await screen.findByText('14%');
  expect(screen.getByText('1.23')).toBeTruthy();
  expect(screen.getByText('7 / 50')).toBeTruthy();
  const order = screen.getByLabelText('Prioritize within budget & commute limit');
  const before = calls.length;
  fireEvent.change(order, { target: { value: 'noise' } });
  expect(screen.getByRole('region', { name: 'Local shortlist' }).textContent).toContain('District noise share: 14%');
  fireEvent.change(screen.getByLabelText('Monthly share budget ($)'), { target: { value: '1000' } });
  expect(screen.getByText(/No same-name benchmark/)).toBeTruthy();
  expect(calls.length).toBe(before);
  expect(calls.some(c => c.params.get('category') === 'HEAT AND HOT WATER' && c.params.get('start') === '2025-12-01')).toBe(true);
  expect(calls.some(c => c.params.get('category_label') === 'Noise - Residential' && c.params.get('end') === '2026-12-01')).toBe(true);
  expect(calls.every(c => !/3678|1839|2019/.test(c.params.toString() + c.body))).toBe(true);
  expect(screen.getAllByRole('link').every(a => !/3678|1839|2019/.test(a.getAttribute('href')!))).toBe(true);
  expect(screen.queryByText(/download|export/i)).toBeNull();
});

it('retains language-independent budget, destinations, service date and trip results without refetching', async () => {
  const calls = setup('quick-analysis?metric=transit&destination=Museum&date=2026-12-23&modes=subway');
  fireEvent.click(await screen.findByRole('button', { name: 'Find reachable areas' }));
  fireEvent.click(await screen.findByText('Compare rents, heating & noise alongside commutes'));
  await screen.findByText('$3,678');
  fireEvent.change(screen.getByLabelText('Monthly rent budget ($)'), { target: { value: '4000' } });
  const before = calls.length;
  const link = screen.getByRole('link', { name: '08:15 → 23' }).getAttribute('href');
  fireEvent.click(screen.getByText('Switch'));
  expect(screen.getByDisplayValue('4000')).toBeTruthy();
  expect(screen.getByDisplayValue('Museum')).toBeTruthy();
  expect(screen.getByText('前往 Museum · 公共参考点')).toBeTruthy();
  expect(screen.getByDisplayValue('2026-12-23')).toBeTruthy();
  expect(screen.getByText('1 个起点可在 40 分钟内到达')).toBeTruthy();
  expect(screen.getByText('低于预算 322 美元')).toBeTruthy();
  expect(screen.getByRole('link', { name: '08:15 → 23' }).getAttribute('href')).toBe(link);
  expect(calls.length).toBe(before);
  fireEvent.click(screen.getByText('附近交通'));
  fireEvent.click(screen.getByText('通勤比较'));
  fireEvent.click(screen.getByText('Switch'));
  expect(screen.getByDisplayValue('4000')).toBeTruthy();
  expect(calls.slice(before).map(c => c.path)).toEqual(['/api/v1/transit/nearby']);
  fireEvent.change(screen.getByLabelText('Limit (minutes)'), { target: { value: '50' } });
  fireEvent.click(screen.getByRole('button', { name: 'Find reachable areas' }));
  expect(await screen.findByText('1 within 50 min')).toBeTruthy();
  expect(await screen.findByDisplayValue('4000')).toBeTruthy();
  expect(calls.filter(c => c.path.endsWith('/compare')).every(c => !c.body.includes('4000'))).toBe(true);
});

it('uses the last complete winter and borough ACS estimates only on request, separate from asking prices', async () => {
  const calls = setup('quick-analysis?metric=transit&destination=Museum');
  fireEvent.click(await screen.findByRole('button', { name: 'Find reachable areas' }));
  fireEvent.click(await screen.findByText('Compare rents, heating & noise alongside commutes'));
  await screen.findByText('$3,678');
  expect(calls.some(c => ['acs_rent','temperature'].includes(c.params.get('metric') ?? ''))).toBe(false);
  fireEvent.click(screen.getByText('Borough context · survey rents and winter temperatures'));
  await screen.findByText('$1,111 ± $20');
  await screen.findByText('-0.34');
  expect(screen.getByText('$3,678')).toBeTruthy();
  const climate = calls.find(c => c.params.get('metric') === 'temperature')!.params;
  expect([climate.get('start'), climate.get('end'), climate.get('grain')]).toEqual(['2025-12-01', '2026-02-28', 'borough']);
  expect(calls.find(c => c.params.get('metric') === 'acs_rent')!.params.get('level')).toBe('borough');
});

it('retains service exceptions and unrecognized provider language in localized schedule notes', () => {
  const note = 'Wed 2026-12-23 · New York · scheduled only, not live · regular subway. No service calendar today: ferry, lirr. New provider caveat.';
  expect(timetableNote(note)).toBe(note);
  setLanguage('zh-CN');
  expect(timetableNote(note)).toContain('非实时');
  expect(timetableNote(note)).toContain('ferry, lirr');
  expect(timetableNote(note)).toContain('New provider caveat.');
});

it('does not substitute a borough value for a missing local publication or assign ambiguous names', () => {
  expect(marketContext(row, [{ ...market, value: null }], [broad]).row?.value).toBeNull();
  expect(marketContext(row, [{ ...market, name: 'Sample Gardens' }], [broad]).label).toBe('Borough only');
  expect(marketContext(row, [{ ...market, borough: 'QUEENS' }], [broad]).row).toBe(broad);
});

it('uses date-aware station search, lazily opens directions and links the selected route', async () => {
  const calls = setup('detailed-search?metric=transit');
  fireEvent.change(await screen.findByLabelText('Route code'), { target: { value: '1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Search transit' }));
  await screen.findByText('Broadway');
  expect(screen.queryByText('Unrelated records')).toBeNull();
  expect(screen.getByRole('link', { name: '1 →' }).getAttribute('href')).toContain('route=1');
  expect(calls.some(c => c.path.endsWith('/station'))).toBe(false);
  fireEvent.click(screen.getByText('1', { selector: 'summary' }));
  await screen.findByText('1 → Downtown');
  expect(calls.find(c => c.path.endsWith('/station'))!.params.get('date')).toBe('2026-12-22');
});

it('pages returned stops without repeating the request or resetting selection on translation', async () => {
  const calls = setup('detailed-search?metric=transit&route=Q');
  await screen.findByText('Station 1');
  expect(screen.queryByText('Station 13')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Next' }));
  fireEvent.click(screen.getByText('Switch'));
  expect(screen.getByText('Station 13')).toBeTruthy();
  expect(screen.getByText('已返回 13 条，显示第 13–13 条')).toBeTruthy();
  expect(screen.getByDisplayValue('Q')).toBeTruthy();
  expect(calls.filter(c => c.path.endsWith('/search'))).toHaveLength(1);
});

it('distinguishes proximity from walking time', async () => {
  const calls = setup('quick-analysis?metric=transit&nearby=Museum');
  await waitFor(() => expect(calls.some(c => c.path.endsWith('/nearby'))).toBe(true));
  await screen.findByText('325');
  expect(screen.getByText(/Straight-line distance only/)).toBeTruthy();
});
