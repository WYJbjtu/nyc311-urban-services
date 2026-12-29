// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { TransitFlows } from '../src/components/TransitFlows';
import { setLanguage } from '../src/i18n';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); setLanguage('en'); });

it('requests one directional estimate only on submit and switches weekday and language locally', async () => {
  const pairs: URLSearchParams[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const { pathname, searchParams: params } = new URL(url, location.href);
    if (pathname.endsWith('/transit/search')) {
      const name = params.get('q')!;
      return Response.json({ places: [{ name, mode: 'subway', id: 'subway:' + name[0], routes: ['1'] }], routes: [] });
    }
    if (!pathname.endsWith('/transit/flows')) throw Error('unexpected query');
    pairs.push(params);
    return Response.json({ source: 'y2qv-fytt', month: '2025-01', origin: '1', destination: '2',
      names: { origin: 'Alpha', destination: 'Beta' }, static_edition: 'fixture', retrieved: '2026-10-01T01:22:00Z',
      rows: [{ day: 'Tuesday', hour: 17, average: 8.625 }, { day: 'Monday', hour: 8, average: 0 }] });
  }));
  render(<TransitFlows />);
  fireEvent.click(screen.getByText('Estimated subway flows between two stations'));
  for (const [label, name] of [['Origin station', 'Alpha'], ['Destination station', 'Beta']]) {
    const input = screen.getByLabelText(label);
    fireEvent.focus(input);
    fireEvent.change(input, { target: { value: name } });
    fireEvent.click(await screen.findByRole('option', { name: new RegExp(name) }));
  }
  fireEvent.change(screen.getByLabelText('Trip month'), { target: { value: '2025-01' } });
  expect(pairs).toHaveLength(0);
  fireEvent.click(screen.getByText('Look up flows'));
  await screen.findByText('8.625');
  expect(['month', 'origin', 'destination'].map(key => pairs[0].get(key))).toEqual(['2025-01', 'subway:A', 'subway:B']);
  fireEvent.change(screen.getByLabelText('Day of week'), { target: { value: 'Monday' } });
  expect(screen.getAllByText('—')).toHaveLength(23);
  expect(screen.getByText('0')).toBeTruthy();
  act(() => setLanguage('zh-CN'));
  expect((screen.getByLabelText('星期') as HTMLSelectElement).value).toBe('Monday');
  expect((screen.getByLabelText('出发站') as HTMLInputElement).value).toBe('Alpha');
  expect(screen.getByText('0')).toBeTruthy();
  expect(pairs).toHaveLength(1);
  fireEvent.change(screen.getByLabelText('出行月份'), { target: { value: '2025-02' } });
  expect(screen.queryByText('0')).toBeNull();
  expect(pairs).toHaveLength(1);
});
