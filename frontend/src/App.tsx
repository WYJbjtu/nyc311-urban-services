import { useEffect, useRef, useSyncExternalStore } from 'react';
import { ArrowUpRight, ChartNoAxesColumn, Database, Map, RefreshCw, Search } from 'lucide-react';
import { readHealth, readSnapshot, type Snapshot } from './api/snapshot';
import { useApi } from './api/atlas';
import { spatialMode } from './api/neighborhood';
import { QueryResult } from './components/QueryResult';
import { useQuery } from './api/useQuery';
import { ExplorePage } from './pages/Explore';
import { Analysis } from './pages/Analysis';
import { NeighborhoodAnalysis } from './pages/NeighborhoodAnalysis';
import { SearchPage } from './pages/Search';
import { LabPage } from './pages/Lab';
import { fromLink, href, type Scope } from './analysis/scope';
import { DetailedSearch, Explore } from './pages/Workspaces';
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

function DistrictWorkspace({
  page,
  v,
  snapshot,
  params,
}: {
  page: string;
  v: Scope;
  snapshot: Snapshot;
  params: URLSearchParams;
}) {
  const mode = useApi('spatial-mode', {}, spatialMode);
  return (
    <QueryResult query={mode}>
      {({ local_review }) => {
        const edition = { ...snapshot, localReview: local_review };
        if (params.has('area'))
          return page === 'quick-analysis' && local_review ? (
            <NeighborhoodAnalysis v={v} params={params} snapshot={edition} />
          ) : (
            <p role="status">Neighborhood results are unavailable here.</p>
          );
        if (page === 'explore') return <ExplorePage snapshot={edition} v={v} />;
        if (page === 'quick-analysis') return <Analysis snapshot={edition} v={v} />;
        return <SearchPage snapshot={edition} v={v} />;
      }}
    </QueryResult>
  );
}

export function App() {
  const route = useSyncExternalStore(subscribe, readRoute);
  const [path, params = ''] = route.split('?');
  const spatialParams = new URLSearchParams(params);
  const hasArea = spatialParams.has('area');
  const page = pages.find((p) => path === `/${p.id}`);
  const main = useRef<HTMLElement>(null);
  const previous = useRef(route);
  const health = useQuery(readHealth);
  const snapshot = useQuery(readSnapshot);
  const data = snapshot.state.kind === 'ready' ? snapshot.state.data : null;
  const linked = data ? fromLink(data, params) : null;
  const shared = linked ? { ...linked, agency_code: '', channel: '', status: '' } : null;
  const scope = page?.id === 'detailed-search' ? linked : shared;
  let unsupportedDistrict = false;
  if (page?.id === 'explore' && linked?.district) {
    spatialParams.forEach((value, key) => {
      if (
        !Object.keys(linked).includes(key) ||
        spatialParams.getAll(key).length !== 1 ||
        (value && ['agency_code', 'channel', 'status'].includes(key))
      )
        unsupportedDistrict = true;
    });
  }
  useEffect(() => {
    document.title = `${page?.name ?? 'Page not found'} · CityQuery`;
    if (previous.current !== route) main.current?.focus();
    previous.current = route;
  }, [page, route]);

  return (
    <div className="app-shell">
      <a
        className="skip-link"
        href="#main-content"
        onClick={(e) => {
          e.preventDefault();
          main.current?.focus();
        }}
      >
        Skip to content
      </a>
      <header className="masthead">
        <div className="frame masthead-row">
          <a href="#/explore" className="brand" aria-label="CityQuery home">
            <Map size={28} strokeWidth={1.5} aria-hidden="true" />
            CityQuery
          </a>
          <span className="edition">NYC 311</span>
          <div className="connection">
            <span role="status">
              {health.state.kind === 'ready'
                ? 'API online'
                : health.state.kind === 'loading'
                  ? 'Checking API…'
                  : 'API unavailable'}
            </span>
            <button
              type="button"
              className="refresh"
              aria-label="Refresh snapshot and API status"
              onClick={() => {
                health.reload();
                snapshot.reload();
              }}
            >
              <RefreshCw size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
        <nav aria-label="Primary" className="primary-nav">
          <ul className="frame">
            {pages.map(({ id, name, icon: Icon }) => (
              <li key={id}>
                <a
                  href={
                    shared &&
                    data?.edition?.verified &&
                    id !== 'database-lab' &&
                    page?.id !== 'database-lab'
                      ? hasArea && page?.id === 'quick-analysis' && id === page.id
                        ? '#' + route
                        : href(id, id === 'detailed-search' && scope ? scope : shared)
                      : `#/${id}`
                  }
                  aria-current={page?.id === id ? 'page' : undefined}
                >
                  <Icon size={18} strokeWidth={1.7} aria-hidden="true" />
                  {name}
                </a>
              </li>
            ))}
          </ul>
        </nav>
      </header>
      <main id="main-content" tabIndex={-1} ref={main} className="frame workspace">
        <h1>{page?.name ?? 'Page not found'}</h1>
        {hasArea && (page?.id !== 'quick-analysis' || !linked?.district || !data?.edition?.verified) ? (
          <p role="status">
            This neighborhood scope is unavailable here. No neighborhood records or reports are shown.
          </p>
        ) : unsupportedDistrict ? (
          <p role="alert">
            Unsupported district map filters. <a href="#/explore">Reset Explore</a> to choose a supported
            cohort.
          </p>
        ) : page?.id === 'database-lab' ? (
          <LabPage />
        ) : data?.edition && scope && page ? (
          !data.edition.verified ? (
            <p role="status">
              Coverage is not verified for this snapshot. No complete period is available.
            </p>
          ) : scope.district && linked ? (
            <DistrictWorkspace
              page={page.id}
              v={hasArea ? linked : scope}
              snapshot={data}
              params={spatialParams}
            />
          ) : page.id === 'explore' ? (
            <ExplorePage snapshot={data} v={scope} />
          ) : page.id === 'quick-analysis' ? (
            <Analysis snapshot={data} v={scope} />
          ) : (
            <SearchPage snapshot={data} v={scope} />
          )
        ) : page?.id === 'explore' ? (
          <Explore snapshot={snapshot} />
        ) : page?.id === 'quick-analysis' ? (
          <QuickAnalysis snapshot={snapshot} />
        ) : page?.id === 'detailed-search' ? (
          <DetailedSearch snapshot={snapshot} />
        ) : (
          <a href="#/explore">Return to Explore</a>
        )}
      </main>
      <footer>
        <div className="frame footer-row">
          <span>CityQuery · Local snapshot</span>
          <a href="https://data.cityofnewyork.us/d/erm2-nwe9">
            Source: NYC Open Data <ArrowUpRight size={14} aria-hidden="true" />
          </a>
        </div>
      </footer>
    </div>
  );
}
