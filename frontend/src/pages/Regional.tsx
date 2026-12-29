import { useState, type CSSProperties } from 'react';
import { atlasLink, boundsFor, families, fitPeriod, isCdta, isStation, latest, localReview, readView, resolution, scopeOf, sourceOf, sources, validPeriod, type Family, type View } from '../analysis/atlasLayers';
import { scaleFor, toneFor } from '../analysis/palettes';
import { apiParams, boroughs, districtCodes } from '../analysis/scope';
import { useApi, type Params } from '../api/atlas';
import { useLayer, type MapData } from '../api/mapLayers';
import { areaRead } from '../api/neighborhood';
import type { Dataset } from '../api/research';
import type { Snapshot } from '../api/snapshot';
import type { Place } from '../api/transit';
import type { Query } from '../api/useQuery';
import { AreaSummary } from '../components/AreaSummary';
import { AtlasFilters } from '../components/AtlasControls';
import { AtlasSummary } from '../components/AtlasSummary';
import { SelectField } from '../components/Filters';
import { QueryResult } from '../components/QueryResult';
import { TransitInput } from '../components/TransitInput';
import { t } from '../i18n';
import './regional.css';

const home = '#/quick-analysis?view=region';
const districtMetric = (v: View) => resolution(v) === 'district' || isCdta(v);
// Published DCP CDTA keys end in a two-digit district index. Match the
// borough AND the suffix on the actual series. Never join on area names.
const districtIndex = (borough: string, code: string) => districtCodes(borough).find(d => d.slice(1) === code.slice(-2));

function Neighborhoods({ p }: { p: Params }) {
  const list = useApi('neighborhood/areas', p, areaRead);
  const [code, select] = useState('');
  return <QueryResult query={list}>{data => <>
    <p>{t('Reported district {district} only. Unique spatial matches.', { district: p.district })} {t('Only released aggregates are available.')}</p>
    {!data.items.length ? <p>{t('No observations for this selection.')}</p> : <>
      <SelectField name="Neighborhood tabulation area" value={code} onChange={select}>
        <option value="">{t('Select an NTA code')}</option>
        {data.items.map(item => <option key={item.code} value={item.code}>{item.code}</option>)}
      </SelectField>
      {data.items.some(r => r.code === code) && <AreaSummary p={p} code={code} />}
    </>}
  </>}</QueryResult>;
}

type Selection = { v: View; edit: (patch: Partial<View>, adjust?: boolean) => void; snapshot: Snapshot };
function Summary({ v, data, edit, snapshot }: Selection & { data: MapData }) {
  const [station, select] = useState('');
  const [highlight, hover] = useState('');
  const [inspect, expand] = useState(false);
  const sites = isStation(v) ? data.rows.filter(r => r.borough && (!v.borough || r.borough === v.borough)) : [];
  const selectedCode = isStation(v) ? sites.find(r => r.code === station)?.code ?? sites[0]?.code ?? '' :
    resolution(v) === 'borough' ? v.borough : isCdta(v) ? data.rows.find(r => r.borough === v.borough && v.district && districtIndex(v.borough, r.code) === v.district)?.code ?? '' : v.district;
  const row = selectedCode ? data.rows.find(r => r.code === selectedCode) : v.district ? undefined : data.parent;
  const activate = (code: string) => {
    if (isStation(v)) select(code);
    else if (resolution(v) === 'borough') edit({ borough: code, district: '' });
    else edit({ district: isCdta(v) ? districtIndex(v.borough, code) ?? '' : code });
  };
  const p = localReview(v) && apiParams(scopeOf(v), snapshot);
  return <>
    {v.district && !row && <p role="status">{t('No observations for this selection.')}</p>}
    <AtlasSummary {...{ v, data, snapshot, row, selectedCode, highlight, hover, activate, stations: sites }}
      scale={scaleFor(v.metric, data.rows.map(r => r.value), data.cityCount)} />
    {p && <details className="research-source" onToggle={e => expand(e.currentTarget.open)}>
      <summary>{t('Neighborhood review')}</summary>
      {inspect && <Neighborhoods key={JSON.stringify(p)} p={p} />}
    </details>}
  </>;
}

function Region({ initial, datasets, snapshot, search }: { initial: View; datasets: Dataset[]; snapshot: Snapshot; search: URLSearchParams }) {
  const [term, enter] = useState('');
  const [notice, inform] = useState('');
  const bounds = boundsFor(initial, datasets);
  const source = sourceOf(initial.metric)!;
  const view = !search.has('from') && !search.has('through') && bounds && source !== 'acs' ? { ...initial, ...latest(bounds) } : initial;
  const v = districtMetric(view) ? view : { ...view, district: '' };
  const valid = validPeriod(v, datasets) && (source !== '311' || !!snapshot.edition?.verified && !!apiParams(scopeOf(v), snapshot));
  const query = useLayer(v, snapshot, valid);
  function edit(patch: Partial<View>, adjust = false, place?: Place) {
    const next = { ...v, ...patch };
    const changedLevel = isCdta(next) !== isCdta(v) || !districtMetric(next);
    if (changedLevel) next.district = '';
    if (!place && ('borough' in patch || 'district' in patch || changedLevel)) enter('');
    const fitted = adjust ? fitPeriod(next, datasets) : null;
    inform(fitted?.note || (changedLevel && v.district ? 'District filter removed: this source uses a different geography.' :
      place && !next.district ? 'Only the borough is confirmed for this selection.' : ''));
    const link = atlasLink({ ...next, ...fitted?.range });
    location.hash = `${home}&${link.split('?')[1]}`;
  }
  const choose = (place: Place) => {
    const borough = place.borough ?? '';
    if (!boroughs.some(b => b.toUpperCase() === borough)) {
      inform('No verified NYC borough. The current area is unchanged.');
      return;
    }
    const district = districtCodes(borough).includes(String(place.district)) && !isCdta(v) ? String(place.district) : '';
    edit({ borough, district }, false, place);
  };
  return <div className="region-review" style={{ '--source-ink': toneFor(source) } as CSSProperties}>
    <div className="research-controls">
      <TransitInput label="Find a public place or stop" value={term} onChange={enter} onSelect={choose} placeholder="e.g. Flushing" />
      <SelectField name="Borough" value={v.borough} onChange={borough => edit({ borough, district: '' })}>
        <option value="">{t('All NYC')}</option>
        {boroughs.map(b => <option key={b} value={b.toUpperCase()}>{t(b)}</option>)}
      </SelectField>
      {v.borough && districtMetric(v) && <SelectField name={isCdta(v) ? 'CDTA' : 'Community district'} value={v.district} onChange={district => edit({ district })}>
        <option value="">{t('Whole borough')}</option>
        {districtCodes(v.borough).map(d => <option key={d} value={d}>{isCdta(v) ? `CDTA ${d.slice(-2)}` : t('District {number}', { number: Number(d) % 100 })}</option>)}
      </SelectField>}
      <SelectField name="Data source" value={source} onChange={key => edit({ metric: families[key as Family].metrics[0],
        category_label: '', category: '', bedrooms: '', severity: '', vintage: 'acs1_2025', unit: 'county', weather: 'grid' }, true)}>
        {sources.map(key => <option key={key} value={key}>{t(families[key].name)}</option>)}
      </SelectField>
    </div>
    <AtlasFilters {...{ v, bounds, snapshot, valid, edit }} reset={() => { enter(''); inform(''); location.hash = home; }} />
    <div className="research-coverage">
      <span role="status">{t(notice || families[source].geography)}</span>
      {valid && <a href={atlasLink(v)}>{t('Explore map')}</a>}
    </div>
    {!valid ? <p role="alert">{t(bounds ? 'Choose ordered dates within the available range.' : 'No verified coverage. Select another source.')}</p> :
      <QueryResult query={query}>{data => data && <Summary {...{ v, data, edit, snapshot }} />}</QueryResult>}
  </div>;
}

export function Regional({ query, datasets, search }: { query: Query<Snapshot>; datasets: Dataset[]; search: URLSearchParams }) {
  return <QueryResult query={query}>{snapshot => {
    const params = new URLSearchParams(search);
    params.delete('view');
    const initial = readView(params, snapshot);
    return !initial ? <p role="alert">{t('Unsupported regional selection.')} <a href={home}>{t('Reset selection')}</a></p> :
      <Region {...{ initial, datasets, snapshot, search }} />;
  }}</QueryResult>;
}
