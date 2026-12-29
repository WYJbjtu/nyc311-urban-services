import { useState } from 'react';
import { ArrowRight, ChevronRight } from 'lucide-react';
import { families, isCdta, isStation, metricName, periodLabel, resolution, scopeOf, sourceOf, type View } from '../analysis/atlasLayers';
import { mapInk, type Scale } from '../analysis/palettes';
import { apiParams, href } from '../analysis/scope';
import { nameOf, periodText, researchText, violationLabel } from '../analysis/research';
import { categoryLabel, t } from '../i18n';
import { format, useApi } from '../api/atlas';
import { decodeLayer, marketParams, singleMonth, type MapData, type MapRow } from '../api/mapLayers';
import type { Snapshot } from '../api/snapshot';
import { Profile } from './RegionalProfile';
import './regional-summary.css';
import { QueryResult } from './QueryResult';
import { TrendSnapshot } from './Trend';
import { SelectField } from './Filters';

export function display(v: number | null | undefined) {
  return v == null ? '—' : v !== 0 && Math.abs(v) < .005 ? (v < 0 ? '>−0.005' : '<0.005') : format(v);
}
export function MapLegend({ data, scale, v }: { data: MapData; scale: Scale; v: View }) {
  const { colors, stops } = scale;
  const context = !!v.borough && resolution(v) === 'borough';
  return <div className="atlas-legend" aria-label={t('Map legend')}>
    <strong>{t(isStation(v) ? 'Weather station' : context ? 'Borough reference' : 'Scale')} · {t(data.unit)}</strong>
    {v.metric !== 'temperature' && <span><i style={{ background: mapInk.zero }} />0</span>}
    {colors.map((color, i) => <span key={color}><i style={{ background: color }} />
      {!stops.length ? t('Positive') : i === 0 ? `< ${format(stops[0])}` : i === stops.length ? `${format(stops[i - 1])}+` :
        `${format(stops[i - 1])}–<${format(stops[i])}`}</span>)}
    {data.rows.some(r => r.value == null) && <span><i style={{ background: mapInk.missing }} />{t('Missing')}</span>}
    {!v.district && (context || isStation(v)) && <span><i className="unmapped" />{t('Navigation only')}</span>}
    {v.district && <span><i className="selected" />{t('Selected boundary')}</span>}
  </div>;
}
function ProviderList({ v }: { v: View }) {
  const q = useApi('research/map', { ...marketParams(v), level: 'provider', borough: v.borough }, decodeLayer);
  const [code, select] = useState('');
  return <QueryResult query={q}>{data => {
    const row = data.rows.find(r => r.code === code);
    return data.rows.length ? <section className="atlas-lookup">
      <SelectField name={t(v.metric === 'asking' ? 'StreetEasy neighborhood' : 'Zillow ZIP')} value={row?.code || ''} onChange={select}>
        <option value="">{t('Look up a provider area…')}</option>
        {data.rows.map(r => <option value={r.code} key={r.code}>{r.name}</option>)}
      </SelectField>
      {row && <p><b>{row.name}</b> · {row.value == null ? t('No observation') : `${display(row.value)} ${t(data.unit)}`}</p>}
      <small>{t('Separate series in {area}. Not a district estimate.', { area: t(nameOf(v.borough)) })}</small>
    </section> : <p>{t('No local series available for this borough.')}</p>;
  }}</QueryResult>;
}
function RegionLinks({ v }: { v: View }) {
  const source = sourceOf(v.metric)!;
  if (source === '311' && !v.metric.startsWith('per_')) return <div className="card-actions">
    <a href={href('quick-analysis', scopeOf(v))}>{t('Analyze requests')} <ArrowRight size={14} /></a>
    <a href={href('detailed-search', scopeOf(v))}>{t('View records')}</a>
  </div>;
  const hpd = source === 'hpd';
  const standard = !(hpd && (v.category || (v.severity && v.severity !== 'C') || v.metric !== 'violations')) &&
    !isStation(v) && !v.bedrooms && !(source === 'acs' && v.vintage !== 'acs1_2025');
  const p = new URLSearchParams({ metric: hpd && v.severity === 'C' ? 'class_c' : v.metric });
  if (v.borough) p.set('borough', v.borough);
  if (v.category_label) p.set('category_label', v.category_label);
  if (source !== 'acs') { p.set('from', v.from); p.set('through', v.through); }
  const label = source === 'acs' ? v.borough ? 'County estimate' : 'Compare counties' : v.borough ? 'Borough trend' : 'Compare regions';
  return <div className="card-actions">
    {standard ? <><a href={`#/quick-analysis?${p}&grain=${v.borough && source !== 'acs' ? 'month' : 'borough'}`}>{t(label)} <ArrowRight size={14} /></a>
      <a href={`#/detailed-search?${p}&grain=borough`}>{t('Borough data')}</a></> : <a href="#/data-status">{t('Source coverage')}</a>}
    {source === 'rental' && <a href="#/detailed-search?metric=hud">{t('HUD fiscal standards')}</a>}
  </div>;
}
function Measure({ row, v, data }: { row?: MapRow; v: View; data: MapData }) {
  const values = isStation(v) || v.district ? [] : data.rows.flatMap(r => r.value == null ? [] : [r.value]);
  const unit = t(data.unit);
  const days = sourceOf(v.metric) === 'weather';
  return <div className="atlas-measure">
    <strong>{row ? row.value == null ? t('Unavailable') : display(row.value) : values.length ?
      `${display(Math.min(...values))} – ${display(Math.max(...values))}` : t('No observations')}</strong>
    <span>{!row && values.length > 0 && `${t('Range')} · `}{unit}</span>
    {row?.partial && <small>{t('Partial or provisional observation')}</small>}
    {row?.moe != null && <small>{t('90% margin of error: ±{value}', { value: display(row.moe) })}</small>}
    {row?.n != null && <small>{days ? t('{count} observed days', { count: format(row.n) }) : row.base != null ?
      `${format(row.n)} × ${v.metric === 'per_100_buildings' ? '100' : '1,000'} / ${format(row.base)}` :
      sourceOf(v.metric) === 'rental' ? t('{count} published months', { count: row.n }) : ''}</small>}
    {row?.stats && <small>{[
      v.metric !== 'requests' && t('{count} requests', { count: format(row.stats.count) }),
      v.metric !== 'closed' && row.stats.closed_percent != null && t('{value}% closed', { value: display(row.stats.closed_percent) }),
      v.metric !== 'hours' && row.stats.hours != null && t('{value} h median closure', { value: display(row.stats.hours) }),
      v.district && data.parent?.stats?.count && t('{value}% of borough requests', { value: display(100 * row.stats.count / data.parent.stats.count) }),
      !v.district && data.cityCount && t('{value}% of NYC requests', { value: display(100 * row.stats.count / data.cityCount) }),
    ].filter(Boolean).join(' · ')}</small>}
  </div>;
}
function AdditionalRequests({ v, snapshot }: { v: View; snapshot: Snapshot }) {
  const scope = scopeOf(v);
  const p = apiParams(scope, snapshot);
  const [open, set] = useState(false);
  if (!p) return null;
  return <details onToggle={e => set(e.currentTarget.open)}><summary>{t('Request trends, problems & agencies')}</summary>
    {open && <><TrendSnapshot v={scope} p={p} snapshot={snapshot} panel /><Profile v={scope} p={p} snapshot={snapshot} /></>}
  </details>;
}
export function AtlasSummary({ v, data, scale, row, selectedCode, snapshot, highlight, hover, activate, stations, mapped = false }: {
  mapped?: boolean; v: View; data: MapData; scale: Scale; row?: MapRow; selectedCode: string; snapshot: Snapshot;
  highlight: string; hover: (code: string) => void; activate: (code: string) => void; stations: MapRow[];
}) {
  const level = resolution(v);
  const district = level === 'district' || level === 'cdta';
  const source = sourceOf(v.metric)!;
  const context = !district && !!v.borough && !isStation(v);
  const rows = isStation(v) ? stations : data.rows.filter(r => !district || r.borough === v.borough)
    .sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity));
  const max = Math.max(0, ...rows.map(r => r.value ?? 0)), min = Math.min(0, ...rows.map(r => r.value ?? 0));
  const percent = (val: number) => `${100 * val / (max - min || 1)}%`;
  const placeName = (r: MapRow) => isStation(v) ? r.name : researchText(r.name);
  const header = row ? (v.district && level === 'district' ? `${t(nameOf(v.borough))} · ` : '') + placeName(row) :
    t(isStation(v) ? 'Reporting stations' : 'Five boroughs');
  return <aside className="atlas-summary" aria-label={t('Regional statistics')}>
    <header>
      <div className="atlas-eyebrow">{t(metricName(v.metric))}</div>
      <h2 className="place">{header}</h2>
      <p>{source === 'acs' ? t(periodLabel(v)) : periodText(periodLabel(v))}</p>
      {source === 'hpd' && (v.category || v.severity) && <small title={v.category}>{[
        v.severity && t('Class {code}', { code: v.severity }), v.severity === 'C' && t('Immediately hazardous'), violationLabel(v.category),
      ].filter(Boolean).join(' · ')}</small>}
      {v.category_label && <small title={v.category_label}>{categoryLabel(v.category_label)}</small>}
      {source === 'rental' && <small>{data.source}{v.bedrooms && ` · ${t(v.bedrooms === '0' ? 'Studio' : v.bedrooms + ' bed')}`}</small>}
      <Measure row={row} v={v} data={data} />
      {context && <p className="atlas-context">{mapped ? t('{level} only. Districts are for navigation, not local values.', {
        level: t(source === 'weather' ? 'County estimate' : 'Borough reference'),
      }) : t('Borough-level data, not a neighborhood estimate.')}</p>}
      {isCdta(v) && <p className="atlas-context">{t(!v.borough ? 'Select a borough to see its CDTAs.' : 'CDTAs use whole census tracts, not community board boundaries.')}</p>}
      {isStation(v) && <p className="atlas-context">
        {row?.borough && <b>{t(nameOf(row.borough))} · {row.code}. </b>}
        {v.borough && !stations.some(s => s.borough === v.borough) && t('No reporting site in {area}.', { area: t(nameOf(v.borough)) })}{' '}
        {t(v.borough && row && row.borough !== v.borough ? 'Nearby reference only.' : 'Station observation, not an area estimate.')}{' '}
        {t(!mapped ? 'NYC reporting sites only.' : v.district ? 'NYC sites ordered by distance from a district reference point.' :
          'Only NYC reporting sites are listed. Closely spaced symbols may be hidden.')}
      </p>}
      {source === 'rental' && v.borough && (singleMonth(v) ? <ProviderList v={v} /> : <small>{t('Choose one month for local provider areas.')}</small>)}
    </header>
    <RegionLinks v={v} />
    <div className="atlas-ranking">
      <h3>{t(isStation(v) ? 'Station index' : district ? isCdta(v) ? 'CDTAs' : 'Community districts' : 'Boroughs')} <small>{t(data.unit)}</small></h3>
      {isStation(v) && rows.length > 0 && <SelectField name={t('Reporting station')} value={selectedCode} onChange={activate}>
        {!selectedCode && <option value="">{t('Choose a station')}</option>}
        {rows.map(r => <option value={r.code} key={r.code}>{r.name} · {r.code}</option>)}
      </SelectField>}
      <div className="atlas-index-list" role="group" aria-label={t('Switch comparison area')}>
        {rows.map(r => <button type="button" key={r.code} title={placeName(r)} aria-current={selectedCode === r.code || undefined}
          className={highlight === r.code ? 'active' : ''} onPointerEnter={() => hover(r.code)} onPointerLeave={() => hover('')}
          onFocus={() => hover(r.code)} onBlur={() => hover('')} onClick={() => activate(r.code)}>
          <span>{level === 'cdta' ? mapped ? r.code : `${r.code} · ${placeName(r)}` : placeName(r)}</span>
          <span className="atlas-meter" aria-hidden>{r.value != null && <i style={{ background: scale.color(r.value),
            width: percent(Math.abs(r.value)), marginLeft: percent(Math.min(r.value, 0) - min) }} />}</span>
          <b>{display(r.value)}{r.partial ? '*' : ''}</b><ChevronRight size={14} aria-hidden />
        </button>)}
      </div>
      {!rows.length && <small>{t('No observations for this selection.')}</small>}
      {rows.some(r => r.partial) && <small>{t('* Partial or provisional. Missing is not zero.')}</small>}
    </div>
    {source === '311' && !v.metric.startsWith('per_') && <AdditionalRequests v={v} snapshot={snapshot} />}
    <details><summary>{t('Geography, source & calculation')}</summary>
      <b>{researchText(data.source)}</b><p>{t(families[source].geography)} · {t(source === 'rental' && !mapped ? 'Provider areas are separate series. Local display only; no export.' : families[source].disclosure)}</p>
      {data.notes.map((note, i) => <p key={i}>{researchText(note)}</p>)}
      {row?.stats && <p>{t('{count} eligible closed requests.', { count: format(row.stats.eligible) })}</p>}
      <p>{t(v.metric === 'temperature' ? 'Fixed Celsius bands, from freezing to hot.' :
        ['closed', 'hours'].includes(v.metric) ? 'Fixed bands for all regions.' :
        v.metric === 'requests' && data.cityCount != null ? 'District bands: 25%, 65%, 100% and 150% of the city total divided by 59, rounded to requests.' :
          'Breaks use fifths of all positive observations at this resolution, including other boroughs. Ties share a color.')}</p>
    </details>
  </aside>;
}
