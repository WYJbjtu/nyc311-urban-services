// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { App } from '../src/App';

// HTTP fixtures are test-local; nothing here is a production data source.
const ready = { database: 'reachable', schema_state: 'available', dataset: 'loaded' };
const empty = { source_key: 'nyc-open-data:erm2-nwe9', accepted_count: 0, min_created_at: null, max_created_at: null };
const loaded = { ...empty, accepted_count: 4, min_created_at: '2024-02-01T03:00:00', max_created_at: '2024-03-01T11:00:00' };
const reply = (value: unknown, status = 200) => Response.json(value, { status });

function serve(read: (path: string, init: RequestInit) => Response | Promise<Response>) {
  const fetch = vi.fn((path: string, init: RequestInit) => {
    if (path === '/health') return Promise.resolve(reply({ status: 'ok' }));
    return Promise.resolve(read(path, init));
  });
  vi.stubGlobal('fetch', fetch);
  return fetch;
}

afterEach(() => {
  cleanup(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/');
});

it('distinguishes loading from confirmed empty, with four accessible desktop links', async () => {
  let deliver!: (response: Response) => void;
  serve(path => path === '/api/v1/ready' ? reply({ ...ready, dataset: 'empty' }) : new Promise(resolve => { deliver = resolve; }));
  render(<App />);
  expect(screen.getByText('Loading snapshot…')).toBeTruthy();
  expect(screen.queryByText('0')).toBeNull();
  const nav = within(screen.getByRole('navigation', { name: 'Primary' }));
  expect(nav.getAllByRole('link').map(a => a.textContent)).toEqual(['Explore', 'Quick Analysis', 'Detailed Search', 'Database Lab']);
  await waitFor(() => expect(deliver).toBeTypeOf('function'));
  await act(async () => deliver(reply(empty)));
  expect(screen.getByText('Local snapshot is empty')).toBeTruthy();
  expect(screen.getByText('0')).toBeTruthy();
  fireEvent.click(nav.getByRole('link', { name: 'Quick Analysis' }));
  await screen.findByRole('heading', { name: 'Quick Analysis' });
  expect(document.activeElement).toBe(screen.getByRole('main'));
  expect(nav.getByRole('link', { name: 'Quick Analysis' }).getAttribute('aria-current')).toBe('page');
  expect(screen.getByText('No accepted requests')).toBeTruthy();
  expect((screen.getByLabelText('Date range') as HTMLSelectElement).disabled).toBe(true);
});

it.each([
  [503, { database: 'reachable', schema_state: 'unavailable', dataset: 'unknown' }, 'The snapshot schema is unavailable.'],
  [503, { database: 'unavailable', schema_state: 'unknown', dataset: 'unknown' }, 'The database is unavailable or busy.'],
  [500, {}, 'Could not read the snapshot.'],
] as const)('handles readiness failure and manual retry (%s)', async (status, body, message) => {
  let failed = true;
  const fetch = serve(path => path === '/api/v1/ready'
    ? failed ? reply(body, status) : reply(ready) : reply(empty));
  render(<App />);
  await screen.findByText(message);
  expect(screen.getByText('API online')).toBeTruthy();
  expect(screen.queryByText('0')).toBeNull();
  expect(fetch.mock.calls.map(([path]) => path)).not.toContain('/api/v1/dataset');
  failed = false; fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  await screen.findByText('Local snapshot is empty');
});

it('uses coverage, exact citywide facet counts and shared filters across views', async () => {
  window.history.replaceState(null, '', '#/quick-analysis');
  const fetch = serve(path => {
    if (path === '/api/v1/ready') return reply(ready);
    if (path === '/api/v1/dataset') return reply(loaded);
    return reply({ items: path.includes('start=2024-02-24') ? [] : [
      { category_label: 'Synthetic topic', request_count: 2 }, { category_label: null, request_count: 2 },
    ], truncated: false });
  });
  render(<App />);
  await screen.findByRole('option', { name: 'Synthetic topic — 2' });
  expect(fetch.mock.calls.map(([path]) => path)).toContain('/api/v1/analytics/agency-category?start=2024-02-01&end=2024-03-02');
  expect(screen.getByRole('option', { name: 'All problems — 4' })).toBeTruthy();
  const problem = () => screen.getByLabelText('Problem category') as HTMLSelectElement;
  fireEvent.change(problem(), { target: { value: 'Synthetic topic' } });
  fireEvent.change(screen.getByLabelText('Date range'), { target: { value: '7' } });
  await screen.findByRole('option', { name: 'Synthetic topic — 0' });
  expect(screen.getByText('No requests for the selected category in this range.')).toBeTruthy();
  const calls = fetch.mock.calls.length;
  fireEvent.change(screen.getByLabelText('Borough'), { target: { value: 'QUEENS' } });
  await screen.findByText('Borough category counts are unavailable.');
  fireEvent.click(screen.getByRole('button', { name: 'Trends' }));
  expect(screen.getByText('The current report does not support a borough filter.')).toBeTruthy();
  expect(problem().value).toBe('Synthetic topic');
  expect(screen.getByLabelText<HTMLSelectElement>('Date range').value).toBe('7');
  expect(fetch.mock.calls.length).toBe(calls);
});

it('aborts obsolete reads; a late citywide response cannot replace an unavailable borough facet', async () => {
  window.history.replaceState(null, '', '#/quick-analysis');
  let deliver!: (response: Response) => void;
  let signal: AbortSignal | null | undefined;
  serve((path, init) => {
    if (path === '/api/v1/ready') return reply(ready);
    if (path === '/api/v1/dataset') return reply(loaded);
    signal = init.signal;
    return new Promise(resolve => { deliver = resolve; });
  });
  render(<App />);
  await waitFor(() => expect(deliver).toBeTypeOf('function'));
  fireEvent.change(screen.getByLabelText('Borough'), { target: { value: 'BRONX' } });
  await screen.findByText('Borough category counts are unavailable.');
  expect(signal?.aborted).toBe(true);
  await act(async () => deliver(reply({ items: [], truncated: false })));
  expect(screen.queryByRole('option', { name: 'All problems — 0' })).toBeNull();
});
