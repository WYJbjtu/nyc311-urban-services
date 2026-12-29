// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { decode } from '../src/api/assistant';
import type { ProfileResult } from '../src/api/acs';
import { ProfileEvidence } from '../src/pages/AcsViews';

const span = { start: '2025-01-01', end_inclusive: '2026-11-30' };
const profile: ProfileResult = {
  id: 'A1', edition_sha256: 'b'.repeat(64), vintage: 'acs1_2025', notes: [],
  query: { ...span, vintage: 'auto', scale: 1000, denominator: null, boroughs: ['QUEENS'],
    metrics: ['rent'], districts: [], citywide: false, categories: [], agencies: [], exclude: [],
    associate: null, exposure: null },
  definitions: { rent: {label: 'Gross rent', source: 'B25064', unit: 'USD/month', universe: 'Cash rent'} },
  rows: [{ label: 'QUEENS', borough: 'QUEENS', geography: 'County', metrics: {rent: 1000, rent_moe: 50} }],
};
const reply = {
  status: 'success', answer: 'Example', parent: null, references: [], evidence: [], views: [],
  event_windows: { '311': span }, profiles: [profile],
  execution: {run_id: 'r', attempts: [], timeline: [], basis: {}, recovery: [], objectives: [],
    unanswered: [], completed: [], db_ms: 0, model_ms: 0, elapsed_ms: 1, verification_ms: 0, model: 'test', policy: 'observe'},
};
afterEach(cleanup);

it('checks multi-year evidence against its own accepted dates and renders the ACS vintage', () => {
  const { container } = render(<ProfileEvidence p={decode(reply).profiles![0]} zh={false} />);
  expect(container.textContent).toContain('2025 one-year');
  expect(container.textContent).toContain('2025 dollars');
  expect(() => decode({ ...reply, event_windows: { '311': { ...span, end_inclusive: '2026-10-31' } } })).toThrow();
  const district = { ...profile, query: { ...profile.query, districts: [401] } };
  expect(() => decode({ ...reply, profiles: [district] })).toThrow();
});
