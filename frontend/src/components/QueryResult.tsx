import type { ReactNode } from 'react';
import { Inbox, RefreshCw } from 'lucide-react';
import type { Query } from '../api/useQuery';

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="notice" role="status">
    <Inbox size={20} aria-hidden="true" />
    <div><strong>{title}</strong>{children && <p>{children}</p>}</div>
  </div>;
}

export function QueryResult<T>({ query, children }: {
  query: Query<T>; children: (data: T) => ReactNode;
}) {
  const { state, reload } = query;
  switch (state.kind) {
    case 'loading': return <p role="status" className="message">Loading snapshot…</p>;
    case 'ready': return <>{children(state.data)}</>;
    case 'unavailable':
    case 'error': return <div className="message">
      <p role="status">{state.kind === 'unavailable' ? state.message : 'Could not read the snapshot.'}</p>
      <button type="button" onClick={reload}><RefreshCw size={15} aria-hidden="true" />Retry</button>
    </div>;
  }
}
