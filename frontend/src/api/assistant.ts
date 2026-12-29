import { apiParams, boroughs, defaults, href } from '../analysis/scope';
import { RESEARCH_DAYS, validDay, windowFor, type Coverage } from '../analysis/dates';
import { getJson, isObject } from './client';
import type { Language } from '../i18n';
import type { Snapshot } from './snapshot';
import { validStudies, type StudyResult } from './weather';
import { validProfiles, type ProfileResult } from './acs';
import { validHousing, type HousingResult } from './housing';
import { validRentals, type RentalResult } from './rentals';
import { validComparison, type Comparison } from './areaComparison';
import type { Preference } from './transit';

const efforts = ['disabled', 'low', 'high', 'max'] as const;
type Effort = typeof efforts[number];
const validEffort = (x: unknown) => x == null || efforts.some(e => x === e);
export const profiles = ['fast', 'thinking', 'deep', 'adaptive'] as const;
export type Profile = typeof profiles[number];
export interface Capability {
  profile?: Profile | null;
  configured: boolean; demo: boolean; model: string | null; reasoning?: Effort | null; adaptive?: boolean;
  provider: string | null; configuration_error?: string | null; resource_policy: string;
}
export async function researchMode(signal: AbortSignal) {
  if (!['127.0.0.1', 'localhost'].includes(location.hostname) || location.port !== '18733') return null;
  return getJson('/api/v1/ai/capabilities', signal, (body) => {
    if (!isObject(body) || typeof body.configured !== 'boolean' || typeof body.demo !== 'boolean' || !validEffort(body.reasoning) ||
      (body.adaptive !== undefined && typeof body.adaptive !== 'boolean') ||
      (body.profile != null && !profiles.some(p => p === body.profile)) ||
      (body.configured && (typeof body.model !== 'string' || body.provider !== 'deepseek' || body.resource_policy !== 'observe'))) throw Error();
    return body as unknown as Capability;
  });
}

interface Query {
  start: string; end_inclusive: string; boroughs: string[]; districts: number[];
  categories: string[]; agencies: string[]; exclude: string[]; group_by: string[];
  closure: boolean; all_categories_base: boolean; top: number | null;
  baseline?: { start: string; end_inclusive: string } | null;
  order?: 'magnitude' | 'increase' | 'decline' | 'count' | 'rank_shift' | 'share_shift' | null;
  leaders?: number | null;
}
export const metrics = ['count', 'share', 'closed_percent', 'hours', 'daily', 'delta', 'contribution', 'share_delta'] as const;
export type Metric = typeof metrics[number];
export type Row = { labels: string[] } & Record<'count' | 'share' | 'closed_percent' | 'hours' | 'rank' | 'base' | 'closed' | 'eligible' | 'delta' | 'ratio' | 'change' | 'before' | 'after', number | null> &
  Partial<Record<Metric | 'other_status' | 'missing_close' | 'negative' | 'over_year' | 'days' | 'p25' | 'p75' |
    'daily_delta' | 'closed_percent_delta' | 'hours_delta' | 'before_base' | 'before_share' | 'before_rank' | 'rank_delta' | 'net', number | null>>;
export interface Evidence {
  id: string; dataset: string; edition: string; query: Query | null;
  contrast: { before: string; after: string; metric: Metric } | null;
  rows: Row[]; total: number | null; before_total?: number | null; reused: boolean; truncated: boolean; ties_cut: boolean;
  coverage: 'complete' | 'partial' | 'unavailable';
}
export interface View { source: string; kind: 'bar' | 'line' | 'table' | 'composition' | 'grouped'; metric: Metric }
export interface TransitEvidence {
  id: string; edition: string; date: string; destination: string; checked: number; note: string;
  comparison?: Comparison | null;
  extended_access?: boolean;
  access_issue?: 'origin_access' | 'destination_access' | 'service_calendar' | null;
  query: {
    modes?: string[]; preference?: Preference; max_transfers?: number; walk_m?: number;
    typical?: boolean | null; date?: string | null; borough?: string | null; origins?: string[]; origin?: string | null;
    districts?: number[]; add_origins?: string[]; remove_origins?: string[];
    operation: 'journey' | 'compare' | 'nearby' | 'search' | 'coverage' | 'history' | 'live';
    time: string; limit_min: number;
    station?: string | null; route?: string; day?: string | null; period?: string; hour?: number | null;
    kind?: 'daily' | 'monthly' | 'station' | 'bus' | 'profile' | 'reliability' | 'yoy';
    metric?: 'cjtp' | 'wait' | 'travel' | 'journey' | 'otp' | 'incidents' | 'major';
  };
  rows: {
    label: string; mode: string | null; routes: string[]; district: number | null; link: string;
    stop_id?: string | null; period?: string | null; day?: string | null; category?: string | null; effects?: string[];
    arrival?: string | null; departure?: string | null; direction?: string | null; feed_time?: string | null;
    samples: (number | null)[]; within: boolean | null; metrics: Record<string, number | null>;
    legs: Pick<import('./transit').Leg, 'route' | 'mode' | 'from_name' | 'to_name' | 'headsign' | 'departure' | 'arrival' | 'minutes' | 'wait_min'>[];
  }[];
}

export interface Reply {
  language?: Language | null;
  choices?: Record<string, string>;
  artifact_kind?: 'table' | 'bar' | 'line' | 'scatter' | 'chart' | null;
  transit?: TransitEvidence[];
  event_windows?: Partial<Record<'311' | 'weather' | 'hpd', { start: string; end_inclusive: string }>>;
  studies?: StudyResult[]; profiles?: ProfileResult[]; housing?: HousingResult[]; rentals?: RentalResult[]; hide_study_charts?: boolean;
  study_references?: string[];
  visuals?: string[] | null; details?: string | null; place_names?: Record<string, string>; supporting?: Evidence[];
  calculations?: { id: string; op: string; args: (number | string)[]; values: number[]; value: number }[];
  answer: string; status: string; parent: string | null; pending: { slot: string } | null;
  evidence: Evidence[]; views: View[]; references: string[]; follow_up?: string | null;
  execution: {
    events?: { event: string; round: number; [key: string]: unknown }[];
    run_id: string; conversation_id: string; turn_id: string; model: string; policy: string;
    profile?: Profile | null; routing?: string; validation_ms?: number; recovery_ms?: number; answer_checks?: number;
    investigation?: number; relation?: string; recalled?: number[]; invalidated?: string[]; superseded?: string[];
    context_ms?: number; semantic_ms?: number; checked_metrics?: number; removed_claims?: number;
    scope_repairs?: string[][]; scope_blocks?: number;
    model_calls: number; tool_calls: number; input_tokens: number | null; output_tokens: number | null;
    reasoning?: Effort | null; reasoning_tokens?: number | null;
    cache_hit_tokens: number | null; cache_miss_tokens: number | null; estimated_usd: number | null;
    db_ms: number; model_ms: number; elapsed_ms: number; verification_ms: number; attempts: unknown[];
    outcome: string; failure: string | null; fallback: boolean; revisions: number; reused_tools: number;
    basis: Record<string, string>; objectives: string[]; completed: string[]; unanswered: string[];
    timeline: { tool: string; batch: number; status: string; tool_ms: number; dimensions: string[]; inputs?: string[]; evidence_id?: string;
      route_ms?: number; join_ms?: number; reused_schedule?: boolean }[];
    recovery: { strategy: string; category: string; resolved: boolean }[];
  };
}
const time = ['day', 'week', 'month', 'quarter'];
const dimensions = [...time, 'borough', 'district', 'category', 'agency', 'weekday'];
const strings = (a: unknown) => Array.isArray(a) && a.every(s => typeof s === 'string');
export function rowGroups(rows: Row[]) {
  const result = new Map<string, Row[]>();
  for (const r of rows) {
    const name = r.labels[0];
    if (!result.has(name)) result.set(name, []);
    result.get(name)!.push(r);
  }
  return result;
}
function validTimeAxis(q: Query, rows: Row[]) {
  const grain = q.group_by[0], first = rows[0].labels[0];
  if (!validDay(first)) return false;
  const bucket = new Date(`${first}T00:00:00Z`);
  if ((grain === 'week' && bucket.getUTCDay() !== 1) ||
      (['month', 'quarter'].includes(grain) && bucket.getUTCDate() !== 1) ||
      (grain === 'quarter' && bucket.getUTCMonth() % 3 !== 0)) return false;
  let label = first;
  return rows.every((r, i) => {
    if (r.labels[0] !== label || label > q.end_inclusive || (i && r.delta == null)) return false;
    if (grain === 'day' || grain === 'week') bucket.setUTCDate(bucket.getUTCDate() + (grain === 'day' ? 1 : 7));
    else bucket.setUTCMonth(bucket.getUTCMonth() + (grain === 'month' ? 1 : 3));
    label = bucket.toISOString().slice(0, 10);
    return label > q.start; // A clipped first bucket must still overlap the window.
  });
}
function safeView(v: View, all: Evidence[]) {
  const e = all.find(t => t.id === v?.source);
  if (!e?.query || !metrics.includes(v.metric) || e.rows.length < 2 ||
    !e.rows.every(r => Number.isFinite(r[v.metric]))) return false;
  if (v.kind === 'table') return true;
  if (e.coverage !== 'complete' || ['delta', 'contribution', 'share_delta'].includes(v.metric) ||
    e.rows.some(r => r[v.metric]! < 0)) return false;
  if (v.kind === 'composition' || v.kind === 'grouped') {
    const sets = rowGroups(e.rows);
    if (e.query.group_by.length !== 2 || sets.size < 2 || sets.size > 12 ||
        new Set(e.rows.map(r => JSON.stringify(r.labels))).size !== e.rows.length) return false;
    if (v.kind === 'grouped') return new Set(e.rows.map(r => r.labels[1])).size <= 8;
    return v.metric === 'share' && !time.includes(e.query.group_by[1]) && [...sets.values()].every(rows => {
      const base = rows[0].base;
      return base != null && base > 0 && rows.every(r => r.base === base && Math.abs(100 * r.count! / base - r.share!) <= .005001) &&
        rows.reduce((n, r) => n + r.count!, 0) <= base;
    });
  }
  if (e.query.group_by.length !== 1) return false;
  if (time.includes(e.query.group_by[0])) return (v.kind === 'line' || v.kind === 'bar') &&
    !e.truncated && validTimeAxis(e.query, e.rows);
  return v.kind === 'bar';
}

// Live timestamps always carry their UTC offsets. Historical measures, unlike
// scheduled leg durations, can have signed changes and additional times.
function timestamp(value: unknown) {
  return typeof value === 'string' && validDay(value.slice(0, 10)) && value[10] === 'T' &&
    /(?:Z|[+-]\d\d:\d\d)$/.test(value) && Number.isFinite(Date.parse(value));
}
function transitDate(card: TransitEvidence) {
  if (typeof card.date !== 'string' || !card.query) return false;
  if (card.query.operation === 'live') return timestamp(card.date);
  if (card.query.operation !== 'history') return validDay(card.date);
  if (!card.date) return Array.isArray(card.rows) && card.rows.length === 0;
  const dates = card.date.split(' – ');
  const monthly = card.query.kind === 'yoy' && dates[0].length === 7;
  return dates.length <= 2 && dates.every(day => validDay(monthly ? `${day}-01` : day)) && dates[0] <= dates.at(-1)!;
}
function validTransit(all: TransitEvidence[]) {
  const measure = (v: number | null) => v === null || (Number.isFinite(v) && v >= 0);
  return Array.isArray(all) && all.every(t => /^T[1-9]\d*$/.test(t?.id) && transitDate(t) &&
    ['journey', 'compare', 'nearby', 'search', 'coverage', 'history', 'live'].includes(t.query.operation) &&
    strings([t.note, t.edition, t.destination, t.query.time]) && Number.isInteger(t.checked) &&
    (t.extended_access === undefined || typeof t.extended_access === 'boolean') &&
    (t.access_issue == null || ['origin_access', 'destination_access', 'service_calendar'].includes(t.access_issue)) &&
    (t.comparison == null || (t.query.operation === 'compare' && t.checked === t.comparison.checked &&
      validComparison(t.comparison, t.query.limit_min, t.query.max_transfers))) &&
    Array.isArray(t.rows) && t.rows.every(r => typeof r?.label === 'string' && strings(r.routes) &&
      typeof r.link === 'string' && (!r.link || /^#\/(?:quick-analysis|explore)\?metric=transit&/.test(r.link)) &&
      (r.mode === null || typeof r.mode === 'string') && (r.within === null || typeof r.within === 'boolean') &&
      (r.effects === undefined || strings(r.effects)) &&
      [r.stop_id, r.direction, r.period, r.day, r.category].every(v => v == null || typeof v === 'string') &&
      [r.arrival, r.departure, r.feed_time].every(v => v == null || timestamp(v)) &&
      isObject(r.metrics) && Object.entries(r.metrics).every(([key, v]) => {
        if (t.query.operation !== 'history' || v == null) return measure(v);
        if (['cjtp_pct', 'otp_pct'].includes(key)) return measure(v) && v <= 100;
        if (['change_pct', 'wait_min', 'travel_min', 'journey_min'].includes(key)) return Number.isFinite(v);
        return measure(v);
      }) && Array.isArray(r.samples) && r.samples.every(measure) &&
      Array.isArray(r.legs) && r.legs.every(l => strings([l.mode, l.route, l.from_name, l.to_name, l.headsign, l.departure, l.arrival]) &&
        Number.isFinite(l.minutes) && l.minutes >= 0 && Number.isFinite(l.wait_min) && l.wait_min >= 0)));
}

export function decode(body: unknown): Reply {
  if (!isObject(body)) throw Error();
  const r = body as unknown as Reply;
  const x = r.execution;
  if (typeof r.answer !== 'string' || typeof r.status !== 'string' || typeof x?.run_id !== 'string' ||
    (x.profile != null && !profiles.some(p => p === x.profile)) || (x.routing != null && typeof x.routing !== 'string') ||
    [x.validation_ms, x.recovery_ms, x.answer_checks].some(v => v != null && (!Number.isFinite(v) || v < 0)) ||
    !validEffort(x.reasoning) || (x.reasoning_tokens != null && (!Number.isSafeInteger(x.reasoning_tokens) ||
      x.reasoning_tokens < 0 || (x.output_tokens != null && x.reasoning_tokens > x.output_tokens))) ||
    ![x.elapsed_ms, x.db_ms, x.model_ms, x.verification_ms].every(Number.isFinite) ||
    ![x.timeline, x.attempts, x.recovery].every(Array.isArray) || !isObject(x.basis) ||
    (r.follow_up != null && (typeof r.follow_up !== 'string' || r.follow_up.length > 160)) ||
    !x.timeline.every(t => strings(t.dimensions) && Number.isFinite(t.tool_ms) &&
      [t.route_ms, t.join_ms].every(n => n === undefined || (Number.isFinite(n) && n >= 0)) &&
      (t.reused_schedule === undefined || typeof t.reused_schedule === 'boolean')) ||
    ![x.objectives, x.unanswered, x.completed, r.references].every(strings) || !Array.isArray(r.views) ||
    !Array.isArray(r.evidence) || (r.parent != null && !/^[a-f0-9]{64}$/.test(r.parent))) throw Error();
  if (x.investigation != null && (!Number.isSafeInteger(x.investigation) || typeof x.relation !== 'string' ||
      !Array.isArray(x.recalled) || !x.recalled.every(Number.isSafeInteger) || !strings(x.invalidated) || !strings(x.superseded) ||
      !Array.isArray(x.scope_repairs) || !x.scope_repairs.every(strings) ||
      ![x.semantic_ms, x.context_ms, x.scope_blocks, x.removed_claims, x.checked_metrics].every(Number.isFinite))) throw Error();
  if ((r.choices != null && (!isObject(r.choices) || Object.entries(r.choices).some(([id, label]) =>
      !/^P[1-9]\d*$/.test(id) || typeof label !== 'string' || !label.trim() || label.length > 750))) ||
      (r.artifact_kind != null && !['table', 'bar', 'line', 'scatter', 'chart'].includes(r.artifact_kind)) ||
      (x.events !== undefined && (!Array.isArray(x.events) || x.events.some(event =>
        !isObject(event) || typeof event.event !== 'string' || !Number.isSafeInteger(event.round))))) throw Error();
  if ((r.visuals != null && !strings(r.visuals)) || (r.details != null && typeof r.details !== 'string')) throw Error();
  if (!['success', 'partial', 'unavailable'].includes(r.status)) return { ...r, evidence: [], supporting: [], views: [], references: [], calculations: [], studies: [], profiles: [], housing: [], rentals: [], transit: [] };
  if (r.place_names != null && (!isObject(r.place_names) || !strings(Object.values(r.place_names)))) throw Error();
  if (r.supporting !== undefined && !Array.isArray(r.supporting)) throw Error();
  // A supplemental contrast may depend on an unpublished prior turn. Only
  // display and export self-contained ancillary queries, never join by guess.
  const supporting = (r.supporting ?? []).filter(t => t?.query);
  // Legacy receipts predate the per-source windows and share Phase 2D's verified dates.
  const bounds = (source: '311' | 'hpd' | 'weather'): Coverage => {
    if (!r.event_windows || !Object.keys(r.event_windows).length) return { first: '2025-01-01', last: '2025-10-31' };
    const w = r.event_windows[source];
    if (!w || !windowFor({ from: w.start, through: w.end_inclusive }, undefined, RESEARCH_DAYS)) throw Error();
    return { first: w.start, last: w.end_inclusive, maxDays: RESEARCH_DAYS };
  };
  if ((r.transit !== undefined && !validTransit(r.transit)) ||
      (r.rentals !== undefined && !validRentals(r.rentals)) ||
      (r.housing?.length && !validHousing(r.housing, bounds('hpd'))) || (r.study_references !== undefined && !strings(r.study_references)) ||
      (r.profiles?.length && !validProfiles(r.profiles, bounds('311'))) || (r.studies?.length && !validStudies(r.studies, bounds('weather'))) ||
      [r.housing, r.profiles, r.studies].some(list => list !== undefined && !Array.isArray(list)) ||
      (r.hide_study_charts !== undefined && typeof r.hide_study_charts !== 'boolean')) throw Error();
  if (r.calculations != null && (!Array.isArray(r.calculations) || !r.calculations.every(c =>
    /^C[1-9]\d*$/.test(c.id) && typeof c.op === 'string' && Number.isFinite(c.value) &&
    Array.isArray(c.values) && c.values.every(Number.isFinite) && Array.isArray(c.args) && c.args.length === c.values.length &&
    c.args.every((a: unknown) => Number.isFinite(a) || (typeof a === 'string' && /^E\d+(?:\.\d+)?\.[a-z_0-9]+$/.test(a)))))) throw Error();
  const ids = new Set<string>();
  for (const e of [...r.evidence, ...supporting]) {
    const q = e.query;
    if (!/^E[1-9]\d*$/.test(e.id) || ids.has(e.id) || e.dataset !== 'nyc-open-data:erm2-nwe9' ||
        !/^[a-f0-9]{32}$/.test(e.edition) || !['complete', 'partial', 'unavailable'].includes(e.coverage) ||
        !Array.isArray(e.rows) || e.rows.length > 120 || !!q === !!e.contrast ||
        (e.total !== null && (!Number.isSafeInteger(e.total) || e.total < 0)) ||
        (e.coverage === 'unavailable' && (e.rows.length || e.total !== null))) throw Error();
    ids.add(e.id);
    if (e.contrast && (!['count', 'hours', 'share', 'closed_percent', 'daily'].includes(e.contrast.metric) ||
        ![e.contrast.before, e.contrast.after].every(ref => /^E[1-9]\d*\.[1-9]\d*$/.test(ref) && r.evidence.some(t =>
          t.query && t.edition === e.edition && t.id === ref.split('.')[0] && Number(ref.split('.')[1]) <= t.rows.length)))) throw Error();
    if (q?.baseline && (!windowFor({ from: q.baseline.start, through: q.baseline.end_inclusive }, undefined, RESEARCH_DAYS) ||
        e.coverage !== 'complete' || !Number.isSafeInteger(e.before_total) || e.before_total! < 0)) throw Error();
    if (q && (!windowFor({ from: q.start, through: q.end_inclusive }, undefined, RESEARCH_DAYS) ||
        ![q.group_by, q.boroughs, q.categories, q.agencies, q.exclude].every(strings) ||
        !q.districts.every(Number.isSafeInteger) || !q.group_by.every(d => dimensions.includes(d)))) throw Error();
    for (const row of e.rows) {
      if (!strings(row.labels) || row.labels.length !== (q?.group_by.length ?? 0) ||
          (q && (!Number.isSafeInteger(row.count) || row.count! < 0)) ||
          Object.entries(row).some(([k, n]) => k !== 'labels' && n !== null && !Number.isFinite(n)) ||
          [row.share, row.before_share, row.closed_percent].some(n => n != null && (n < 0 || n > 100))) throw Error();
      if (q?.baseline && (row.before == null || !Number.isSafeInteger(row.before) || row.before < 0 ||
          row.base == null || row.before_base == null || row.delta !== row.count! - row.before ||
          row.net !== row.base - row.before_base || (row.net === 0 ? row.contribution != null :
            row.contribution == null || Math.abs(row.contribution - 100 * row.delta / row.net) > .005001))) throw Error();
    }
  }
  for (const c of r.calculations ?? []) {
    c.args.forEach((arg, i) => {
      if (typeof arg === 'number') {
        if (arg !== c.values[i]) throw Error();
        return;
      }
      const [id, pos, field] = arg.split('.');
      const t = r.evidence.find(e => e.id === id);
      if (!t) throw Error();
      const value = field ? t.rows[Number(pos) - 1]?.[field as keyof Row] :
        pos === 'net' && t.total != null && t.before_total != null ? t.total - t.before_total :
        pos === 'total' || pos === 'before_total' ? t[pos] : null;
      if (value !== c.values[i]) throw Error();
    });
  }
  return { ...r, supporting, views: r.views.filter(v => safeView(v, r.evidence)) };
}

export async function ask(message: string, parent: string | null, signal: AbortSignal,
  ids: { session: string; conversation: string }, progress: (stage: string) => void, profile?: Profile,
  previous_blocked?: string, language?: Language, choice?: string) {
  const response = await fetch('/api/v1/ai/chat', {
    method: 'POST', signal, cache: 'no-store', headers: { 'Content-Type': 'application/json',
      Accept: 'application/x-ndjson', 'X-CityQuery-Session': ids.session, 'X-CityQuery-Conversation': ids.conversation },
    body: JSON.stringify({ message, parent, profile, previous_blocked, language, choice }),
  });
  if (!response.ok || !response.body) throw Error(response.status === 409 ? 'expired' : 'unavailable');
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw Error('Incomplete response');
      const parts = (buffer + value).split('\n');
      buffer = parts.pop()!;
      for (const line of parts) {
        const item: unknown = JSON.parse(line);
        if (isObject(item) && typeof item.progress === 'string') progress(item.progress);
        else return decode(item);
      }
    }
  } finally { reader.releaseLock(); }
}

export function navigation(e: Evidence, page: string, snapshot: Snapshot | null) {
  const q = e.query;
  if (!snapshot?.edition?.verified || !q || q.baseline || snapshot.edition.version !== e.edition || e.coverage !== 'complete' ||
      !['detailed-search', 'quick-analysis'].includes(page) || q.boroughs.length > 1 || q.categories.length > 1 ||
      q.districts.length > 1 || q.exclude.length || q.agencies.length || q.group_by.includes('district')) return null;
  const district = q.districts[0];
  const borough = q.boroughs[0] ?? (district ? boroughs[Math.floor(district / 100) - 1]?.toUpperCase() : '');
  if (district && !borough) return null;
  const scope = { ...defaults(snapshot), from: q.start, through: q.end_inclusive,
    borough, district: district ? String(district) : '', category_label: q.categories[0] ?? '' };
  return apiParams(scope, snapshot) ? href(page, scope) : null;
}
