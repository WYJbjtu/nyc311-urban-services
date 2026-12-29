// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { compareCandidates, districtLink, prepareQuick, quickLink, quickSetup, timetable } from '../src/analysis/candidateAreas';
import { validComparison, type Candidate, type Comparison, type Offer } from '../src/api/areaComparison';
import { decode, type TransitEvidence } from '../src/api/assistant';
import { setLanguage } from '../src/i18n';
import { Findings } from '../src/pages/Findings';
import { ResearchWorkspace } from '../src/pages/ResearchWorkspace';

// Synthetic fixtures only. Never put local market receipts in the test suite.
const station = { id: 'subway:S', mode: 'subway', name: 'Station', borough: 'MANHATTAN', district: 106, routes: ['1'], lon: -73.9, lat: 40.7 };
const solo: Offer = { market: 'Example', asking: 2111, bedrooms: 0, people: 1, gap: 211, share: 2111, status: 'over' };
const shared: Offer = { market: 'Example', asking: 5400, bedrooms: 2, people: 3, gap: -100, share: 1800, status: 'within' };
const row: Candidate = { origin: station, area: 'Example', min: 23, median: 25, max: 31, transfers: 1, within: true,
  samples: [25, 23, 31], routes: ['A', '1'], sample_walk_min: [3, 3, 2], sample_wait_min: [2, 0, 4],
  sample_transfers: [1, 1, 1], sample_routes: [['A', '1'], ['A', '1'], ['A', '1']],
  noise: 8, requests: 200, heat_requests: null, heat: 1.25, maintenance: null, offers: [solo, shared] };
const data: Comparison = { criteria: { rent: true, budget: 1900, bedrooms: [2], people: 3, solo: true, budget_basis: 'person',
  soft_budget: false, soft_commute: false, heat: true, noise: true, heat_requests: false, maintenance: false,
  order: 'noise', start: null, end: null, month: null }, destination: { ...station, id: 'place:Q', mode: 'place', name: 'Park' },
  checked: 90, complete_samples: 65, start: '2025-12-01', end: '2026-11-30', month: '2026-11', missing: [], rows: [row] };
const card: TransitEvidence = { id: 'T1', checked: 90, date: '2026-12-23', edition: 'fixture', destination: 'Park', note: 'Not live',
  query: { operation: 'compare', time: '09:15', limit_min: 38, max_transfers: 1, modes: ['subway'], walk_m: 850 },
  rows: [{ label: 'Example', mode: null, routes: ['A', '1'], district: 106, link: '', samples: row.samples, within: true,
    metrics: { median: 25 }, legs: [] }], comparison: data };
const reply = { status: 'success', answer: 'Compare the estimates below.', parent: null, references: [], evidence: [], views: [],
  execution: { run_id: 'r', attempts: [], timeline: [], basis: {}, recovery: [], objectives: ['transit'],
    unanswered: [], completed: ['transit'], db_ms: 0, model_ms: 0, elapsed_ms: 1, verification_ms: 0, model: 'test', policy: 'observe' } };

afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });

it('distinguishes hard constraints, soft targets and unknown market or preference data', () => {
  const missing = { ...row, area: 'Unknown', offers: [] };
  const quietUnknown = { ...row, area: 'No noise data', noise: null };
  const over = { ...row, area: 'Expensive', offers: [solo] };
  const slow = { ...row, area: 'Slow', within: false, samples: [25, 23, 45], max: 45 };
  const comparison = { ...data, rows: [over, missing, slow, quietUnknown, row] };
  const sorted = compareCandidates(comparison, 'noise');
  expect(sorted.map(x => [x.row.area, x.meets])).toEqual([
    ['Example', true], ['No noise data', true], ['Expensive', false], ['Unknown', false], ['Slow', false],
  ]);
  expect(comparison.rows[0]).toBe(over);
  expect(compareCandidates({ ...comparison, criteria: { ...data.criteria, soft_budget: true } }, 'budget')
    .filter(r => r.meets)).toHaveLength(4);
  expect(compareCandidates({ ...comparison, criteria: { ...data.criteria, soft_commute: true } }, 'time')
    .filter(r => r.meets)).toHaveLength(3);
});

it('rejects inconsistent occupancy costs, district substitutions and false commute matches', () => {
  const check = (patch: Partial<Candidate>) => validComparison({ ...data, rows: [{ ...row, ...patch }] }, 38, 1);
  expect(check({})).toBe(true);
  expect(check({ offers: [{ ...shared, people: 2 }] })).toBe(false);
  expect(check({ offers: [{ ...shared, status: 'over' }] })).toBe(false);
  expect(check({ origin: { ...station, district: 206 } })).toBe(false);
  expect(check({ sample_transfers: [1, 2, 1] })).toBe(false);
  expect(check({ samples: [25, 23, 42], max: 42 })).toBe(false);
  expect(check({ max: 31, median: null, samples: [23, null, 31], within: false })).toBe(true);
  expect(districtLink(data, { ...row, origin: { ...station, district: 206 } }, 'heat')).toBeNull();
});

it('renders both plans locally, preserving transfer limits and dated district links in both languages', () => {
  vi.stubGlobal('fetch', vi.fn());
  const parsed = decode({ ...reply, transit: [card] });
  const { rerender } = render(<Findings reply={parsed} snapshot={null} />);
  expect(screen.getByText('$1,800 each')).toBeTruthy();
  expect(screen.getByText('$211 over')).toBeTruthy();
  expect(screen.getByText('$100 under')).toBeTruthy();
  expect(screen.getByText(/Data Provided by Zillow Group/)).toBeTruthy();
  const links = screen.getAllByRole('link').map(a => a.getAttribute('href')!);
  expect(links.every(link => link.startsWith('#/quick-analysis?') && !/1900|5400|2111|1800|budget|price|people|Example/.test(link))).toBe(true);
  const params = links.map(u => new URLSearchParams(u.split('?')[1]));
  expect(params.find(p => p.get('origin') === 'subway:S')?.get('max_transfers')).toBe('1');
  expect(params.find(p => p.get('category_label') === 'Noise - Residential')?.get('district')).toBe('106');
  expect(params.find(p => p.get('category') === 'HEAT AND HOT WATER')?.get('through')).toBe(data.end);
  expect(screen.queryByText(/Download aggregates/)).toBeNull();
  fireEvent.change(screen.getByLabelText('Compare by'), { target: { value: 'heat' } });
  setLanguage('zh-CN');
  rerender(<Findings reply={parsed} snapshot={null} language="zh-CN" />);
  expect(screen.getByText('✓ 符合硬性要求')).toBeTruthy();
  expect(screen.getByText(/每人 US?\$1,800|每人 \$1,800/)).toBeTruthy();
  expect(screen.getAllByRole('link').map(a => a.getAttribute('href'))).toEqual(links);
  expect(fetch).not.toHaveBeenCalled();
});

it('keeps the local comparison and nearest unmet constraint without initializing retired maps', () => {
  vi.stubGlobal('fetch', vi.fn());
  const slow = { ...row, within: false, samples: [23, 25, 43], max: 43 };
  const parsed = decode({ ...reply, transit: [{ ...card, comparison: { ...data, criteria: { ...data.criteria, map: true }, rows: [slow] } }] });
  render(<Findings reply={parsed} snapshot={null} question="Please draw a map" />);
  expect(screen.queryByRole('img')).toBeNull();
  expect(screen.getByRole('region', { name: 'Candidate comparison' })).toBeTruthy();
  expect(screen.getByText('No verified match under all hard limits.')).toBeTruthy();
  expect(screen.getByText('Up to 5 min over')).toBeTruthy();
  expect(screen.queryByText('✓ Hard limits met')).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
});

it('sends only resolved public timetable selectors to Quick, never the sorted market subset', () => {
  const options = { ...data, rows: [row, { ...row, origin: { ...station, id: 'bus:B' }, offers: [] }] };
  const fixed = timetable({ ...card, query: { ...card.query, origins: ['Home', 'Other'] } }, options);
  expect(new URLSearchParams(quickLink(fixed).split('?')[1]).getAll('origin')).toEqual(['subway:S', 'bus:B']);
  expect(timetable(card, options).origins).toBeUndefined();
});

it('edits a validated comparison in the same tab, maintaining a one-use private setup and no model request', async () => {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, settings: RequestInit) => {
    const { pathname, searchParams } = new URL(url, location.href);
    calls.push(url + (settings.body ?? ''));
    if (pathname.endsWith('/transit/status')) return Response.json({ default_date: card.date, feeds: [] });
    if (pathname.endsWith('/transit/compare')) return Response.json({ ...data, time: card.query.time, date: card.date,
      note: '', edition: card.edition, rows: [{ ...row, offers: [] }] });
    if (pathname.endsWith('/research/status')) return Response.json({ datasets: ['311', 'hpd', 'streeteasy'].map(id => ({ id,
      first: '2025-01-01', last: '2026-11-30', complete_through: '2026-11-30', edition: 'fixture', notes: [] })) });
    if (pathname.endsWith('/research/map')) return Response.json({ source: 'Fixture', unit: 'USD', notes: [],
      rows: searchParams.get('level') === 'provider' ? [{ name: 'Example', code: 'A', borough: 'MANHATTAN', value: 5400 }] : [] });
    if (pathname.endsWith('/groups/areas')) return Response.json({ items: [] });
    throw Error('Unknown request');
  }));
  const hash = quickLink(timetable(card, data));
  prepareQuick(hash, data, card.edition);
  window.history.replaceState(null, '', hash);
  expect(quickSetup()?.criteria.budget).toBe(1900);
  render(<ResearchWorkspace page="quick-analysis">Unused</ResearchWorkspace>);
  expect(await screen.findByText('$100 under')).toBeTruthy();
  fireEvent.click(screen.getByLabelText('All HPD violations'));
  expect(await screen.findByText('All HPD / 100 buildings')).toBeTruthy();
  expect(quickSetup()).toBeNull();
  expect((screen.getByLabelText('Roommates besides you') as HTMLSelectElement).value).toBe('2');
  fireEvent.change(screen.getByLabelText('Budget applies to'), { target: { value: 'household' } });
  expect(await screen.findByText('$3,500 over')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Roommates besides you'), { target: { value: '1' } });
  expect(await screen.findByText('$5,400 ÷ 2')).toBeTruthy();
  expect(calls.every(call => !/1900|5400|2111|1800|budget|people|\/ai\//.test(call))).toBe(true);
  expect(calls.filter(call => call.includes('/transit/compare'))).toHaveLength(1);
  expect(screen.getByRole('link', { name: /Return to investigation/ }).getAttribute('href')).toBe('#/assistant');
});
