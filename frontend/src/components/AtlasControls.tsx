import type { MouseEvent } from 'react';
import { Building2, ChartColumn, CloudSun, House, MessagesSquare, ChevronRight } from 'lucide-react';
import { apiParams, boroughs, districtCodes, lastDay } from '../analysis/scope';
import { nameOf, violationLabel } from '../analysis/research';
import { categoryLabel, t } from '../i18n';
import { atlasLink, families, isCdta, latest, metricName, scopeOf, sourceOf, sources, type Family, type MapMetric, type View } from '../analysis/atlasLayers';
import { toneFor } from '../analysis/palettes';
import type { DayRange } from '../analysis/dates';
import { categories, type SurveyBoundary } from '../api/mapLayers';
import type { Snapshot } from '../api/snapshot';
import { useApi } from '../api/atlas';
import { ProblemPicker, SelectField } from './Filters';

type Edit = (patch: Partial<View>, adjust?: boolean) => void;
const icons = { '311': MessagesSquare, hpd: Building2, acs: ChartColumn, rental: House, weather: CloudSun };
// Keep the chosen value readable even in a two-column phone toolbar. The regional
// summary carries the full measure and units, independent of control width.
const compact: Partial<Record<MapMetric, string>> = {
  closed: 'Closed (%)', hours: 'Median hours', per_person: 'Per 1k people', per_home: 'Per 1k homes',
  violations: 'Violations', buildings: 'Buildings', per_100_buildings: 'Per 100 buildings',
  temperature: 'Mean temp.', acs_rent: 'Gross rent',
};
export function SourceSwitch({ source, choose }: { source: Family; choose: (s: Family) => void }) {
  return <div className="atlas-sources">
    <div role="group" aria-label={t('Data source')}>
      {sources.map(key => {
        const Icon = icons[key];
        return <button type="button" aria-pressed={key === source} key={key} onClick={() => choose(key)}>
          <Icon size={17} color={toneFor(key)} strokeWidth={1.9} aria-hidden />{t(families[key].name)}
        </button>;
      })}
    </div>
    <SelectField name={t('Data source')} value={source} onChange={key => choose(key as Family)}>
      {sources.map(key => <option key={key} value={key}>{t(families[key].name)}</option>)}
    </SelectField>
  </div>;
}
function HousingCategory({ v, edit }: { v: View; edit: Edit }) {
  const q = useApi('research/map/categories', {}, categories);
  return <SelectField name={t('Violation category')} value={v.category} onChange={category => edit({ category })}>
    <option value="">{t(q.state.kind === 'loading' ? 'Loading categories…' : 'All categories')}</option>
    {q.state.kind === 'ready' && q.state.data.map(s => <option value={s} title={s} key={s}>{violationLabel(s)}</option>)}
    {v.category && (q.state.kind !== 'ready' || !q.state.data.includes(v.category)) &&
      <option value={v.category} title={v.category}>{violationLabel(v.category)}</option>}
  </SelectField>;
}
export function AtlasFilters({ v, bounds, snapshot, edit, reset, valid }: {
  v: View; bounds: (DayRange & { complete: string | null }) | null; snapshot: Snapshot; edit: Edit; reset: () => void; valid: boolean;
}) {
  const source = sourceOf(v.metric)!;
  const family = families[source];
  const market = source === 'rental', survey = source === 'acs', issued = source === 'hpd';
  const scope = scopeOf(v);
  const p = source === '311' && valid && apiParams(scope, snapshot);
  const day = (d?: string) => market ? d?.slice(0, 7) : d;
  return <div className={'atlas-filters atlas-' + source} data-series={market ? v.bedrooms ? 'bedroom' : v.metric : undefined}>
    <SelectField name={t(market ? 'Market series' : 'Metric')} value={v.metric} onChange={m => edit({ metric: m as MapMetric,
      ...(m === 'zori' ? { bedrooms: '' } : {}), ...(m === 'acs_rent' ? { unit: 'county' } : {}) }, true)}>
      {family.metrics.map(m => <option value={m} key={m} title={t(metricName(m))}>{t(compact[m] ?? metricName(m))}</option>)}
    </SelectField>
    {survey && <>
      <SelectField name={t('Statistical edition')} value={v.vintage} onChange={s => edit({ vintage: s as View['vintage'],
        unit: s === 'acs5_2024' && v.metric !== 'acs_rent' ? 'cdta' : 'county' })}>
        <option value="acs1_2025">{t('2025 · 1 year')}</option><option value="acs5_2024">{t('2020–24 · 5 years')}</option>
      </SelectField>
      <SelectField name={t('Geographic unit')} value={v.unit} onChange={s => edit({ unit: s as View['unit'] })}>
        <option value="county">{t('County (borough)')}</option>
        {v.vintage === 'acs5_2024' && v.metric !== 'acs_rent' && <option value="cdta">{t('CDTA within boroughs')}</option>}
      </SelectField>
    </>}
    {source === '311' && (p ? <ProblemPicker v={scope} p={p} change={category_label => edit({ category_label })} /> :
      <label>{t('Problem category')}<input disabled readOnly value={v.category_label ? categoryLabel(v.category_label) : t('All problems')} /></label>)}
    {issued && <>
      <SelectField name={t('Violation class')} value={v.severity} onChange={severity => edit({ severity })}>
        <option value="">{t('All classes')}</option>{['Non-hazardous', 'Hazardous', 'Immediately hazardous', 'Informational'].map((desc, i) =>
          <option key={desc} title={t(desc)} value={'ABCI'[i]}>{'ABCI'[i]} · {t(i === 2 ? 'Immediate' : desc)}</option>)}
      </SelectField>
      <HousingCategory v={v} edit={edit} />
    </>}
    {source === 'weather' && <SelectField name={t('Observation type')} value={v.weather} onChange={s => edit({ weather: s as View['weather'] }, true)}>
      <option value="grid">{t('County grid')}</option><option value="station">{t('Weather stations')}</option>
    </SelectField>}
    {v.metric === 'asking' && <SelectField name={t('Bedrooms')} value={v.bedrooms} onChange={bedrooms => edit({ bedrooms }, true)}>
      <option value="">{t('All homes')}</option><option value="0">{t('Studio')}</option>
      <option value="1">{t('1 bedroom')}</option><option value="2">{t('2 bedrooms')}</option>
    </SelectField>}
    {!survey && (['from', 'through'] as const).map(key => {
      const first = key === 'from';
      if (first && v.bedrooms) return null;
      return <label key={key}>{t(v.bedrooms ? 'Observation month' : market ? (first ? 'From month' : 'Through month') :
        first ? issued ? 'Issued from' : 'From' : 'Through (inclusive)')}
        <input type={market ? 'month' : 'date'} min={day(bounds?.from)} max={day(bounds?.through)} value={day(v[key])}
          onChange={e => {
            const t = e.target.value;
            const start = t + '-01';
            if (market && t && v.bedrooms) edit({ from: start, through: lastDay(start) });
            else edit({ [key]: market && t ? first ? start : lastDay(start) : t });
          }} />
      </label>;
    })}
    {!survey && bounds && !v.bedrooms && <SelectField name={t('Date range')} value={
      v.from === latest(bounds).from && v.through === latest(bounds).through ? 'latest' :
        v.from === bounds.from && v.through === bounds.complete ? 'full' : 'custom'} onChange={key => {
      if (key === 'latest') edit(latest(bounds));
      else if (key === 'full') edit({ from: bounds.from, through: bounds.complete ?? bounds.through });
      else if (key !== 'custom') edit({ from: `${key}-01-01`, through: [bounds.complete || bounds.through, `${key}-12-31`].sort()[0] });
    }}>
      <option value="custom" disabled>{t('Custom dates')}</option>
      <option value="latest">{t('Latest full month')}</option>
      <option value="full">{t('All full months')}</option>
      {[...new Set([bounds.from, bounds.complete ?? ''].map(d => d.slice(0, 4)))].filter(year => year && year + '-01-01' >= bounds.from).map(year =>
        <option value={year} key={year}>{t('{year} · full months', { year })}</option>)}
    </SelectField>}
    <button className="link-btn atlas-reset" type="button" onClick={reset}>{t('Reset')}</button>
  </div>;
}

export function AtlasNavigation({ v, edit, survey }: { v: View; edit: Edit; survey: SurveyBoundary[] }) {
  const cdta = isCdta(v);
  const up = (e: MouseEvent<HTMLAnchorElement>, borough: string) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault(); edit({ borough, district: '' });
  };
  const label = (d: string) => cdta ? survey.find(s => String(s.district) === d)?.code || 'CDTA' : t('District {number}', { number: Number(d) % 100 });
  return <div className="atlas-navigation">
    <nav aria-label={t('Geography')} className="atlas-crumbs">
      {v.borough ? <a href={atlasLink({ ...v, borough: '', district: '' })} onClick={e => up(e, '')}>{t('New York City')}</a> : <strong>{t('New York City')}</strong>}
      {v.borough && <><ChevronRight size={15} aria-hidden />{v.district ? <a href={atlasLink({ ...v, district: '' })} onClick={e => up(e, v.borough)}>{t(nameOf(v.borough))}</a> : <strong>{t(nameOf(v.borough))}</strong>}</>}
      {v.district && <><ChevronRight size={15} aria-hidden /><strong>{cdta ? `CDTA · ${label(v.district)}` : t('Community District {number}', { number: Number(v.district) % 100 })}</strong></>}
    </nav>
    <div className="atlas-jump">
      <SelectField name={t('Borough')} value={v.borough} onChange={borough => edit({ borough, district: '' })}>
        <option value="">{t('All NYC')}</option>{boroughs.map(b => <option key={b} value={b.toUpperCase()}>{t(b)}</option>)}
      </SelectField>
      {v.borough && <SelectField name={cdta ? 'CDTA' : t('District')} value={v.district} onChange={district => edit({ district })}>
        <option value="">{t('Whole borough')}</option>
        {districtCodes(v.borough).map(d => <option value={d} key={d}>{label(d)}</option>)}
      </SelectField>}
    </div>
  </div>;
}
