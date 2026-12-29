import { RESEARCH_DAYS, validDay, type Coverage } from '../analysis/dates';
import { getJson, isObject } from './client';

export interface Snapshot {
  localReview?: boolean;
  accepted: number;
  edition?: { verified: boolean; months: string[]; partial: string[]; version: string | null };
  coverage: Coverage | null;
}

export function readHealth(signal: AbortSignal) {
  return getJson('/health', signal, (body) => {
    if (!isObject(body) || body.status !== 'ok') throw new Error('Unexpected liveness response.');
    return 'online' as const;
  });
}

function wallTime(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    validDay(value.slice(0, 10)) &&
    /^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?$/.test(value)
  );
}

export function decodeSnapshot(body: unknown): Snapshot {
  if (!isObject(body) || body.source_key !== 'nyc-open-data:erm2-nwe9') {
    throw new Error('Unexpected dataset.');
  }
  const { accepted_count: accepted, min_created_at: first, max_created_at: last } = body;
  if (typeof accepted !== 'number' || !Number.isSafeInteger(accepted) || accepted < 0) {
    throw new Error('Invalid snapshot count.');
  }
  // A nonempty fact table can still have no dated records.
  if (first === null && last === null) return { accepted, coverage: null };
  if (!accepted || !wallTime(first) || !wallTime(last) || first > last) {
    throw new Error('Invalid creation range.');
  }
  const result: Snapshot = { accepted, coverage: { first, last } };
  if (body.coverage !== undefined) {
    const c = body.coverage;
    if (
      !isObject(c) ||
      !['verified', 'unverified'].includes(String(c.status)) ||
      !Array.isArray(c.complete_months) ||
      !Array.isArray(c.partial_months) ||
      ![...c.complete_months, ...c.partial_months].every(
        (d) => typeof d === 'string' && validDay(d) && d.endsWith('-01'),
      )
    )
      throw new Error('Invalid coverage receipt.');
    if (c.status === 'verified' && new Set([...c.complete_months, ...c.partial_months]).size > 12) {
      result.coverage = { first, last, maxDays: RESEARCH_DAYS };
    }
    result.edition = {
      verified: c.status === 'verified',
      months: c.complete_months,
      partial: c.partial_months,
      version: typeof c.version === 'string' ? c.version : null,
    };
  }
  return result;
}

export async function readSnapshot(signal: AbortSignal): Promise<Snapshot> {
  await getJson('/api/v1/ready', signal, (body) => {
    if (
      !isObject(body) ||
      body.database !== 'reachable' ||
      body.schema_state !== 'available' ||
      (body.dataset !== 'loaded' && body.dataset !== 'empty')
    ) {
      throw new Error('Unexpected readiness response.');
    }
  });
  // Separate HTTP snapshots: use the later exact metadata, not the earlier hint.
  return getJson('/api/v1/dataset', signal, decodeSnapshot);
}
