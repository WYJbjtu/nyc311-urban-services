// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { Assistant } from '../src/pages/Assistant';
import { WeatherStudies } from '../src/pages/WeatherViews';
import { validStudies, type Station, type StudyResult } from '../src/api/weather';

const station: Station = {
  id: 'USW00000001', name: 'Example', lat: 40.75, lon: -73.95, borough: 'QUEENS', distance_km: 0,
  days: { TMAX: 0, TMIN: 0, TAVG: 2, SNOW: 0, SNWD: 0, PRCP: 2 }, derived: 0,
};
const summary: StudyResult = {
  id: 'W1', query: { operation: 'summary', start: '2025-01-01', end_inclusive: '2025-01-02', variable: 'TAVG', grain: 'day', categories: [] },
  series: [], stations: [station], notes: [], rows: [],
};
const capability = { configured: true, model: 'deepseek-flash', provider: 'deepseek', demo: false, resource_policy: 'observe' };
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('keeps paid controls outside the conversation and restores shell sizing on exit', async () => {
  const viewport = Object.assign(new EventTarget(), { height: 780, scale: 1 });
  vi.stubGlobal('visualViewport', viewport);
  vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream({ start(controller) {
    controller.enqueue(new TextEncoder().encode('{"progress":"profiles"}\n'));
  } }))));
  const { rerender } = render(<div className="app-shell"><Assistant capability={capability} snapshot={null} /></div>);
  const pane = screen.getByRole('region', { name: 'Conversation' });
  const shell = pane.closest<HTMLElement>('.app-shell')!;
  expect(screen.getByText(/ACS 2020–24/)).toBeTruthy();
  expect(pane.contains(screen.getByRole('textbox'))).toBe(false);
  expect(screen.getByLabelText('Model').closest('form')).toBe(screen.getByRole('textbox').closest('form'));
  expect(shell.style.getPropertyValue('--ai-height')).toBe('780px');
  viewport.height = 390;
  viewport.dispatchEvent(new Event('resize'));
  expect(shell.style.getPropertyValue('--ai-height')).toBe('390px');
  viewport.scale = 2;
  viewport.dispatchEvent(new Event('resize'));
  expect(shell.style.getPropertyValue('--ai-height')).toBe('');
  viewport.scale = 1;
  viewport.dispatchEvent(new Event('resize'));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '租金？' } });
  fireEvent.click(screen.getByText('Send'));
  // The UI follows the selected language, not the writing system of a question.
  await screen.findByText(/Checking survey estimates/);
  rerender(<div className="app-shell" />);
  expect(shell.style.getPropertyValue('--ai-height')).toBe('');
});

it('collapses routine weather output, sharing one inventory per station set and time window', () => {
  const fetch = vi.fn(async (_url: string) => Response.json({}));
  vi.stubGlobal('fetch', fetch);
  const rain: StudyResult = { ...summary, id: 'W2', query: { ...summary.query, variable: 'PRCP' } };
  const { container, rerender } = render(<WeatherStudies studies={[summary, rain]} zh={false} />);
  expect(container.querySelectorAll('details.wx-inspection:not([open])')).toHaveLength(2);
  const coverage = /Station coverage · usable days by variable/;
  expect(screen.getAllByText(coverage)).toHaveLength(1);
  expect(screen.getByText(/Same station coverage as W1/)).toBeTruthy();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(/Mean temperature · W1/));
  fireEvent.click(screen.getByText(coverage));
  expect(screen.getByText(station.id)).toBeTruthy();
  expect(fetch).not.toHaveBeenCalled();
  rerender(<WeatherStudies studies={[summary, { ...rain, query: { ...rain.query, end_inclusive: '2025-02-01' } }]} zh={false} />);
  expect(screen.getAllByText(coverage)).toHaveLength(2);
  rerender(<WeatherStudies studies={[summary, rain]} zh={false} hideCharts />);
  expect(screen.queryByText('Weather station locations')).toBeNull();
});

it('distinguishes a county grid from a station and separates full-period values from partial bins', () => {
  const metrics = { daily_mean: 1, daily_sum_mm: 2, daily_n: 2, calendar_days: 2, missing_days: 0,
    partial_weeks: 1, edge_days: 2, n: 0, mean: null };
  const grid: StudyResult = { ...summary, query: { ...summary.query, variable: 'PRCP', grain: 'week' }, stations: [],
    series: [{ method: 'grid', label: 'QUEENS · NOAA nClimGrid-Daily', members: [],
      points: [{ date: '2024-12-30', value: null, contributors: 0, ids: [], count: null, derived: 0 }] }],
    rows: [{ label: 'QUEENS', lag: null, series: 0, metrics }] };
  expect(validStudies([grid])).toBe(true);
  for (const patch of [{ edge_days: 0 }, { daily_sum_mm: -1 }, { missing_days: 1 }, { calendar_days: 7 }]) {
    expect(validStudies([{ ...grid, rows: [{ ...grid.rows[0], metrics: { ...metrics, ...patch } }] }])).toBe(false);
  }
  expect(validStudies([{ ...grid, series: [{ ...grid.series[0], members: [{ id: station.id, distance_km: 1 }] }], stations: [station] }])).toBe(false);
  const { container } = render(<WeatherStudies studies={[grid]} zh={false} />);
  fireEvent.click(screen.getByText(/Precipitation · W1/));
  expect(screen.getByText(/County-area grid estimates/)).toBeTruthy();
  expect(container.querySelector('table[aria-label^="Full period"] th[title="daily_sum_mm"]')?.textContent).toBe('Usable days total (mm)');
  expect(container.querySelector('table[aria-label="Complete weeks"] th[title="daily_sum_mm"]')).toBeNull();
  expect(screen.queryByText(/Weather station locations/)).toBeNull();
});

it('preserves verified station provenance, district display name and distance origin', () => {
  const obs: StudyResult = { ...summary, stations: [{ ...station, network: 'NOAA NOS CO-OPS' }], distance_origin: 'landmark',
    series: [{ method: 'proxy', label: '204 · USW00000001', members: [{ id: station.id, distance_km: 4.2 }],
      points: [1, 2].map(day => ({ date: `2025-01-0${day}`, value: 0, contributors: 1, ids: [station.id], count: null, derived: 0 })) }] };
  expect(validStudies([obs])).toBe(true);
  expect(validStudies([{ ...obs, distance_origin: 'unknown' as 'landmark' }])).toBe(false);
  expect(validStudies([{ ...obs, stations: [{ ...station, network: 'invalid' as typeof station.network }] }])).toBe(false);
  render(<WeatherStudies studies={[obs]} zh={false} hideCharts />);
  expect(screen.getByText(/Station distances from · public landmark/)).toBeTruthy();
  expect(screen.getByText(/Bronx Community District 4/)).toBeTruthy();
  expect(screen.getByText(/4.2 km/).textContent).toContain('NOAA NOS CO-OPS');
});
