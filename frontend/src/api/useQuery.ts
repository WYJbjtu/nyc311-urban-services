import { useEffect, useState } from 'react';
import { Unavailable } from './client';

export type QueryState<T> =
  | { kind: 'loading' }
  | { kind: 'ready'; data: T }
  | { kind: 'unavailable'; message: string }
  | { kind: 'error' };

export interface Query<T> {
  state: QueryState<T>;
  reload: () => void;
}

type Read<T> = (signal: AbortSignal) => Promise<T>;

/** Pass a stable reader (useCallback for a parameterized query). No automatic polling. */
export function useQuery<T>(read: Read<T>): Query<T> {
  const [version, refresh] = useState(0);
  const [last, setLast] = useState<{ read: Read<T>; version: number; state: QueryState<T> }>();
  useEffect(() => {
    const controller = new AbortController();
    function finish(state: QueryState<T>) {
      if (!controller.signal.aborted) setLast({ read, version, state });
    }
    read(controller.signal).then(
      (data) => finish({ kind: 'ready', data }),
      (error: unknown) => finish(error instanceof Unavailable
        ? { kind: 'unavailable', message: error.message } : { kind: 'error' }),
    );
    return () => controller.abort();
  }, [read, version]);
  return {
    state: last?.read === read && last.version === version ? last.state : { kind: 'loading' },
    reload: () => refresh(v => v + 1),
  };
}
