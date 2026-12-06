type Path = '/health' | `/api/v1/${string}`;

export class Unavailable extends Error {}

/** Same-origin GET only. Do not log query strings, response bodies or cursors. */
export async function getJson<T>(
  path: Path,
  signal: AbortSignal,
  decode: (body: unknown) => T,
  params?: URLSearchParams,
): Promise<T> {
  const query = params?.toString();
  const response = await fetch(query ? `${path}?${query}` : path, {
    headers: { Accept: 'application/json' },
    signal,
    cache: 'no-store',
  });
  if (response.status === 503) {
    const body: unknown = await response.json().catch(() => null);
    if (isObject(body)) {
      if (body.detail === 'query_timeout')
        throw new Unavailable('This query reached the five-second limit. Try a shorter date range.');
      if (body.detail === 'spatial_edition_unavailable')
        throw new Unavailable('Neighborhood assignments are not current. Local review must be refreshed.');
      if (body.detail === 'evidence_unavailable')
        throw new Unavailable('Verified evidence is unavailable.');
      if (body.detail === 'group_budget_exceeded')
        throw new Unavailable('Too many result groups. Narrow the filters.');
      if (body.schema_state === 'unavailable' || body.detail === 'schema_unavailable') {
        throw new Unavailable('The snapshot schema is unavailable.');
      }
      if (body.database === 'unavailable' || body.detail === 'database_unavailable') {
        throw new Unavailable('The database is unavailable or busy.');
      }
    }
    throw new Unavailable('The service is unavailable.');
  }
  if (response.status === 404 && path.startsWith('/api/v1/neighborhood/')) {
    const body: unknown = await response.json().catch(() => null);
    if (isObject(body) && body.detail === 'no_verified_coverage')
      throw new Unavailable('No verified coverage for this date range.');
    if (isObject(body) && body.detail === 'area_not_disclosed')
      throw new Unavailable('No publishable statistics for this neighborhood and interval. Absent and withheld cells are not distinguished.');
    throw new Unavailable('This neighborhood result is not available on this origin.');
  }
  if (!response.ok) throw new Error(`Request failed (${response.status}).`);
  return decode(await response.json());
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
