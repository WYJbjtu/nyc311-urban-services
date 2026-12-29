import { lazy, Suspense, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { ArrowUpRight, CalendarClock, ChartNoAxesColumn, ChevronDown, Database, Map, MessageSquare, RefreshCw, Search } from 'lucide-react';
import { replacement } from './analysis/workspaceLinks';
import './navigation.css';
import { researchMode } from './api/assistant';
import { setLanguage, t, useLanguage, type Language } from './i18n';
import './language.css';
import { readHealth, readSnapshot, type Snapshot } from './api/snapshot';
import { useApi } from './api/atlas';
import { spatialMode } from './api/neighborhood';
import { QueryResult } from './components/QueryResult';
import { useQuery, type Query } from './api/useQuery';
import { fromLink, href, type Scope } from './analysis/scope';
import { DetailedSearch, Explore } from './pages/Workspaces';
import { QuickAnalysis } from './pages/QuickAnalysis';

const Analysis = lazy(() => import('./pages/Analysis').then(m => ({ default: m.Analysis })));
const SearchPage = lazy(() => import('./pages/Search').then(m => ({ default: m.SearchPage })));
const DataStatus = lazy(() => import('./pages/DataStatus').then(m => ({ default: m.DataStatus })));
const ResearchLab = lazy(() => import('./pages/DataStatus').then(m => ({ default: m.ResearchLab })));
const LabPage = lazy(() => import('./pages/Lab').then(m => ({ default: m.LabPage })));
const Assistant = lazy(() => import('./pages/Assistant').then(m => ({ default: m.Assistant })));
const ResearchWorkspace = lazy(() => import('./pages/ResearchWorkspace').then(m => ({ default: m.ResearchWorkspace })));
const UrbanAtlas = lazy(() => import('./pages/UrbanAtlas'));
const ExplorePage = import.meta.env.RESEARCH_BUILD ? null : lazy(() => import('./pages/Explore').then(m => ({ default: m.ExplorePage })));
const NeighborhoodAnalysis = lazy(() => import('./pages/NeighborhoodAnalysis').then(m => ({ default: m.NeighborhoodAnalysis })));

const assistant = { id: 'assistant', name: 'AI Assistant', icon: MessageSquare } as const;
const status = { id: 'data-status', name: 'Data Status', icon: CalendarClock } as const;
const Original = ({ children }: { children: React.ReactNode; page: string; params?: string; snapshot?: Query<Snapshot> }) => <>{children}</>;
const standard = [
  { id: 'explore', name: 'Explore', icon: Map },
  { id: 'quick-analysis', name: 'Quick Analysis', icon: ChartNoAxesColumn },
  { id: 'detailed-search', name: 'Detailed Search', icon: Search },
  { id: 'database-lab', name: 'Database Lab', icon: Database },
] as const;
const primary = [assistant, standard[0], standard[1], standard[2]];
const secondary = [standard[3], status];
const researchPages = [...primary, ...secondary];
const readRoute = () => window.location.hash.slice(1);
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
            <p role="status">{t('Neighborhood results are unavailable here.')}</p>
          );
        if (page === 'explore' && ExplorePage) return <ExplorePage snapshot={edition} v={v} />;
        if (page === 'quick-analysis') return <Analysis snapshot={edition} v={v} />;
        return <SearchPage snapshot={edition} v={v} />;
      }}
    </QueryResult>
  );
}

export function App() {
  const language = useLanguage();
  const raw = useSyncExternalStore(subscribe, readRoute);
  const local = location.port === '18733';
  const mapLink = local && /^\/(explore|map|transit-map)\/?(?:\?(.*))?$/.exec(raw);
  const route = mapLink ? replacement(mapLink[2] ?? '', mapLink[1] === 'transit-map').slice(1) : raw || (local ? '/assistant' : '/explore');
  useEffect(() => {
    if (raw && raw !== route) history.replaceState(history.state, '', '#' + route);
  }, [raw, route]);
  const [path, params = ''] = route.split('?');
  const spatialParams = new URLSearchParams(params);
  const hasArea = spatialParams.has('area');
  const research = useQuery(researchMode);
  const capability = research.state.kind === 'ready' ? research.state.data : null;
  const pages = local ? researchPages : standard;
  const page = pages.find((p) => path === `/${p.id}`);
  const Workspace = capability && page && ['quick-analysis', 'detailed-search'].includes(page.id)
    ? ResearchWorkspace : Original;
  // These two workspaces update the hash in place. Keep their local selections,
  // chart disclosures and Leaflet viewport mounted across filter changes.
  const workspaceKey = capability && page?.id === 'explore' ? 'atlas' :
    page?.id === 'quick-analysis' && spatialParams.get('view') === 'region' ? 'region' : route;
  // Keep the conversation in this tab only. Do not remount it with the route key or
  // persist its capability, prompt or local results in a URL or browser storage.
  const inAssistant = page?.id === 'assistant';
  const [visitedAssistant, setVisitedAssistant] = useState(false);
  useEffect(() => { if (inAssistant) setVisitedAssistant(true); }, [inAssistant]);
  const main = useRef<HTMLElement>(null);
  const previous = useRef(path);
  const menu = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    function outside(e: PointerEvent) {
      if (menu.current && !menu.current.contains(e.target as Node)) menu.current.open = false;
    }
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, []);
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
    document.title = `${t(page?.name ?? 'Page not found')} · CityQuery`;
    // Only page transitions move focus. A filter change is not a new page.
    if (previous.current !== path) main.current?.focus();
    previous.current = path;
  }, [page, path, language]);

  return (
    <div className={local ? 'app-shell research-shell' : 'app-shell'}>
      <a
        className="skip-link"
        href="#main-content"
        onClick={(e) => {
          e.preventDefault();
          main.current?.focus();
        }}
      >
        {t('Skip to content')}
      </a>
      <header className="masthead">
        <div className="frame masthead-row">
          <a href={local ? '#/assistant' : '#/explore'} className="brand" aria-label={t('CityQuery home')}>
            {local ? <ChartNoAxesColumn size={28} strokeWidth={1.5} aria-hidden /> : <Map size={28} strokeWidth={1.5} aria-hidden />}
            CityQuery
          </a>
          <span className="edition">{local ? t('NYC urban intelligence') : 'NYC 311'}</span>
          <div className="connection">
            {local && <details className="technical-menu" ref={menu} onKeyDown={e => {
              if (e.key === 'Escape') { e.currentTarget.open = false; e.currentTarget.querySelector('summary')?.focus(); }
            }}>
              <summary aria-label={t('Research & maintenance')}><Database size={16} aria-hidden /><span>{t('Research')}</span><ChevronDown size={14} aria-hidden /></summary>
              <nav aria-label={t('Research & maintenance')}>
                {secondary.map(({ id, name, icon: Icon }) => <a key={id} href={`#/${id}`} aria-current={page?.id === id ? 'page' : undefined}
                  onClick={() => { if (menu.current) menu.current.open = false; }}><Icon size={16} aria-hidden />{t(name)}</a>)}
              </nav>
            </details>}
            <select className="language-select" aria-label={t('Language')} value={language}
              onChange={event => setLanguage(event.target.value as Language)}>
              <option lang="zh-CN" value="zh-CN">中文</option>
              <option lang="en" value="en">English</option>
            </select>
            <span role="status">
              {t(health.state.kind === 'ready' ? 'API online' : health.state.kind === 'loading'
                ? 'Checking API…' : 'API unavailable')}
            </span>
            <button
              type="button"
              className="refresh"
              aria-label={t('Refresh snapshot and API status')}
              onClick={() => {
                health.reload();
                snapshot.reload();
              }}
            >
              <RefreshCw size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
        <nav aria-label={t('Primary')} className="primary-nav">
          <ul className="frame">
            {(local ? primary : standard).map(({ id, name, icon: Icon }) => (
              <li key={id}>
                <a
                  href={
                    shared &&
                    data?.edition?.verified &&
                    id !== 'database-lab' && id !== 'assistant' &&
                    page?.id !== 'database-lab' && page?.id !== 'assistant' && page?.id !== 'data-status' &&
                    !spatialParams.has('metric') && !(capability && (!spatialParams.size || spatialParams.get('view') === 'region'))
                      ? hasArea && page?.id === 'quick-analysis' && id === page.id
                        ? '#' + route
                        : href(id, id === 'detailed-search' && scope ? scope : shared)
                      : `#/${id}`
                  }
                  aria-current={page?.id === id ? 'page' : undefined}
                >
                  <Icon size={18} strokeWidth={1.7} aria-hidden="true" />
                  {t(name)}
                </a>
              </li>
            ))}
          </ul>
        </nav>
      </header>
      <main id="main-content" tabIndex={-1} ref={main} className="frame workspace">
        <h1>{t(page?.name ?? 'Page not found')}</h1>
        <Suspense fallback={<p className="message" role="status">{t('Opening workspace…')}</p>}>
        {capability && (inAssistant || visitedAssistant) &&
          <Assistant capability={capability} snapshot={data} activePage={inAssistant} />}
        <Workspace page={page?.id ?? ''} params={params} snapshot={snapshot} key={workspaceKey}>
        {local && !capability ? (
          <QueryResult query={research}>{() => <p role="status">{t('Research workspace unavailable.')}</p>}</QueryResult>
        ) : page?.id === 'explore' && capability && !hasArea ? (
          <QueryResult query={snapshot}>{(s) => <UrbanAtlas snapshot={s} search={spatialParams} />}</QueryResult>
        ) : hasArea && (page?.id !== 'quick-analysis' || !linked?.district || !data?.edition?.verified) ? (
          <p role="status">
            {t('This neighborhood scope is unavailable here. No neighborhood records or reports are shown.')}
          </p>
        ) : unsupportedDistrict ? (
          <p role="alert">
            {t('Unsupported district map filters.')} <a href="#/explore">{t('Reset Explore')}</a> {t('to choose a supported cohort.')}
          </p>
        ) : inAssistant && capability ? null : page?.id === 'data-status' ? (
          <DataStatus />
        ) : page?.id === 'database-lab' ? (
          capability ? <ResearchLab /> : <LabPage />
        ) : data?.edition && scope && page ? (
          !data.edition.verified ? (
            <p role="status">
              {t('Coverage is not verified for this snapshot. No complete period is available.')}
            </p>
          ) : scope.district && linked ? (
            <DistrictWorkspace
              page={page.id}
              v={hasArea ? linked : scope}
              snapshot={data}
              params={spatialParams}
            />
          ) : page.id === 'explore' && ExplorePage ? (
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
          local ? <a href="#/assistant">{t('Return to investigation')}</a> : <a href="#/explore">{t('Return to Explore')}</a>
        )}
        </Workspace>
        </Suspense>
      </main>
      <footer>
        <div className="frame footer-row">
          <span>{t('CityQuery · Local snapshot')}</span>
          {capability ? <a href="#/data-status">{t('Sources, editions & coverage')}</a> :
            <a href="https://data.cityofnewyork.us/d/erm2-nwe9">
              {t('Source: NYC Open Data')} <ArrowUpRight size={14} aria-hidden="true" />
            </a>}
        </div>
      </footer>
    </div>
  );
}
