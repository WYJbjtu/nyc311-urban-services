import { describe, expect, it, vi } from 'vitest';
import { decodeSnapshot } from '../src/api/snapshot';
import { preset, windowFor } from '../src/analysis/dates';
import { decodeCityFacet, rankedOptions, readProblemFacet } from '../src/analysis/problemFacet';

// Isolated synthetic cases only. No test data is imported by the application.
const coverage = { first: '2024-02-27T14:30:00', last: '2024-03-01T10:15:47.123456' };
const metadata = { source_key: 'nyc-open-data:erm2-nwe9', accepted_count: 2,
  min_created_at: coverage.first, max_created_at: coverage.last };

describe('source calendar windows', () => {
  it('clips presets to observed calendar dates and includes the last partial day', () => {
    const range = preset(coverage, 30);
    expect(range).toEqual({ from: '2024-02-27', through: '2024-03-01' });
    expect(windowFor(range, coverage)).toEqual({ start: '2024-02-27', end: '2024-03-02' });
  });
  it('counts days across a DST boundary without changing source wall times', () => {
    expect(preset({ ...coverage, last: '2024-03-12T01:15:00' }, 7).from).toBe('2024-03-06');
  });
  it('rejects invalid, reversed, out-of-coverage and over-budget dates', () => {
    for (const [from, through] of [['2024-02-30', '2024-03-01'], ['2024-03-01', '2024-02-29'],
      ['2024-01-01', '2024-02-28'], ['2024-02-27', '2024-03-02']]) {
      expect(windowFor({ from, through }, coverage)).toBeNull();
    }
    const long = { first: '2024-01-01T00:00:00', last: '2025-01-01T12:00:00' };
    expect(windowFor({ from: '2024-01-01', through: '2024-12-31' }, long)?.end).toBe('2025-01-01');
    expect(windowFor({ from: '2024-01-01', through: '2025-01-01' }, long)).toBeNull();
  });
});

it('distinguishes undated facts from empty or invalid metadata', () => {
  expect(decodeSnapshot(metadata)).toEqual({ accepted: 2, coverage });
  expect(decodeSnapshot({ ...metadata, min_created_at: null, max_created_at: null }).coverage).toBeNull();
  for (const changes of [{ accepted_count: '0' }, { accepted_count: 0 }, { source_key: 'other' },
    { min_created_at: null }, { max_created_at: '2024-03-01T10:15:47Z' },
    { max_created_at: '2024-04-31T10:00:00' }]) {
    expect(() => decodeSnapshot({ ...metadata, ...changes })).toThrow();
  }
});

it('ranks only a complete exact cohort; preserves absent selections and null versus literal labels', () => {
  const group = (category_label: string | null, request_count: number) => ({ category_label, request_count });
  const items = [group('Beta', 2), group('Alpha', 1), group('Alpha', 1), group(null, 3), group('UNKNOWN', 1)];
  const facet = decodeCityFacet({ items, truncated: false });
  expect(facet.total).toBe(8);
  expect(rankedOptions(facet, 'Old', '')).toEqual([['Alpha', 2], ['Beta', 2], ['UNKNOWN', 1], ['Old', 0]]);
  expect(rankedOptions(facet, 'Old', 'BET')).toEqual([['Beta', 2], ['Old', 0]]);
  expect(() => decodeCityFacet({ items, truncated: true })).toThrow('truncated');
});

it('never sends a citywide query for a borough facet', async () => {
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch);
  try {
    await expect(readProblemFacet('QUEENS', '2024-01-01', '2024-02-01', new AbortController().signal)).rejects.toThrow('Borough');
    expect(fetch).not.toHaveBeenCalled();
  } finally { vi.unstubAllGlobals(); }
});
