import { useEffect, useRef, useSyncExternalStore } from 'react';
import { ArrowUpRight, ChartNoAxesColumn, Database, Map, RefreshCw, Search } from 'lucide-react';
import { readHealth, readSnapshot } from './api/snapshot';
import { useQuery } from './api/useQuery';
import { DatabaseLab, DetailedSearch, Explore } from './pages/Workspaces';
import { QuickAnalysis } from './pages/QuickAnalysis';

const pages = [
  { id: 'explore', name: 'Explore', icon: Map },
  { id: 'quick-analysis', name: 'Quick Analysis', icon: ChartNoAxesColumn },
  { id: 'detailed-search', name: 'Detailed Search', icon: Search },
  { id: 'database-lab', name: 'Database Lab', icon: Database },
] as const;
const readRoute = () => window.location.hash.slice(1) || '/explore';
function subscribe(notify: () => void) {
  window.addEventListener('hashchange', notify);
  return () => window.removeEventListener('hashchange', notify);
}

export function App() {
  const route = useSyncExternalStore(subscribe, readRoute);
  const page = pages.find(p => route === `/${p.id}`);
  const main = useRef<HTMLElement>(null);
  const previous = useRef(route);
  const health = useQuery(readHealth);
  const snapshot = useQuery(readSnapshot);
  useEffect(() => {
    document.title = `${page?.name ?? 'Page not found'} · CityQuery`;
    if (previous.current !== route) main.current?.focus();
    previous.current = route;
  }, [page, route]);

  return <div className="app-shell">
    <a className="skip-link" href="#main-content" onClick={e => {
      e.preventDefault(); main.current?.focus();
    }}>Skip to content</a>
    <header className="masthead"><div className="frame masthead-row">
      <a href="#/explore" className="brand" aria-label="CityQuery home"><Map size={28} strokeWidth={1.5} aria-hidden="true" />CityQuery</a>
      <span className="edition">NYC 311</span>
      <div className="connection"><span role="status">{health.state.kind === 'ready' ? 'API online' : health.state.kind === 'loading' ? 'Checking API…' : 'API unavailable'}</span>
        <button type="button" className="refresh" aria-label="Refresh snapshot and API status" onClick={() => { health.reload(); snapshot.reload(); }}>
          <RefreshCw size={16} aria-hidden="true" />
        </button>
      </div>
    </div>
    <nav aria-label="Primary" className="primary-nav"><ul className="frame">
      {pages.map(({ id, name, icon: Icon }) => <li key={id}><a href={`#/${id}`} aria-current={page?.id === id ? 'page' : undefined}>
        <Icon size={18} strokeWidth={1.7} aria-hidden="true" />{name}
      </a></li>)}
    </ul></nav></header>
    <main id="main-content" tabIndex={-1} ref={main} className="frame workspace">
      <h1>{page?.name ?? 'Page not found'}</h1>
      {page?.id === 'explore' ? <Explore snapshot={snapshot} />
        : page?.id === 'quick-analysis' ? <QuickAnalysis snapshot={snapshot} />
        : page?.id === 'detailed-search' ? <DetailedSearch snapshot={snapshot} />
        : page?.id === 'database-lab' ? <DatabaseLab /> : <a href="#/explore">Return to Explore</a>}
    </main>
    <footer><div className="frame footer-row"><span>CityQuery · Local snapshot</span>
      <a href="https://data.cityofnewyork.us/d/erm2-nwe9">Source: NYC Open Data <ArrowUpRight size={14} aria-hidden="true" /></a>
    </div></footer>
  </div>;
}
