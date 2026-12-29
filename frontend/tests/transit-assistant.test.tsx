// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { setLanguage } from '../src/i18n';
import { decode, type TransitEvidence } from '../src/api/assistant';
import type { JourneyResults } from '../src/api/transit';
import { sameSchedule } from '../src/pages/AssistantJourneyMap';
import { Findings } from '../src/pages/Findings';

const reply = {
  status: 'success', answer: 'Take the first scheduled option.', parent: null, references: [], evidence: [], views: [],
  execution: { run_id: 'r', attempts: [], timeline: [], basis: {}, recovery: [], objectives: ['transit'],
    unanswered: [], completed: ['transit'], db_ms: 0, model_ms: 0, elapsed_ms: 1, verification_ms: 0, model: 'test', policy: 'observe' },
};
const transit: TransitEvidence = {
  id: 'T1', edition: 'sample', destination: 'Terminal', date: '2026-12-23', note: 'No live arrivals.', checked: 0,
  query: { operation: 'journey', time: '08:00', limit_min: 40 },
  rows: [{ label: 'Town Square → Terminal', mode: null, routes: ['A'], district: null, samples: [], within: null,
    metrics: { minutes: 25, ride_min: 22, walk_min: 0, wait_min: 3, transfers: 0 },
    legs: [{ mode: 'subway', route: 'A', from_name: 'Town Square', to_name: 'Terminal', headsign: 'Airport',
      departure: '08:03:00', arrival: '08:25:00', minutes: 22, wait_min: 3 }],
    link: '#/explore?metric=transit&origin=subway:112&destination=subway:113&alternative=1&budget=1999' }],
};
afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); });

it('renders verified scheduled legs, transfers and deep links without a second model call or data export', () => {
  vi.stubGlobal('fetch', vi.fn());
  render(<Findings reply={decode({ ...reply, transit: [transit] })} question="Show the journey map" snapshot={null} />);
  expect(screen.getByText(/08:03:00 – 08:25:00/)).toBeTruthy();
  expect(screen.getByText(/0 transfers/)).toBeTruthy();
  const href = screen.getByRole('link').getAttribute('href')!;
  expect(href).toMatch(/^#\/quick-analysis\?metric=transit&/);
  expect(href).not.toMatch(/budget|1999|alternative/);
  expect(new URLSearchParams(href.split('?')[1]).get('origin')).toBe('subway:112');
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.queryByText(/Download aggregates/)).toBeNull();
});

it('does not draw changed timetables or substituted legs, even if the duration matches', () => {
  const plan = { time: '08:00', date: transit.date, edition: 'sample',
    journeys: [{ minutes: 25, legs: [...transit.rows[0].legs] }] } as JourneyResults;
  expect(sameSchedule(transit, plan)).toBe(true);
  expect(sameSchedule(transit, { ...plan, edition: 'other' })).toBe(false);
  plan.journeys[0].legs[0] = { ...plan.journeys[0].legs[0], departure: '08:04:00' };
  expect(sameSchedule(transit, plan)).toBe(false);
});

it('rejects external itinerary links and negative measurements', () => {
  const check = (changes: Partial<TransitEvidence['rows'][number]>) => decode({ ...reply,
    transit: [{ ...transit, rows: [{ ...transit.rows[0], ...changes }] }] });
  expect(() => check({ link: 'https://example.invalid/' })).toThrow();
  expect(() => check({ metrics: { minutes: -2 } })).toThrow();
});

it('distinguishes historical observations and signed changes from scheduled durations in both languages', () => {
  const card: TransitEvidence = { ...transit, query: { ...transit.query, operation: 'history', kind: 'yoy' },
    date: '2026-01 – 2026-03', note: 'Same complete months one year apart, relative to the earlier year.',
    rows: [{ ...transit.rows[0], legs: [], mode: 'subway', routes: [], label: '2026-01 – 2026-03', link: '',
      metrics: { prior: 200, rides: 185, months: 3, change_pct: -7.5 } }] };
  const parsed = decode({ ...reply, transit: [card] });
  const { rerender } = render(<Findings reply={parsed} snapshot={null} language="en" />);
  expect(screen.getByText(/Historical ridership/)).toBeTruthy();
  const href = screen.getByRole('link').getAttribute('href')!;
  expect(href).toBe('#/quick-analysis?metric=transit&view=history&kind=yoy&mode=subway&start=2026-01-01&end=2026-03-31');
  expect(screen.getByText('-7.5%')).toBeTruthy();
  expect(screen.queryByText(/Scheduled transit/)).toBeNull();
  setLanguage('zh-CN');
  rerender(<Findings reply={parsed} snapshot={null} language="zh-CN" />);
  expect(screen.getByText(/历史客流/)).toBeTruthy();
  expect(screen.getByText('-7.5%')).toBeTruthy();
  expect(screen.getByText(/可比月份/)).toBeTruthy();
  expect(() => decode({ ...reply, transit: [{ ...card, date: '2026-13 – 2026-03' }] })).toThrow();
  expect(() => decode({ ...reply, transit: [{ ...card, rows: [{ ...card.rows[0], metrics: { cjtp_pct: 101 } }] }] })).toThrow();
});

it('renders a service receipt in New York time, preserving the stop link and not contacting a feed', () => {
  vi.stubGlobal('fetch', vi.fn());
  const card: TransitEvidence = { ...transit, query: { ...transit.query, operation: 'live' },
    date: '2026-07-02T01:20:30Z', destination: 'Town Square', note: 'New York snapshot only. trips: current',
    rows: [{ ...transit.rows[0], legs: [], mode: 'subway', label: 'Town Square', category: 'prediction', metrics: {},
      arrival: '2026-07-02T01:25:00Z', feed_time: '2026-07-02T01:20:00Z', link: '#/explore?metric=transit&station=subway%3A100' },
      { ...transit.rows[0], legs: [], category: 'alerts', metrics: { alerts: 1 }, effects: ['NO_SERVICE'] }] };
  const parsed = decode({ ...reply, transit: [card] });
  const { rerender } = render(<Findings reply={parsed} snapshot={null} language="en" />);
  expect(screen.getByText(/Service snapshot/)).toBeTruthy();
  expect(screen.getByRole('link').getAttribute('href')).toBe('#/quick-analysis?metric=transit&station=subway%3A100&view=live');
  expect(screen.getByText(/21:25:00/)).toBeTruthy();
  expect(screen.getByText(/No service/)).toBeTruthy();
  setLanguage('zh-CN');
  rerender(<Findings reply={parsed} snapshot={null} language="zh-CN" />);
  expect(screen.getByText(/服务快照/)).toBeTruthy();
  expect(screen.getByText(/21:25:00/)).toBeTruthy();
  expect(fetch).not.toHaveBeenCalled();
  expect(() => decode({ ...reply, transit: [{ ...card, rows: [{ ...card.rows[0], feed_time: '2026-07-02T00:00:00' }] }] })).toThrow();
});

it('plots matched months without counting summary totals, and preserves route scope in a non-map handoff', () => {
  const rows = ['2026-01 – 2026-02', '2026-02-01', '2026-01-01'].map((label, i) => ({ ...transit.rows[0],
    label, routes: [], legs: [], mode: 'subway', link: '', metrics: { rides: [45, 22, 23][i], prior: [60, 30, 30][i] } }));
  const history = { ...transit, query: { ...transit.query, operation: 'history', kind: 'yoy' }, date: rows[0].label, rows };
  const { rerender } = render(<Findings reply={decode({ ...reply, transit: [history] })} snapshot={null} />);
  expect(document.querySelectorAll('.intel-bars button')).toHaveLength(2);
  const bus = { ...history, query: { ...history.query, kind: 'bus', route: 'B41', hour: 0, day: 'weekday' },
    date: '2026-01-01 – 2026-02-28', rows: [{ ...rows[0], label: 'B41', mode: 'bus', metrics: { rides: 32 } }] };
  rerender(<Findings reply={decode({ ...reply, transit: [bus] })} snapshot={null} />);
  expect(screen.getByRole('link').getAttribute('href')).toContain('route=B41&day=weekday&hour=0');
  const unsafe = { ...transit, rows: [{ ...transit.rows[0], link: '#/quick-analysis?metric=transit&origin=not-a-stop&destination=subway:112' }] };
  rerender(<Findings reply={decode({ ...reply, transit: [unsafe] })} snapshot={null} />);
  expect(screen.queryByRole('link')).toBeNull();
});

it('shows all three samples rather than presenting variability as a prediction', () => {
  const comparison = { ...transit, checked: 77, query: { ...transit.query, operation: 'compare' },
    rows: [{ ...transit.rows[0], samples: [27, 21, 25], within: true, metrics: { median: 25, transfers: 1 } }] };
  render(<Findings reply={decode({ ...reply, transit: [comparison] })} snapshot={null} />);
  expect(screen.getByText('27 / 21 / 25')).toBeTruthy();
  expect(screen.getByText(/77 public anchors/)).toBeTruthy();
});

it('compares fastest options for each verified destination while keeping all legs inspectable', () => {
  const slower = { ...transit.rows[0], metrics: { ...transit.rows[0].metrics, minutes: 32 } };
  const other = { ...transit, id: 'T2', destination: 'Alternative', rows: [slower], extended_access: true };
  const response = { ...reply, transit: [{ ...transit, rows: [slower, ...transit.rows] }, other], visuals: ['T1', 'T2'] };
  const { container, rerender } = render(<Findings reply={decode(response)} snapshot={null} />);
  const rows = container.querySelectorAll('.ai-journeys tbody tr');
  expect(rows).toHaveLength(2);
  expect(rows[0].querySelector('.num')?.textContent).toBe('25');
  expect(rows[1].querySelector('td')?.textContent).toBe('Alternative');
  expect(container.querySelectorAll('details:not([open]) .ai-trip')).toHaveLength(3);
  expect(container.textContent).toContain('2.5 km');
  rerender(<Findings reply={decode({ ...response, visuals: [] })} snapshot={null} />);
  expect(container.querySelector('.ai-journeys')).toBeNull();
  expect(container.querySelectorAll('.ai-inspector .ai-trip')).toHaveLength(3);
});
