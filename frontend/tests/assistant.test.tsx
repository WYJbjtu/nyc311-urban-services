// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { setLanguage } from '../src/i18n';
import { afterEach, expect, it, vi } from 'vitest';
import { Assistant } from '../src/pages/Assistant';
import { Findings } from '../src/pages/Findings';
import { decode, navigation, type Evidence, type Reply, type Row } from '../src/api/assistant';

const version = 'a'.repeat(32);
const snapshot = { accepted: 9, coverage: { first: '2025-09-01', last: '2025-10-31' },
  edition: { verified: true, months: ['2025-09-01', '2025-10-01'], partial: [], version } };
const capability = { configured: true, demo: false, provider: 'deepseek', model: 'deepseek-flash', resource_policy: 'observe' };
const query = { start: '2025-09-01', end_inclusive: '2025-10-31', boroughs: ['BRONX'], districts: [201],
  categories: ['Synthetic & exact'], exclude: [], agencies: [], closure: false, top: null, group_by: ['month'], all_categories_base: false };
const row: Row = { labels: ['2025-09-01'], count: 3, base: 9, share: 33.33, rank: 2, closed: null, eligible: null,
  hours: null, closed_percent: null, delta: null, ratio: null, change: null, before: null, after: null };
const evidence: Evidence = { id: 'E1', dataset: 'nyc-open-data:erm2-nwe9', edition: version, query, coverage: 'complete',
  rows: [row, { ...row, labels: ['2025-10-01'], count: 6, rank: 1, delta: 3, change: 100, share: 66.67 }],
  total: 9, reused: false, truncated: false, ties_cut: false, contrast: null };
const reply: Reply = { answer: '九月到十月，报告数量增加了。', status: 'success', evidence: [evidence],
  parent: 'c'.repeat(64), pending: null, references: ['E1.1.count'], views: [{ source: 'E1', kind: 'line', metric: 'count' }],
  execution: { run_id: 'x', model: 'deepseek-flash', conversation_id: 'c', turn_id: 't', tool_calls: 1, model_calls: 2,
    elapsed_ms: 230, db_ms: 200, model_ms: 12, input_tokens: null, output_tokens: null, estimated_usd: null,
    verification_ms: 120, attempts: [], cache_hit_tokens: null, cache_miss_tokens: null, policy: 'observe', outcome: 'normal_success',
    failure: null, fallback: false, revisions: 0, reused_tools: 0, basis: {}, objectives: ['time'], completed: ['time'], unanswered: [],
    timeline: [{ tool: 'aggregate', dimensions: ['month'], batch: 1, status: 'complete', tool_ms: 200 }], recovery: [] } };
function stream(r: unknown = reply) { return new Response(`{"progress":"initial"}\n${JSON.stringify(r)}\n`); }
const show = () => render(<Assistant capability={capability} snapshot={snapshot} />);
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const send = (message: string) => {
  fireEvent.change(screen.getByRole('textbox'), { target: { value: message } }); click('Send');
};
afterEach(() => { cleanup(); setLanguage('en'); vi.unstubAllGlobals(); });

it('shows the selected effort and counts reasoning inside output, including unknown usage', async () => {
  const execution = { ...reply.execution, reasoning: 'high', output_tokens: 67, reasoning_tokens: 42 };
  vi.stubGlobal('fetch', async () => stream({ ...reply, execution }));
  render(<Assistant capability={{ ...capability, model: 'deepseek-v4-pro', reasoning: 'high' }} snapshot={snapshot} />);
  expect(screen.getByText(/deepseek-v4-pro · observe · thinking high/)).toBeTruthy();
  send('Why?');
  expect(await screen.findByText(/67 out \(including 42 reasoning\)/)).toBeTruthy();
  for (const bad of [{ reasoning: 'auto' }, { reasoning_tokens: -1 }, { reasoning_tokens: 68 }]) {
    expect(() => decode({ ...reply, execution: { ...execution, ...bad } })).toThrow();
  }
  expect(decode({ ...reply, execution: { ...execution, reasoning_tokens: null } }).execution.reasoning_tokens).toBeNull();
});

it('discloses the paid research route before submitting a question', () => {
  render(<Assistant capability={{ ...capability, adaptive: true, reasoning: 'disabled' }} snapshot={snapshot} />);
  expect(screen.getByText(/Adaptive: may switch to Thinking or Deep Analysis/)).toBeTruthy();
});

it('switches only the next turn, without starting a new conversation or submitting on select', async () => {
  const post = vi.fn(async () => stream()); vi.stubGlobal('fetch', post);
  render(<Assistant capability={{ ...capability, profile: 'fast' }} snapshot={snapshot} />);
  const selector = screen.getByRole('combobox', { name: 'Model' }) as HTMLSelectElement;
  expect(selector.value).toBe('fast');
  expect(Array.from(selector.options, o => o.value)).toEqual(['fast', 'thinking', 'deep', 'adaptive']);
  send('Total?'); await screen.findByText(reply.answer);
  fireEvent.change(selector, { target: { value: 'deep' } });
  expect(screen.getByText(/deepseek-v4-pro · observe · thinking high/)).toBeTruthy();
  expect(post).toHaveBeenCalledTimes(1);
  send('Why?'); await waitFor(() => expect(screen.getAllByText(reply.answer)).toHaveLength(2));
  const calls = vi.mocked(fetch).mock.calls;
  expect(JSON.parse(calls[1][1]!.body as string)).toEqual({ message: 'Why?', profile: 'deep', parent: reply.parent, language: 'en' });
  expect(calls[0][1]!.headers).toEqual(calls[1][1]!.headers);
  fireEvent.change(selector, { target: { value: 'adaptive' } });
  expect(screen.getByText(/Adaptive: may switch/)).toBeTruthy();
});

it('distinguishes assumptions from measured calculator inputs and validates their provenance', async () => {
  const example = { id: 'C1', op: 'percent', args: [2, 10], values: [2, 10], value: 20 };
  const derived = { id: 'C2', op: 'subtract', args: ['E1.2.count', 'E1.1.count'], values: [6, 3], value: 3 };
  const body = { ...reply, answer: 'Illustration', calculations: [example, derived] };
  vi.stubGlobal('fetch', async () => stream(body)); show(); send('Calculate');
  await screen.findByText(/Supplied or illustrative inputs/);
  expect(screen.getByText(/Observed cells/).textContent).toContain('E1.2.count');
  expect(screen.getByText('percent (2, 10) = 20%')).toBeTruthy();
  for (const bad of [{ ...example, value: Infinity }, { ...derived, values: [5, 3] }, { ...derived, args: ['E3.2.count', 'E1.1.count'] }]) {
    expect(() => decode({ ...body, calculations: [bad] })).toThrow();
  }
  expect(() => decode({ ...body, execution: { ...body.execution, profile: 'free-text' } })).toThrow();
});

it('shows verified coverage only and does not fill calendar gaps', () => {
  const { rerender } = show();
  const note = () => screen.getByLabelText('Dataset coverage').textContent;
  expect(note()).toContain('Complete months: 2025-09 to 2025-10');
  const edition = { ...snapshot.edition, months: ['2025-01-01', '2025-03-01'], partial: ['2024-12-01'] };
  rerender(<Assistant capability={capability} snapshot={{ ...snapshot, edition }} />);
  expect(note()).toContain('2025-01, 2025-03'); expect(note()).toContain('Partial: 2024-12');
  rerender(<Assistant capability={capability} snapshot={{ ...snapshot, edition: { ...edition, verified: false } }} />);
  expect(note()).toBe('Coverage not yet verified');
});

it('sends only opaque memory, the language preference and a question, rendering a narrative, chart and collapsed sources', async () => {
  const post = vi.fn(async () => stream()); vi.stubGlobal('fetch', post); show(); send('几月？');
  expect((await screen.findByText(reply.answer)).closest('[lang]')?.getAttribute('lang')).toBe('zh');
  expect(screen.getByRole('img').getAttribute('aria-label')).toContain('month');
  expect(document.querySelector('details')?.open).toBe(false);
  expect(screen.getByText(/Batch 1/).textContent).toContain('aggregate');
  send('Why?'); await screen.findAllByText(reply.answer);
  expect(JSON.parse(vi.mocked(fetch).mock.calls[1][1]!.body as string)).toEqual({ message: 'Why?', parent: reply.parent, language: 'en' });
  expect(vi.mocked(fetch).mock.calls[0][0]).toBe('/api/v1/ai/chat');
});

it('switches the interface without restarting the thread, changing the draft, or rewriting earlier prose', async () => {
  const post = vi.fn(async () => stream({ ...reply, answer: 'Earlier answer.' }));
  vi.stubGlobal('fetch', post);
  render(<Assistant capability={{ ...capability, profile: 'fast' }} snapshot={snapshot} />);
  send('几月？');
  await screen.findByText('Earlier answer.');
  const field = screen.getByRole('textbox') as HTMLTextAreaElement;
  const prompt = 'Please answer in English: 现在呢？';
  fireEvent.change(field, { target: { value: prompt } });
  fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'thinking' } });
  act(() => setLanguage('zh-CN'));
  expect(post).toHaveBeenCalledTimes(1);
  expect(screen.getByText('Earlier answer.')).toBeTruthy();
  expect(screen.getByText('几月？')).toBeTruthy();
  expect(screen.getByLabelText('继续追问')).toBe(field);
  expect(field.value).toBe(prompt);
  expect(screen.getByRole('img').getAttribute('aria-label')).toContain('月');
  expect(screen.getByText('新建对话')).toBeTruthy();
  click('发送');
  await waitFor(() => expect(screen.getAllByText('Earlier answer.')).toHaveLength(2));
  const calls = vi.mocked(fetch).mock.calls;
  expect(JSON.parse(calls[1][1]!.body as string)).toEqual({ message: prompt, profile: 'thinking', parent: reply.parent, language: 'zh-CN' });
  expect(calls[0][1]!.headers).toEqual(calls[1][1]!.headers);
});

it('does not substitute a broader scope, invalid district or unverified edition in links', () => {
  expect(navigation(evidence, 'quick-analysis', snapshot)).toContain('district=201');
  expect(navigation(evidence, 'detailed-search', snapshot)).toContain('district=201');
  expect(navigation(evidence, 'explore', snapshot)).toBeNull();
  expect(navigation(evidence, 'javascript:alert(1)', snapshot)).toBeNull();
  expect(navigation({ ...evidence, edition: 'bad' }, 'quick-analysis', snapshot)).toBeNull();
  expect(navigation({ ...evidence, coverage: 'partial' }, 'detailed-search', snapshot)).toBeNull();
  for (const patch of [{ districts: [405] }, { exclude: ['A'] }, { agencies: ['NYPD'] }, { boroughs: ['BRONX', 'QUEENS'] }]) {
    expect(navigation({ ...evidence, query: { ...query, ...patch } }, 'quick-analysis', snapshot)).toBeNull();
  }
});

it('validates graphics and disallows HTML and invented metrics as instructions', async () => {
  for (const patch of [{ metric: 'html' }, { kind: 'map' }, { source: 'E2' }, { kind: 'grouped' }]) {
    expect(decode({ ...reply, views: [{ ...reply.views[0], ...patch }] }).views).toEqual([]);
  }
  vi.stubGlobal('fetch', async () => stream({ ...reply, answer: '<script>not code</script>' })); show(); send('explain');
  await screen.findByText('<script>not code</script>'); expect(document.querySelector('script')).toBeNull();
});

it('renders verified monthly counts as bars in chronological order when requested', () => {
  const views = [{ ...reply.views[0], kind: 'bar' }];
  const result = decode({ ...reply, views });
  expect(result.views).toEqual(views);
  render(<Findings snapshot={null} reply={result} />);
  expect(Array.from(document.querySelectorAll('.ai-bars span:first-child'), el => el.textContent)).toEqual(['2025-09-01', '2025-10-01']);
  expect(Array.from(document.querySelectorAll('.ai-bars b'), el => el.textContent)).toEqual(['3', '6']);
  expect(document.querySelector('.ai-plot')).toBeNull();
});

it('applies the same calendar and coverage checks to bars and lines', () => {
  const views = [reply.views[0], { ...reply.views[0], kind: 'bar' }];
  const checked = (patch: Partial<Evidence>) => decode({ ...reply, views, evidence: [{ ...evidence, ...patch }] }).views;
  expect(checked({ coverage: 'partial' })).toEqual([]);
  expect(checked({ truncated: true })).toEqual([]);
  expect(checked({ rows: [row, { ...evidence.rows[1], delta: null }] })).toEqual([]);
  const series = (grain: string, first: string, second: string) => checked({
    query: { ...query, start: '2025-01-01', group_by: [grain] },
    rows: [{ ...row, labels: [first] }, { ...evidence.rows[1], labels: [second] }],
  });
  expect(series('day', '2025-02-28', '2025-03-01')).toEqual(views);
  expect(series('week', '2025-01-06', '2025-01-13')).toEqual(views);
  expect(series('quarter', '2025-01-01', '2025-04-01')).toEqual(views);
  expect(series('month', '2025-01-01', '2025-03-01')).toEqual([]);
  expect(series('month', '2025-02-01', '2025-01-01')).toEqual([]);
  expect(series('month', '2025-01-01', '2025-01-01')).toEqual([]);
  expect(series('month', '2025-01-02', '2025-02-01')).toEqual([]);
  expect(series('day', '2025-02-29', '2025-03-01')).toEqual([]);
  expect(series('week', '2025-01-07', '2025-01-14')).toEqual([]);
  expect(series('quarter', '2025-02-01', '2025-05-01')).toEqual([]);
  expect(series('month', '2025-10-01', '2025-11-01')).toEqual([]);
  expect(series('borough', 'BRONX', 'QUEENS')).toEqual([views[1]]);
});

it('renders rectangular prose comparisons as scrollable tables, without evaluating markup', async () => {
  const answer = 'Shares\n\n| Area | Share |\n|---|---:|\n| Bronx | 4% |\n| <img> | 2% |';
  vi.stubGlobal('fetch', async () => stream({ ...reply, answer, views: [] })); show(); send('table');
  await screen.findByText('Shares');
  expect(document.querySelectorAll('.ai-answer .ai-scroll tbody tr')).toHaveLength(2);
  expect(document.querySelector('.ai-answer img')).toBeNull();
  expect(screen.getByText('<img>').tagName).toBe('TD');
});

it('rejects gaps as lines, impossible percentages, incorrect editions and malformed counts', () => {
  const bad = (e: Partial<Evidence>) => decode({ ...reply, evidence: [{ ...evidence, ...e }] });
  expect(bad({ rows: [row, { ...row, labels: ['2025-10-01'] }] }).views).toEqual([]);
  expect(() => bad({ rows: [{ ...row, share: 130 }] })).toThrow();
  expect(() => bad({ rows: [{ ...row, count: -1 }] })).toThrow();
  expect(() => bad({ edition: '' })).toThrow();
  expect(() => bad({ coverage: 'unavailable' })).toThrow();
});

it('lets the user revise an example without a paid call', () => {
  const post = vi.fn(); vi.stubGlobal('fetch', post); show();
  fireEvent.click(screen.getByText('Meet the boroughs'));
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toContain('borough');
  expect(post).not.toHaveBeenCalled();
});

it('shows only progress until a complete validated reply arrives', async () => {
  const body = new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode('{"progress":"calculate","answer":"19"}\n')); } });
  vi.stubGlobal('fetch', async () => new Response(body)); show(); send('Compare');
  await screen.findByText(/Calculating differences/); expect(screen.queryByText('19')).toBeNull();
});

it('cancels without double submit and restores the draft', async () => {
  const post = vi.fn((_url: string, init: RequestInit) => new Promise((_, reject) => init.signal!.addEventListener('abort', () => reject(Error()))));
  vi.stubGlobal('fetch', post); show(); send('investigate');
  expect((screen.getByLabelText('Model') as HTMLSelectElement).disabled).toBe(true);
  click('Cancel');
  await waitFor(() => expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('investigate'));
  expect(post).toHaveBeenCalledTimes(1); expect(post.mock.calls[0][1].signal!.aborted).toBe(true);
});

it('retries a failed relative request from the original parent', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(stream()).mockResolvedValueOnce(stream({ ...reply,
    status: 'provider_failure', parent: 'f'.repeat(64), answer: 'Try again' })).mockResolvedValueOnce(stream()));
  show(); send('October'); await screen.findByText(reply.answer); send('prior month'); await screen.findByText('Try again'); click('Retry');
  await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalledTimes(3));
  expect(vi.mocked(fetch).mock.calls[1][1]!.body).toEqual(vi.mocked(fetch).mock.calls[2][1]!.body);
});

it('clarification roundtrips and reset drops the parent and changes conversation', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(stream({ ...reply, status: 'clarify', pending: { slot: 'area' } }))
    .mockResolvedValueOnce(stream()).mockResolvedValueOnce(stream()));
  show(); send('District four'); await screen.findByLabelText('Clarify your question'); send('Brooklyn');
  await screen.findByLabelText('Ask a follow-up'); click('New conversation'); send('change topic');
  await screen.findByText(reply.answer);
  const calls = vi.mocked(fetch).mock.calls;
  expect(JSON.parse(calls[1][1]!.body as string).parent).toBe(reply.parent);
  expect(JSON.parse(calls[2][1]!.body as string).parent).toBeNull();
  expect(calls[0][1]!.headers).not.toEqual(calls[2][1]!.headers);
});

it('labels clipped weeks and does not describe a district-only series as NYC', async () => {
  const weekly = { ...evidence, query: { ...query, start: '2025-09-02', end_inclusive: '2025-09-10', group_by: ['week'], boroughs: [] },
    rows: [row, { ...evidence.rows[1], labels: ['2025-09-08'] }] };
  vi.stubGlobal('fetch', async () => stream({ ...reply, evidence: [weekly] })); show(); send('weekly');
  await screen.findByText(/Monday labels/);
  expect(document.querySelector('figcaption')?.textContent).toContain('Bronx Community District 1');
  expect(document.querySelector('figcaption')?.textContent).not.toContain('Reported district 201');
  expect(document.querySelector('figcaption')?.textContent).not.toContain('NYC');
});

it('validates local composition bases and grouped-bar series, rejects duplicate keys', async () => {
  const groups = { ...evidence, query: { ...query, group_by: ['borough', 'category'] },
    rows: [{ ...row, labels: ['BRONX', 'Mold'] }, { ...row, labels: ['QUEENS', 'Noise'] }] };
  const body = { ...reply, evidence: [groups], views: [{ source: 'E1', kind: 'composition', metric: 'share' },
    { source: 'E1', kind: 'grouped', metric: 'count' }, { source: 'E1', kind: 'composition', metric: 'count' }] };
  expect(decode(body).views.length).toBe(2);
  expect(decode({ ...body, evidence: [{ ...groups, rows: [...groups.rows, groups.rows[0]] }] }).views).toEqual([]);
  expect(decode({ ...body, evidence: [{ ...groups, rows: [groups.rows[0], { ...groups.rows[1], base: 23 }] }] }).views.length).toBe(1);
  vi.stubGlobal('fetch', async () => stream(body)); show(); send('compare');
  await screen.findByText(/Gray = share/);
  expect(document.querySelectorAll('.ai-stack').length).toBe(2);
  expect(document.querySelectorAll('.ai-bars').length).toBe(2);
});

it('keeps uncited standalone queries out of primary visuals and validates them before export', () => {
  const extra = { ...evidence, id: 'E2' };
  const body = { ...reply, supporting: [extra], visuals: ['E2'], views: [] };
  const parsed = decode(body);
  expect(parsed.supporting).toEqual([extra]);
  expect(decode({ ...body, status: 'clarify' }).supporting).toEqual([]);
  expect(() => decode({ ...body, supporting: [evidence] })).toThrow();
  expect(() => decode({ ...body, supporting: [{ ...extra, total: -1 }] })).toThrow();
  expect(() => decode({ ...body, place_names: { E1: 42 } })).toThrow();
  setLanguage('zh-CN');
  render(<Findings snapshot={null} reply={parsed} language="zh-CN" />);
  expect(document.querySelector('.ai-figure')).toBeNull();
  expect(document.querySelector('.ai-sources details')?.textContent).toContain('本轮其他查询（未引用）');
});

it('compares compatible local shares only, without mixing different periods or category selections', () => {
  const local = (id: string, district: number, count: number) => ({ ...evidence, id, total: count,
    query: { ...query, districts: [district], group_by: ['category'], all_categories_base: true },
    rows: [{ ...row, labels: query.categories, count, share: count / 9 * 100 }] });
  const a = local('E1', 201, 1), b = local('E2', 202, 2);
  const view = (other: typeof b) => <Findings snapshot={null} reply={decode({ ...reply, answer: 'Area comparison',
    evidence: [a, other], visuals: ['E1', 'E2'], place_names: { E1: 'Community Center' }, views: [] })} />;
  const { rerender } = render(view(b));
  expect(document.querySelector('.ai-comparison th.num')?.textContent).toContain('Community Center');
  expect(document.querySelector('.ai-comparison')?.textContent).toContain('Bronx Community District 2');
  expect(document.querySelector('.ai-comparison')?.textContent).toContain('22%');
  for (const change of [{ start: '2025-09-10' }, { categories: ['Other'] }, { all_categories_base: false }]) {
    rerender(view({ ...b, query: { ...b.query, ...change } }));
    expect(document.querySelector('.ai-comparison')).toBeNull();
  }
});

it('uses the pre-cut numerator rather than summing visible shares in a selected-category comparison', () => {
  const selected = { ...evidence, query: { ...query, group_by: ['category'], all_categories_base: true,
    categories: ['Mold', 'Noise', 'Street Condition'] }, truncated: true, total: 8,
    rows: [{ ...row, labels: ['Mold'] }, { ...row, labels: ['Noise'], count: 2, share: 22.22 }] };
  const result = decode({ ...reply, answer: 'Details', evidence: [selected], visuals: ['E1'], views: [] });
  render(<Findings snapshot={null} reply={result} />);
  expect(document.querySelector('.ai-subtotal')?.textContent).toContain('89%');
});

it('keeps paired denominator and signs visible; never broadens into a single-period link', async () => {
  const pair: Evidence = { ...evidence, before_total: 15, query: { ...query, group_by: ['category'], baseline: { start: '2025-07-01', end_inclusive: '2025-08-31' } },
    rows: [{ ...row, labels: ['Mold'], before: 12, before_base: 15, delta: -9, net: -6, contribution: 150 },
      { ...row, labels: ['Noise'], count: 6, before: 3, before_base: 15, delta: 3, net: -6, contribution: -50 }] };
  const body = { ...reply, answer: 'Comparison', evidence: [pair], views: [{ source: 'E1', kind: 'table', metric: 'contribution' }] };
  expect(decode(body).views).toHaveLength(1);
  expect(() => decode({ ...body, evidence: [{ ...pair, rows: [{ ...pair.rows[0], net: 2 }] }] })).toThrow();
  expect(navigation(pair, 'quick-analysis', snapshot)).toBeNull();
  vi.stubGlobal('fetch', async () => stream(body)); show(); send('compare');
  await screen.findByText(/Net -6/); expect(screen.getAllByText('-50%').length).toBeGreaterThan(0);
});

it('distinguishes recovery and proposes an editable, not auto-sent, next step', async () => {
  const post = vi.fn(async () => stream({ ...reply, answer: 'Recovered answer', follow_up: 'How did that change?',
    execution: { ...reply.execution, outcome: 'recovered_success' } }));
  vi.stubGlobal('fetch', post); show(); send('compare'); await screen.findByText('Recovered');
  click('How did that change?'); expect(post).toHaveBeenCalledTimes(1);
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('How did that change?');
});

it('renders share levels and percentage-point deltas with distinct units and complete inputs', async () => {
  const change: Evidence = { ...evidence, id: 'E2', query: null, total: null,
    contrast: { before: 'E1.1', after: 'E1.2', metric: 'share' },
    rows: [{ ...row, count: null, labels: [], share: null, base: null, rank: null, before: 33.33, after: 66.67, delta: 33.34 }] };
  const result = { ...reply, answer: 'Share change', evidence: [evidence, change], views: [], references: ['E2.1.delta'] };
  expect(() => decode({ ...result, evidence: [change] })).toThrow();
  vi.stubGlobal('fetch', async () => stream(result)); show(); send('change?');
  await screen.findByText('Share change');
  expect(document.querySelector('mark')?.textContent).toBe('33.34 pp');
  expect(document.querySelector('.ai-sources')?.textContent).toContain('66.67%');
});

it('marks intentional overlap and separates semantic diagnostics from visible findings', async () => {
  const q = { ...query, group_by: ['category'], baseline: { start: query.start, end_inclusive: '2025-09-30' } };
  const pair = { ...evidence, query: q, before_total: 3, rows: [{ ...row, labels: ['Mold'], before: 1,
    before_base: 3, delta: 2, net: 6, contribution: 33.33 }] };
  const execution = { ...reply.execution, investigation: 2, relation: 'recall', recalled: [2], invalidated: [], superseded: [],
    semantic_ms: 1.5, context_ms: 0.4, checked_metrics: 1, removed_claims: 0, scope_repairs: [['start']], scope_blocks: 0 };
  vi.stubGlobal('fetch', async () => stream({ ...reply, answer: 'Subset result', evidence: [pair], views: [], execution }));
  show(); send('compare'); await screen.findByText('Subset result');
  expect(document.querySelector('.ai-baseline')?.textContent).toContain('not independent samples');
  expect(document.querySelector('.ai-diagnostics')?.textContent).toContain('Semantic checks 1.5 ms');
  expect(document.querySelector('.ai-answer')?.textContent).toBe('Subset result');
});

it('shows a projected local share before secondary columns without hiding the source labels', async () => {
  const drill = { ...evidence, query: { ...query, group_by: ['borough', 'month', 'category'], all_categories_base: true },
    rows: evidence.rows.map(r => ({ ...r, labels: ['BRONX', r.labels[0], query.categories[0]] })) };
  const result = { ...reply, evidence: [drill], views: [{ source: 'E1', kind: 'table', metric: 'share' }] };
  vi.stubGlobal('fetch', async () => stream(result)); show(); send('compare shares');
  await screen.findByText(reply.answer);
  const headers = Array.from(document.querySelectorAll('figure th'), th => th.textContent);
  expect(headers.slice(0, 3)).toEqual(['borough', 'month', 'Share']);
  expect(headers).toContain('Share base');
  expect(document.querySelector('figure tbody td:nth-child(2)')?.textContent).toBe('2025-09');
  expect(document.querySelector('.ai-sources tbody')?.textContent).toContain(query.categories[0]);
});

it.each([503, 409, 200])('offers recovery on incomplete or failed requests (%i)', async status => {
  vi.stubGlobal('fetch', async () => new Response('incomplete', { status })); show(); send('total');
  await screen.findByRole('alert'); expect(screen.getByText('Retry')).toBeTruthy();
});

it('puts the selected daily or Closed measure first with exact values and its own base', () => {
  const measured = { ...evidence, query: { ...query, closure: true },
    rows: evidence.rows.map((r, i) => ({ ...r, closed: i ? 5 : 1, days: i ? 31 : 30,
      daily: i ? 0.19 : 0.1, closed_percent: i ? 83.33 : 33.33 })) };
  for (const metric of ['daily', 'closed_percent'] as const) {
    const parsed = decode({ ...reply, evidence: [measured], visuals: ['E1'],
      views: [{ source: 'E1', kind: 'table', metric }] });
    const { container, unmount } = render(<Findings snapshot={null} reply={parsed} />);
    const table = container.querySelector('figure.ai-figure table')!;
    expect(Array.from(table.querySelectorAll('th'), h => h.textContent)).toEqual(
      metric === 'daily' ? ['month', 'Requests / day', 'Requests', 'Days'] :
        ['month', 'Closed %', 'Requests', 'Closed']);
    expect(table.querySelector('tbody tr:last-child td:nth-child(2)')?.textContent)
      .toBe(metric === 'daily' ? '0.19' : '83.33%');
    unmount();
  }
});

it('executes the chosen identity once, retaining the parent and readable label without copying other options', async () => {
  const choices = { P7: 'North campus', P8: 'South campus' };
  const prompt = { ...reply, answer: '请选择校区。', choices, status: 'clarify', pending: { slot: 'area' } };
  const answer = { ...reply, answer: 'Calculated trip.', visuals: [], execution: {
    ...reply.execution, events: [{ event: 'task_resumed', round: 0, slot: 'destination' }],
  } };
  const post = vi.fn(async () => stream(prompt)).mockImplementationOnce(async () => stream(prompt))
    .mockImplementationOnce(async () => stream(answer));
  vi.stubGlobal('fetch', post);
  show(); send('到学校怎么走？');
  fireEvent.click(await screen.findByRole('button', { name: choices.P8 }));
  await screen.findByText(answer.answer);
  const calls = vi.mocked(fetch).mock.calls;
  expect(calls).toHaveLength(2);
  expect(JSON.parse(calls[1][1]!.body as string)).toEqual({ message: choices.P8, choice: 'P8', parent: prompt.parent, language: 'en' });
  expect(calls[0][1]!.headers).toEqual(calls[1][1]!.headers);
  expect(screen.queryByRole('button', { name: choices.P7 })).toBeNull();
  expect(document.querySelector('.ai-events')?.textContent).toContain('task resumed');
  expect(document.querySelector('.ai-plot')).toBeNull();
  for (const bad of [{ choices: { X2: 'A' } }, { choices: { P1: '' } }, { choices: { P1: 1 } },
    { artifact_kind: 'url' }, { execution: { ...prompt.execution, events: [{ event: 'test', round: '1' }] } }])
    expect(() => decode({ ...prompt, ...bad })).toThrow();
});
