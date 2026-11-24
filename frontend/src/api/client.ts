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
    headers: { Accept: 'application/json' }, signal, cache: 'no-store',
  });
  if (response.status === 503) {
    const body: unknown = await response.json().catch(() => null);
    if (isObject(body)) {
      if (body.schema_state === 'unavailable' || body.detail === 'schema_unavailable') {
        throw new Unavailable('The snapshot schema is unavailable.');
      }
      if (body.database === 'unavailable' || body.detail === 'database_unavailable') {
        throw new Unavailable('The database is unavailable or busy.');
      }
    }
    throw new Unavailable('The service is unavailable.');
  }
  if (!response.ok) throw new Error(`Request failed (${response.status}).`);
  return decode(await response.json());
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
