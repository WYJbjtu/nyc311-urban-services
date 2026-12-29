import { lazy, Suspense, useCallback, useMemo, useRef, useState, type CSSProperties } from 'react';
import { atlasLink, boundsFor, families, fitPeriod, isCdta, isStation, latest, readView, resolution, sourceOf, validPeriod, type Family, type View } from '../analysis/atlasLayers';
import { interior, type Area } from '../analysis/cartography';
import { scaleFor, toneFor } from '../analysis/palettes';
import { t as tr, useLanguage } from '../i18n';
import { nameOf, researchText } from '../analysis/research';
import { type DayRange } from '../analysis/dates';
import { useApi } from '../api/atlas';
import { getJson } from '../api/client';
import { areaCode, surveyAtlas, surveyShapes, useLayer, type MapRow } from '../api/mapLayers';
import { catalogue, type Dataset } from '../api/research';
import type { Snapshot } from '../api/snapshot';
import { useQuery } from '../api/useQuery';
import { AtlasFilters, AtlasNavigation, SourceSwitch } from '../components/AtlasControls';
import { AtlasSummary, display, MapLegend } from '../components/AtlasSummary';
import { shapes } from '../components/AtlasMap';
import { QueryResult } from '../components/QueryResult';
import { SchematicMap } from '../components/SchematicMap';
import './urban-atlas.css';

const StreetAtlas = lazy(() => import('../components/StreetAtlas'));
const distance = ([lon, lat]: number[], r: MapRow) => Math.hypot(.76 * (r.lon! - lon), r.lat! - lat);
function Plate({ v, snapshot, valid, edit }: {
  v: View; snapshot: Snapshot; valid: boolean; edit: (patch: Partial<View>) => void;
}) {
  const language = useLanguage();
  const [highlight, hover] = useState('');
  const [station, selectPoint] = useState('');
  const [tractLayer, showTracts] = useState(false);
  const shapesQuery = useQuery(shapes);
  const native = isCdta(v) ? v.borough : '';
  const surveyQuery = useQuery(useCallback((signal: AbortSignal) => native ?
    getJson('/api/v1/research/map/boundaries', signal, surveyShapes, new URLSearchParams({ borough: native })) : Promise.resolve([]), [native]));
  const geo = shapesQuery.state.kind === 'ready' ? shapesQuery.state.data : null;
  const survey = surveyQuery.state.kind === 'ready' ? surveyQuery.state.data : null;
  const atlas = useMemo(() => native ? geo && survey?.length ? surveyAtlas(geo, survey) : null : geo, [geo, native, survey]);
  const layer = useLayer(v, snapshot, valid);
  const street = !!v.district;
  const data = layer.state.kind === 'ready' ? layer.state.data : null;
  const level = resolution(v);
  const points = isStation(v);
  const tracts = !!v.district && level === 'cdta' && tractLayer;
  const context = points || (!!v.borough && level === 'borough');
  const selected = atlas?.features.find(f => String(f.properties.district) === v.district);
  const stations = useMemo(() => {
    if (!data || !points) return [];
    const city = data.rows.filter(r => r.borough);
    const local = city.filter(r => !v.borough || r.borough === v.borough);
    const anchor = selected ?? geo?.features.find(f => f.properties.district === null && f.properties.borough === v.borough);
    if (!anchor || (local.length && !selected)) return local;
    // The drawing covers NYC only. Name the actual site, even across borough lines.
    const origin = interior(anchor);
    return city.sort((a, b) => distance(origin, a) - distance(origin, b));
  }, [points, data, selected, geo, v.borough]);
  const scale = useMemo(() => scaleFor(v.metric, data?.rows.filter(r => !points || r.borough).map(r => r.value) ?? [], data?.cityCount), [v.metric, data, points]);
  const selectedCode = points ? (stations.find(r => r.code === station)?.code ?? stations[0]?.code ?? '') :
    level === 'borough' ? v.borough : selected ? areaCode(selected) : '';
  const row = selectedCode ? data?.rows.find(r => r.code === selectedCode) : v.district ? undefined : data?.parent;
  const byCode = new Map(data?.rows.map(r => [r.code, r]));
  const pins = useMemo(() => points ? stations.filter(r => !v.borough || r.borough === v.borough).map(r => ({
    code: r.code, label: `${r.name}: ${display(r.value)} ${tr(data?.unit ?? '')}${r.partial ? tr(' (partial)') : ''}`,
    lon: r.lon!, lat: r.lat!, fill: scale.color(r.value), selected: r.code === selectedCode,
  })) : undefined, [points, stations, v.borough, data, scale, selectedCode, language]);
  const navigate = (patch: Partial<View>) => {
    hover(''); selectPoint(''); edit(patch);
  };
  const go = (borough: string, district: string) => navigate({ borough, district });
  const activate = (code: string) => {
    if (points) selectPoint(code);
    else if (level === 'borough') go(code, '');
    else {
      const found = atlas?.features.find(f => areaCode(f) === code);
      if (found?.properties.district) go(v.borough, String(found.properties.district));
    }
  };
  const describe = (f: Area) => {
    const r = byCode.get(areaCode(f));
    const name = f.properties.name ? researchText(f.properties.name) : (f.properties.district ? tr('District {number}', { number: f.properties.district % 100 }) : tr(nameOf(f.properties.borough)));
    return !r || context ? `${name} · ${tr(v.borough ? 'Open street map' : 'Open districts')}` :
      `${name} · ${display(r.value)} ${tr(data?.unit ?? '')}${r.partial ? tr(' (partial)') : ''}`;
  };
  return <>
    <AtlasNavigation v={v} edit={navigate} survey={survey ?? []} />
    <div className="atlas-workbench">
      <section className="atlas-stage" aria-label={tr('Map and legend')}>
        {street && geo ? <Suspense fallback={<p className="message" role="status">{tr('Opening street map…')}</p>}>
          <StreetAtlas v={v} geo={geo} selected={selected} row={row} scale={scale} stations={stations} selectPoint={selectPoint} valid={valid}
            showTracts={tracts} toggle={showTracts} />
        </Suspense> : atlas ? <SchematicMap geo={atlas} borough={v.borough}
          fill={f => context ? 'url(#reference)' : scale.color(byCode.get(areaCode(f))?.value ?? null)}
          highlight={highlight} hover={hover} describe={describe} choose={go}
          points={pins} selectPoint={selectPoint} /> : null}
        {!geo && <QueryResult query={shapesQuery}>{() => null}</QueryResult>}
        {native && !survey && <QueryResult query={surveyQuery}>{() => null}</QueryResult>}
        {data && !tracts && <MapLegend data={data} scale={scale} v={v} />}
        {!street && <p className="atlas-instruction">{tr(!v.borough ? 'Select a borough to explore local areas.' :
          native ? 'Select a CDTA to open its street map.' : 'Select a district to open its street map.')}
          {context && tr(' Hatched areas are navigation boundaries only.')}</p>}
      </section>
      <div className="atlas-inspection">
        {valid && <QueryResult query={layer}>{result => result && <AtlasSummary mapped {...{ v, data: result, scale, row, selectedCode, snapshot, highlight, hover, activate, stations }} />}</QueryResult>}
      </div>
    </div>
  </>;
}

function Workspace({ view, snapshot, datasets, search }: { view: View; snapshot: Snapshot; datasets: Dataset[]; search: URLSearchParams }) {
  const source = sourceOf(view.metric)!;
  const bounds = boundsFor(view, datasets);
  const v = !search.has('from') && !search.has('through') && bounds && source !== 'acs' ? { ...view, ...latest(bounds) } : view;
  const valid = validPeriod(v, datasets) && (source !== '311' || !!snapshot.edition?.verified);
  const [adjustment, note] = useState<{ link: string; messages: string[] }>();
  const previous = useRef<DayRange | undefined>(undefined);
  function edit(patch: Partial<View>, adjust = false) {
    const next = { ...v, ...patch };
    const change = sourceOf(next.metric) !== source;
    if (change && source !== 'acs' && valid) previous.current = { from: v.from, through: v.through };
    if (change && source === 'acs' && previous.current) Object.assign(next, previous.current);
    const fitted = adjust ? fitPeriod(next, datasets) : null;
    const link = atlasLink({ ...next, ...fitted?.range });
    const messages = [fitted?.note || '', change && sourceOf(next.metric) === 'acs' ? 'Survey editions replace the observation period.' : '',
      v.district && isCdta(next) !== isCdta(v) ? 'The corresponding navigation area is shown. CDTA and community district boundaries differ.' : '',
      v.bedrooms && patch.metric === 'zori' ? 'ZORI is an all-homes index.' : ''].filter(Boolean);
    note({ link, messages });
    location.hash = link;
  }
  const switchSource = (key: Family) => {
    if (key === source) return;
    edit({ metric: families[key].metrics[0], category: '', severity: '', category_label: '', bedrooms: '', vintage: 'acs1_2025', unit: 'county', weather: 'grid' }, true);
  };
  const reset = () => {
    const next = { ...v, metric: families[source].metrics[0], vintage: 'acs1_2025', unit: 'county', weather: 'grid' } as View;
    const defaults = boundsFor(next, datasets);
    edit({ ...next, ...(defaults && source !== 'acs' ? latest(defaults) : {}), category_label: '', bedrooms: '', severity: '', category: '' });
  };
  return <div className="urban-atlas" style={{ '--source-ink': toneFor(v.metric) } as CSSProperties}>
    <SourceSwitch source={source} choose={switchSource} />
    <AtlasFilters {...{ v, snapshot, bounds, valid, edit, reset }} />
    {!valid ? <p className="atlas-warning" role="alert">{bounds ? tr('Choose ordered dates from {from} through {through}.', { from: bounds.from, through: bounds.through }) : tr('No verified coverage for this selection.')}</p> :
      !!adjustment?.messages.length && adjustment.link === location.hash && <p className="atlas-adjustment" role="status">{adjustment.messages.map(m => tr(m)).join(' ')}</p>}
    <Plate {...{ v, snapshot, valid, edit }} />
  </div>;
}
export default function UrbanAtlas({ snapshot, search }: { snapshot: Snapshot; search: URLSearchParams }) {
  const q = useApi('research/status', {}, catalogue);
  const view = readView(search, snapshot);
  if (!view) return <p role="alert">{tr('Unsupported map filters or geography.')}{' '}
    {!search.has('metric') && ['status','agency_code','channel'].some(k => search.get(k)) &&
      <a href={`#/detailed-search?${search}`}>{tr('Use request filters in Detailed Search.')}</a>}{' '}
    <a href="#/explore">{tr('Reset Explore')}</a></p>;
  return <QueryResult query={q}>{datasets => <Workspace {...{ view, snapshot, datasets, search }} />}</QueryResult>;
}
