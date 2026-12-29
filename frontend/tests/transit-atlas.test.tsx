// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { readView } from '../src/analysis/atlasLayers';
import { districtOf, readPlan, useNetwork, useTransitAtlas } from '../src/analysis/transitAtlas';
import { corridor, demandSymbols } from '../src/analysis/transitStyle';
import { transitLink, type Place } from '../src/api/transit';
import type { Snapshot } from '../src/api/snapshot';
import { OverlaySwitch, Planner, TransitFilters } from '../src/components/TransitControls';
import { TransitInput } from '../src/components/TransitInput';

const snapshot: Snapshot = { accepted: 1, coverage: { first: '2025-01-01', last: '2026-12-22', maxDays: 731 } };
const stop: Place = { id: 'subway:117', name: '116 St-Columbia University', mode: 'subway', routes: ['1'],
  borough: 'MANHATTAN', district: 109, lon: -73.96411, lat: 40.807722 };
const date = '2026-12-23';
const link = transitLink({ origin: stop.id, destination: 'Queens Plaza', date, time: '23:58',
  max_transfers: 0, walk_m: 0, modes: ['subway', 'sir'], typical: false, alternative: 1 });
// Exercise the archived controls in isolation, not as a production Explore layer.
function Atlas({ href }: { href: string }) {
  const query = new URLSearchParams(href.split('?')[1]);
  const t = useTransitAtlas(query.get('metric') === 'transit', query);
  const network = useNetwork(t, false);
  return <>{!t.primary && <OverlaySwitch t={t} />}{t.enabled && <TransitFilters t={t} />}
    {t.primary && <Planner t={t} network={network} />}</>;
}
function serve() {
  const fetch = vi.fn(async (url: string) => {
    const body = url.endsWith('/status') ? { default_date: date, feeds: [] } : url.endsWith('/journey') ? {
      journeys: [12, 20].map(minutes => ({ minutes, departure: '23:58', arrival: '00:18', arrival_date: '2026-12-24',
        transfers: 0, legs: [], walk_min: 0, wait_min: 1, ride_min: minutes - 1 })), origin: stop, destination: stop, date,
    } : { places: [stop], routes: [], lines: [], entrances: [] };
    return Response.json(body);
  });
  vi.stubGlobal('fetch', fetch);
  return fetch;
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('keeps the GTFS service day independent of the incident window and validates district cross-links', () => {
  const p = new URLSearchParams(link.split('?')[1]);
  expect(link.startsWith('#/quick-analysis?')).toBe(true);
  expect(readView(p, snapshot)).toBeNull();
  expect(readPlan(p)).toMatchObject({ origin: stop.id, date, modes: ['subway', 'sir'], max_transfers: 0, walk_m: 0, typical: false });
  p.set('severity', 'B'); expect(readView(p, snapshot)).toBeNull();
  expect(districtOf(stop)).toEqual({ borough: 'MANHATTAN', district: '109' });
  expect(districtOf({ ...stop, district: 309 })).toBeNull();
});
it('matches demand once by source complex, honors the selected member and never paints percentages onto stops', () => {
  const platforms = [{ ...stop, complex_id: '307' }, { ...stop, complex_id: '307', id: 'subway:other' }];
  const demand = demandSymbols(platforms, { '307': 200, [stop.id]: 200 }, 'subway:other');
  expect([...demand]).toEqual([['subway:other', { value: 200, radius: 13 }]]);
  expect(demandSymbols(platforms, { '306': 200 }).size).toBe(0);
  const line = { route: '7', mode: 'subway', points: [] };
  expect(corridor(line, { performance: { F: .8 } }).muted).toBe(true);
  expect(corridor(line, { performance: { '7': .9 } }).important).toBe(true);
  expect(corridor(line, { disrupted: ['7'] }).dash).toBe('8 3');
});
it('changes perspectives without requesting another network or clearing route and journey endpoints', async () => {
  const fetch = serve();
  const href = '#/explore?metric=transit&view=ridership&mode=subway&route=1&origin=Uptown';
  render(<Atlas href={href} />);
  expect(screen.getByRole('button', { name: 'Ridership' }).getAttribute('aria-pressed')).toBe('true');
  await waitFor(() => expect(fetch.mock.calls.filter(([url]) => url.includes('/map?')).length).toBe(1));
  fireEvent.click(screen.getByRole('button', { name: 'Reliability' }));
  expect(screen.getByRole('button', { name: 'Reliability' }).getAttribute('aria-pressed')).toBe('true');
  expect((screen.getByLabelText('Origin') as HTMLInputElement).value).toBe('Uptown');
  expect((screen.getByLabelText('Route') as HTMLInputElement).value).toBe('1');
  expect(fetch.mock.calls.filter(([url]) => url.includes('/map?')).length).toBe(1);
  expect(readView(new URLSearchParams('metric=transit&view=invalid'), snapshot)).toBeNull();
});
it('loads no transit layer until requested and removes it without changing the analytical source', async () => {
  const fetch = serve(); render(<Atlas href="#/explore?metric=asking" />);
  expect(fetch).not.toHaveBeenCalled();
  const toggle = screen.getByRole('button', { name: 'Transit overlay' });
  fireEvent.click(toggle);
  await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.includes('/map?') && url.includes(date))).toBe(true));
  expect(screen.queryByText('Plan a journey')).toBeNull();
  fireEvent.click(toggle);
  expect(screen.queryByLabelText('Map mode')).toBeNull();
});
it('selects an exact public stop via keyboard without using a coordinate as the input', async () => {
  serve();
  function Field() {
    const [value, edit] = useState('');
    return <><TransitInput label="Origin" value={value} onChange={edit} /><output>{value}</output></>;
  }
  render(<Field />);
  const input = screen.getByLabelText('Origin');
  fireEvent.change(input, { target: { value: '116 St' } });
  await screen.findByRole('option');
  fireEvent.keyDown(input, { key: 'ArrowDown' }); fireEvent.keyDown(input, { key: 'Enter' });
  expect(screen.getByRole('status').textContent).toBe(stop.id);
  expect((input as HTMLInputElement).value).toBe(stop.name);
});
it('honors linked alternatives, shows overnight dates, and clears stale results after a preference change', async () => {
  const fetch = serve(); render(<Atlas href={link} />);
  const alternative = await screen.findByRole('button', { name: /20 min.*2026-12-24/ });
  expect(alternative.getAttribute('aria-pressed')).toBe('true');
  fireEvent.click(screen.getByRole('button', { name: /12 min.*2026-12-24/ }));
  expect(alternative.getAttribute('aria-pressed')).toBe('false');
  fireEvent.change(screen.getByLabelText('Preference'), { target: { value: 'less_walking' } });
  expect(screen.queryByText('Scheduled options')).toBeNull();
  expect(fetch.mock.calls.filter(([url]) => url.endsWith('/journey'))).toHaveLength(1);
});
