// @vitest-environment jsdom
// @vitest-environment-options {"url":"http://127.0.0.1:18733/"}
import boundaries from '../public/geography/nyc-districts.geojson?raw';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';
import { replacement } from '../src/analysis/workspaceLinks';
import { transitLink } from '../src/api/transit';
import { setLanguage } from '../src/i18n';

function start(route = '') {
  history.replaceState(null, '', '/' + route);
  const paths: string[] = [];
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  const stats = { count: 45, closed: 45, eligible: 45, over_year: 0, missing_close: 0, negative: 0,
    other_status: 0, hours: 5, closed_percent: 100 };
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    switch (path.split('?')[0]) {
      case '/health': return Response.json({ status: 'ok' });
      case '/geography/nyc-districts.geojson': return new Response(boundaries);
      case '/api/v1/ai/capabilities': return Response.json({ configured: true, demo: false, model: 'deepseek-flash', provider: 'deepseek', resource_policy: 'observe' });
      case '/api/v1/ready': return Response.json({ database: 'reachable', schema_state: 'available', dataset: 'loaded' });
      case '/api/v1/dataset': return Response.json({ source_key: 'nyc-open-data:erm2-nwe9', accepted_count: 45,
        min_created_at: '2026-11-01T00:00:02', max_created_at: '2026-12-01T03:00:00',
        coverage: { status: 'verified', complete_months: ['2026-11-01'], partial_months: ['2026-12-01'] } });
      case '/api/v1/research/status': return Response.json({ datasets: [{ id: '311', edition: 'test', first: '2026-11-01', last: '2026-12-01', complete_through: '2026-11-30', notes: [] }] });
      case '/api/v1/atlas/regions': return Response.json({ total: stats, items: [{ ...stats, label: 'District 7', district: 407 }] });
      case '/api/v1/atlas/groups/areas': case '/api/v1/atlas/facets': return Response.json({ items: [] });
      case '/api/v1/transit/status': return Response.json({ default_date: '2026-11-03', feeds: [] });
      case '/api/v1/transit/search': return Response.json({ routes: [], places: [{ id: 'subway:S', name: 'Sample Station', borough: 'QUEENS', district: 407, mode: 'subway', routes: ['7'] }] });
      default: throw Error('Unexpected request');
    }
  }));
  render(<App />);
  return paths;
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); setLanguage('en'); history.replaceState(null, '', '/'); });

it('starts the research application on Assistant and keeps maintenance links secondary', async () => {
  const calls = start();
  expect(await screen.findByRole('heading', { level: 1, name: 'AI Assistant' })).toBeTruthy();
  const nav = within(screen.getByRole('navigation', { name: 'Primary' }));
  expect(nav.getAllByRole('link').map(a => a.textContent)).toEqual(['AI Assistant', 'Explore', 'Quick Analysis', 'Detailed Search']);
  expect(nav.getByRole('link', { name: 'Explore' }).getAttribute('href')).toBe('#/explore');
  fireEvent.click(screen.getByLabelText('Research & maintenance', { selector: 'summary' }));
  expect(screen.getByRole('link', { name: 'Data Status' }).getAttribute('href')).toBe('#/data-status');
  expect(screen.getByRole('link', { name: 'Database Lab' }).getAttribute('href')).toBe('#/database-lab');
  expect(calls.some(path => /geojson|boundaries|basemap|\/transit\/map|\/chat/.test(path))).toBe(false);
});

it('opens the original borough plate with five sources and retains state across language changes', async () => {
  const link = '#/explore?borough=QUEENS&from=2026-11-01&through=2026-11-30';
  const calls = start(link);
  const plate = await screen.findByLabelText('Schematic map of community districts', {}, { timeout: 3500 });
  expect(within(plate).getAllByRole('button')).toHaveLength(14);
  expect(screen.getByLabelText('Regional statistics').textContent).toContain('45');
  expect(screen.getByLabelText('Map legend')).toBeTruthy();
  const sources = within(screen.getByRole('group', { name: 'Data source' }));
  expect(sources.getAllByRole('button').map(button => button.textContent)).toEqual(['NYC 311', 'HPD housing', 'ACS census', 'Rental market', 'Weather']);
  expect(screen.queryByText(/Map Stops|Transit overlay|Transportation/)).toBeNull();
  fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'zh-CN' } });
  expect(plate.isConnected).toBe(true);
  expect(screen.getByLabelText('地图图例')).toBeTruthy();
  expect(location.hash).toBe(link);
  expect(calls.filter(path => path.includes('geojson'))).toHaveLength(1);
  expect(calls.some(path => /transit|chat/.test(path))).toBe(false);
});

it('keeps geographic bookmarks on Explore, excluding retired overlays and dedicated transit maps', () => {
  expect(replacement('')).toBe('#/explore');
  expect(replacement('metric=asking&borough=MANHATTAN&overlay=transit&route=1&view=network')).toBe('#/explore?metric=asking&borough=MANHATTAN');
  expect(replacement('metric=transit')).toBe('#/detailed-search?metric=transit');
  expect(replacement('view=network&route=7', true)).toBe('#/detailed-search?metric=transit&route=7');
  expect(replacement('metric=transit&view=live&station=subway%3AS')).toBe('#/quick-analysis?metric=transit&station=subway%3AS&view=live');
  expect(replacement('metric=transit&view=reliability&route=7')).toBe('#/quick-analysis?metric=transit&view=history&kind=reliability&route=7');
  expect(replacement('borough=BROOKLYN&district=302&area=BK0201')).toBe('#/quick-analysis?borough=BROOKLYN&district=302&area=BK0201');
});

it('keeps the separate regional analysis, permits verified place selection and does not fetch geometry', async () => {
  const calls = start('#/quick-analysis?view=region&borough=QUEENS&from=2026-11-01&through=2026-11-30');
  const panel = await screen.findByLabelText('Regional statistics', {}, { timeout: 3500 });
  expect(panel.textContent).toContain('45');
  expect(location.hash).toContain('#/quick-analysis?');
  const field = screen.getByLabelText('Find a public place or stop');
  fireEvent.focus(field);
  fireEvent.change(field, { target: { value: 'Sample' } });
  fireEvent.click(await screen.findByRole('option', { name: /Sample Station/ }));
  await waitFor(() => expect(location.hash).toContain('district=407'));
  expect(screen.getByLabelText<HTMLSelectElement>('Community district').value).toBe('407');
  expect(screen.getByRole('link', { name: 'Explore map' }).getAttribute('href')).toBe(
    '#/explore?borough=QUEENS&district=407&from=2026-11-01&through=2026-11-30');
  fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'zh-CN' } });
  expect(screen.getByDisplayValue('地区概览')).toBeTruthy();
  expect(location.hash).toContain('district=407');
  expect(calls.some(path => /geojson|boundaries|basemap|\/transit\/map|\/chat/.test(path))).toBe(false);
});

it('keeps commute edits after an in-tab legacy redirect and language switch', async () => {
  start('#/quick-analysis?view=region&borough=QUEENS');
  await screen.findByLabelText('Regional statistics');
  location.hash = '#/explore?metric=transit&origin=Flushing&destination=NYU+Tandon&time=08%3A00';
  const limit = await screen.findByLabelText<HTMLInputElement>('Limit (minutes)');
  fireEvent.change(limit, { target: { value: '85' } });
  expect(location.hash).toContain('#/quick-analysis?metric=transit');
  fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'zh-CN' } });
  expect(limit.isConnected).toBe(true);
  expect(limit.value).toBe('85');
});

it('routes old transit links to scoped non-map tasks without automatically contacting a live feed', () => {
  expect(replacement('metric=transit&view=ridership&route=B41&mode=bus')).toBe('#/quick-analysis?metric=transit&view=history&kind=bus&mode=bus&route=B41');
  expect(replacement('metric=transit&route=B41&mode=bus')).toBe('#/detailed-search?metric=transit&route=B41&mode=bus');
  expect(replacement('metric=transit&station=subway%3AS&token=other')).toBe('#/quick-analysis?metric=transit&nearby=subway%3AS');
  expect(transitLink({ origin: 'subway:A', destination: 'subway:B', max_transfers: 0, typical: false })).toBe('#/quick-analysis?metric=transit&origin=subway%3AA&destination=subway%3AB&max_transfers=0&typical=false');
});
