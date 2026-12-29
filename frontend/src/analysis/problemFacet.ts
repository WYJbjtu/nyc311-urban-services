import { getJson, isObject, Unavailable } from '../api/client';
import { categoryLabel } from '../i18n';

export interface ProblemFacet { total: number; counts: Map<string, number> }

/** q2 partitions a creation cohort by (agency, label). Only a COMPLETE citywide
 * partition can be summed. Never infer a borough or a missing tail of groups. */
export function decodeCityFacet(body: unknown): ProblemFacet {
  if (!isObject(body) || typeof body.truncated !== 'boolean' || !Array.isArray(body.items)) {
    throw new Error('Invalid category totals.');
  }
  if (body.truncated) throw new Unavailable('The report is truncated; category counts are unavailable.');
  const counts = new Map<string, number>();
  let total = 0;
  for (const row of body.items) {
    if (!isObject(row)) throw new Error('Invalid report group.');
    const { category_label: label, request_count: count } = row;
    if ((label !== null && typeof label !== 'string') || typeof count !== 'number' ||
        !Number.isSafeInteger(count) || count < 1) throw new Error('Invalid report group.');
    total += count;
    if (label !== null) counts.set(label, (counts.get(label) ?? 0) + count);
  }
  if (!Number.isSafeInteger(total)) throw new Error('Invalid report size.');
  return { total, counts };
}

// Deliberately no category parameter. Never ignore a borough and run q2 anyway.
export function readProblemFacet(borough: string, start: string, end: string, signal: AbortSignal) {
  if (borough) return Promise.reject(new Unavailable('Borough category counts are unavailable.'));
  return getJson('/api/v1/analytics/agency-category', signal, decodeCityFacet, new URLSearchParams({ start, end }));
}

const alphabetical = new Intl.Collator('en-US');
export function rankedOptions(facet: ProblemFacet, selected: string, search: string) {
  const options = new Map(facet.counts);
  if (selected && !options.has(selected)) options.set(selected, 0);
  const term = search.trim().toLocaleLowerCase('en-US');
  return [...options].filter(([label]) => label === selected || label.toLocaleLowerCase('en-US').includes(term) ||
    categoryLabel(label).toLocaleLowerCase('en-US').includes(term))
    .sort(([a, ac], [b, bc]) => bc - ac || alphabetical.compare(a, b) || (a < b ? -1 : a > b ? 1 : 0));
}
