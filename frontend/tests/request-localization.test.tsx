// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { defaults } from '../src/analysis/scope';
import { rankedOptions } from '../src/analysis/problemFacet';
import { QueryResult } from '../src/components/QueryResult';
import { LineChart } from '../src/components/Trend';
import { Export } from '../src/components/Report';
import { setLanguage, useLanguage } from '../src/i18n';
import { SearchPage } from '../src/pages/Search';

const snapshot = {
  accepted: 1,
  coverage: { first: '2025-01-01', last: '2025-01-31' },
  edition: { verified: true, version: 'fixture', months: ['2025-01-01'], partial: [] },
};
const category = 'HEAT/HOT WATER';
const scope = { ...defaults(snapshot), category_label: category, status: 'Closed', borough: 'QUEENS', district: '412' };
const row = {
  request_id: '1', external_request_id: 'SYNTHETIC-1', status: 'Closed', category_label: category,
  agency_display_name: 'HPD', agency_code: 'HPD', administrative_area: 'QUEENS', district: 412,
  submission_channel: 'ONLINE', created_at: '2025-01-15T12:30:00', closed_at: null,
  problem_detail: null, detail_withheld: true,
};

function Workspace() {
  useLanguage();
  return <SearchPage v={scope} snapshot={snapshot} />;
}

afterEach(() => {
  cleanup();
  setLanguage('en');
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it('localizes request tables, statuses and unsubmitted filters without changing the cohort or making another request', async () => {
  const read = vi.fn(async (url: string) => Response.json(url.includes('/options')
    ? { statuses: ['Closed', 'Pending'], channels: ['ONLINE'], agencies: ['HPD'] }
    : url.includes('/facets') ? { items: [{ label: category, secondary: null, district: null, count: 1 }] }
    : { items: [row], next_cursor: null }));
  vi.stubGlobal('fetch', read);
  render(<Workspace />);
  await screen.findByText('SYNTHETIC-1');
  await screen.findByRole('option', { name: 'Pending' });
  fireEvent.change(screen.getByLabelText('Status'), { target: { value: 'Pending' } });
  const reads = read.mock.calls.length;
  const original = read.mock.calls.find(([url]) => url.includes('/requests?'))![0];
  expect(new URL(original, location.origin).searchParams.get('category_label')).toBe(category);
  act(() => setLanguage('zh-CN'));
  expect(screen.getByLabelText<HTMLSelectElement>('状态').value).toBe('Pending');
  expect(screen.getByLabelText<HTMLSelectElement>('行政区').value).toBe('QUEENS');
  expect(screen.getByLabelText<HTMLSelectElement>('社区辖区').value).toBe('412');
  expect(screen.getByText('更改尚未应用')).toBeTruthy();
  expect(screen.getByText('SYNTHETIC-1')).toBeTruthy();
  expect(screen.getByText('未公开')).toBeTruthy();
  const table = screen.getByRole('table');
  expect(table.textContent).toContain('供暖及热水');
  expect(table.textContent).toContain('已结案');
  expect(table.textContent).toContain('皇后区');
  expect(table.textContent).not.toContain('HEAT/HOT WATER');
  expect(table.textContent).toContain('2025-01-15 12:30:00');
  act(() => setLanguage('en'));
  expect(screen.getByLabelText<HTMLSelectElement>('Status').value).toBe('Pending');
  expect(table.textContent).toContain('Heat and hot water');
  expect(read).toHaveBeenCalledTimes(reads);
});

it('searches the canonical category and translated alias without merging source labels', () => {
  setLanguage('zh-CN');
  const facet = { total: 6, counts: new Map([[category, 2], ['Heat/Hot Water', 1], ['Other', 3]]) };
  expect(rankedOptions(facet, '', '供暖')).toEqual([[category, 2], ['Heat/Hot Water', 1]]);
  expect(rankedOptions(facet, '', 'heat')).toEqual([[category, 2], ['Heat/Hot Water', 1]]);
});

it('keeps the same selected calendar bucket and count while translating its accessible readout', () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  function Chart() {
    useLanguage();
    return <LineChart label="Trend snapshot" grain="daily" series={['2025-01-01', '2025-01-02'].map((start, index) => ({
      start, from: start, through: start, count: index + 7, partial: false,
    }))} />;
  }
  render(<Chart />);
  const slider = screen.getByRole('slider');
  fireEvent.keyDown(slider, { key: 'Home' });
  expect(slider.getAttribute('aria-valuetext')).toBe('Jan 1 · 7 requests');
  act(() => setLanguage('zh-CN'));
  expect(slider.getAttribute('aria-valuetext')).toBe('1月1日 · 7 条请求');
  expect(slider.getAttribute('aria-label')).toBe('趋势概览：查看时段');
  expect(slider.getAttribute('aria-valuenow')).toBe('1');
});

it('never writes localized CSV headers or category aliases into an export', async () => {
  setLanguage('zh-CN');
  const download = vi.fn((_blob: Blob) => 'blob:test');
  vi.stubGlobal('URL', { createObjectURL: download, revokeObjectURL: vi.fn() });
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
  render(<Export name="fixture" headers={['Problem category', 'Requests']} rows={[[category, 1]]} />);
  vi.useFakeTimers();
  try {
    fireEvent.click(screen.getByRole('button', { name: '导出 CSV' }));
    vi.runAllTimers();
  } finally { vi.useRealTimers(); }
  const [blob] = download.mock.calls[0];
  const text = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = reject;
    reader.readAsText(blob);
  });
  expect(text.replace(/^\uFEFF/, '')).toBe('"Problem category","Requests"\r\n"HEAT/HOT WATER","1"');
});

it('renders read failures in the selected language and keeps retry available', () => {
  setLanguage('zh-CN');
  const reload = vi.fn();
  render(<QueryResult query={{ state: { kind: 'unavailable', message: 'The database is unavailable or busy.' }, reload }}>
    {() => null}
  </QueryResult>);
  expect(screen.getByText('数据库暂不可用或正忙。')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(reload).toHaveBeenCalledTimes(1);
});
