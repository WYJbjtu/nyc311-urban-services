import { useState, type CSSProperties, type ReactNode } from 'react';
import { ArrowRight } from 'lucide-react';
import { Regional } from './Regional';
import type { Snapshot } from '../api/snapshot';
import type { Query } from '../api/useQuery';
import { categoryLabel, t } from '../i18n';
import { RESEARCH_DAYS, windowFor, type DayRange } from '../analysis/dates';
import { boroughs, lastDay, type Scope } from '../analysis/scope';
import { toneFor } from '../analysis/palettes';
import {
  extent, matchedYtd, metrics, monthly, periodText, priorPeriod, problemMix, reconciled, researchText, staticMetric, withRequests,
  type Extent, type Grain, type Metric,
} from '../analysis/research';
import { format, groupRows, useApi, type Group, type Params } from '../api/atlas';
import { catalogue, projection, type Dataset, type Projection } from '../api/research';
import { ProblemPicker, SelectField } from '../components/Filters';
import { QueryResult } from '../components/QueryResult';
import { Table } from '../components/Report';
import { Comparison, Magnitudes, Regions, Trends, ValueTable, signed } from './ResearchCharts';
import { HudStandards } from './HudStandards';
import { TransitResearch } from './TransitResearch';
import './research-workspace.css';

const questions = {
  matched: 'Compare', month: 'Trends', region: 'Regional overview',
  mix: 'Issue mix change', association: 'Weather & 311', transit: 'Commute, housing, ridership & reliability', breakdown: '311 breakdown',
};
type Question = keyof typeof questions;
const allMetrics = Object.keys(metrics) as Metric[];
const groups = [...new Set(allMetrics.map((m) => metrics[m][0]))];
const standard = (m: Metric) => m !== 'mix' && m !== 'association';
const ink = (metric: string) => ({ '--measure': toneFor(metric) } as CSSProperties);

function Goal({ value, change }: { value: Question; change: (key: Question) => void }) {
  return <SelectField name={t('Question')} value={value} onChange={(key) => change(key as Question)}>
    {Object.entries(questions).map(([key, label]) => <option key={key} value={key}>{t(label)}</option>)}
  </SelectField>;
}

/** One index across native records, projections and fiscal lookups, not a second work mode. */
function Measure({ value, change, search = false }: {
  value: Metric | 'records' | 'hud' | 'transit'; change: (key: string) => void; search?: boolean;
}) {
  return <SelectField name={t('Dataset & metric')} value={value} onChange={change}>
    {groups.map((group) => <optgroup key={group} label={t(group)}>
      {search && group === '311' && <option value="records">{t('NYC 311 · Request records')}</option>}
      {allMetrics.filter((m) => metrics[m][0] === group && (standard(m) || (search && m === 'association'))).map((m) =>
        <option key={m} value={m}>{['311', 'HPD', 'ACS'].includes(group) ? `${group} · ` : ''}{t(metrics[m][1])}</option>)}
      {search && group === 'Rental market' && <option value="hud">{t('HUD · Fair Market Rents')}</option>}
    </optgroup>)}
    {search && <optgroup label={t('Transportation')}><option value="transit">{t('Transit · Stations, routes, ridership & reliability')}</option></optgroup>}
  </SelectField>;
}

function route(page: string, metric: Metric, area: string, category: string, range?: DayRange, grain?: Grain) {
  const params = new URLSearchParams({ metric });
  if (area) params.set('borough', area);
  if (category && withRequests(metric)) params.set('category_label', category);
  if (range && !staticMetric(metric)) {
    params.set('from', range.from);
    params.set('through', range.through);
  }
  if (grain) params.set('grain', grain);
  return `#/${page}?${params}`;
}

function Source({ data, prior }: { data: Projection; prior?: Projection }) {
  return <details className="research-source">
    <summary><strong>{researchText(data.source)}</strong> · {t('Source & calculations')}</summary>
    {[...new Set([...data.notes, ...(prior?.notes ?? [])])].map((note) => <p key={note}>{researchText(note)}</p>)}
  </details>;
}

function MixTable({ before, after }: { before: Group[]; after: Group[] }) {
  const { totals, rows } = problemMix(before, after);
  return <>
    <p className="research-highlight">{t('{before} → {after} requests. Share change is in percentage points of all categories in each period.',
      { before: format(totals[0]), after: format(totals[1]) })}</p>
    <Magnitudes rows={rows.slice(0, 5).map((r) => ({ label: categoryLabel(r.label), value: r.delta }))}
      title={t('Largest changes · requests')} change />
    <Table caption={t('Change in problem mix')} columns={['Category', 'Baseline period', 'Selected period', 'Change', 'Share change'].map((title, i) => ({ title: t(title), num: i > 0 }))}
      orderBy={(i, j) => { const r = rows[i]; return [r.label, r.before, r.after, r.delta, r.points][j]; }}
      rows={rows.map((r) => [<span title={r.label ?? undefined}>{categoryLabel(r.label)}</span>, format(r.before), format(r.after), signed(r.delta),
        r.points == null ? '—' : t('{value} pp', { value: signed(r.points) })])} />
    <details className="research-source"><summary>NYC Open Data · 311 · {t('Source & calculations')}</summary>
      {t('Created in New York local time. All NYC includes unspecified boroughs. Verified HPD case variants are combined here. Use 311 breakdown for exact published labels.')}</details>
  </>;
}

function Mix({ range, previous, area }: { range: DayRange; previous: DayRange; area: string }) {
  const params = (d: DayRange) => ({ ...windowFor(d, undefined, RESEARCH_DAYS)!, borough: area });
  const before = useApi('atlas/groups/problems', params(previous), groupRows);
  const after = useApi('atlas/groups/problems', params(range), groupRows);
  return <QueryResult query={after}>{(rows) =>
    <QueryResult query={before}>{(base) => <MixTable before={base} after={rows} />}</QueryResult>}
  </QueryResult>;
}

function Compared({ params, previous }: { params: Params; previous: DayRange }) {
  const before = useApi('research/metrics', { ...params, start: previous.from, end: previous.through }, projection);
  const after = useApi('research/metrics', params, projection);
  return <QueryResult query={after}>{(current) => <QueryResult query={before}>{(prior) => {
    if (prior.metric !== params.metric || current.metric !== params.metric || current.unit !== prior.unit || prior.source !== current.source)
      return <p role="alert">{t('These results use different sources or units and cannot be compared.')}</p>;
    return <><Comparison before={prior} after={current} /><Source data={current} prior={prior} /></>;
  }}</QueryResult>}</QueryResult>;
}

function Single({ params, quick }: { params: Params; quick: boolean }) {
  const query = useApi('research/metrics', params, projection);
  return <QueryResult query={query}>{(data) => {
    if (data.metric !== params.metric) return <p role="alert">{t('This result does not match your selection.')}</p>;
    return <>
      {data.rows.length === 0 ? <p role="status">{t('No observations in this selection.')}</p> :
        !quick ? <ValueTable data={data} metric={data.metric as Metric} /> :
          params.grain === 'borough' ? <Regions data={data} /> : <Trends data={data} />}
      <Source data={data} />
    </>;
  }}</QueryResult>;
}

function RangeFields({ range, change, bounds, metric, baseline }: {
  range: DayRange; change: (v: DayRange) => void; bounds: Extent; metric: Metric; baseline?: boolean;
}) {
  const month = monthly(metric);
  const display = (s: string) => month ? s.slice(0, 7) : s;
  return <>{(['from', 'through'] as const).map((key) =>
    <label key={key}>{t(baseline ? key === 'from' ? 'Baseline from' : 'Baseline through' : key === 'from' ? 'From' : 'Through (inclusive)')}
      <input type={month ? 'month' : 'date'} value={display(range[key])}
        min={display(bounds.from)} max={display(bounds.through)}
        onChange={(e) => {
          let day = e.target.value;
          if (month && day) day = key === 'from' ? `${day}-01` : lastDay(`${day}-01`);
          change({ ...range, [key]: day });
        }} />
    </label>)}</>;
}

const fullRange = (bounds: Extent) => ({ from: bounds.from, through: bounds.through });
const survey = (bounds: Extent) => ({ from: bounds.through, through: bounds.through });
const pair = (range: DayRange, bounds: Extent) => {
  const previous = priorPeriod(range);
  return previous && reconciled(previous, bounds) && reconciled(range, bounds) ? previous : null;
};
const wholeMonths = (range: DayRange) => range.from.endsWith('-01') &&
  lastDay(range.through.slice(0, 7) + '-01') === range.through;

function Indicator({ quick, initial, search, datasets }: {
  quick: boolean; initial: Metric; search: URLSearchParams; datasets: Dataset[];
}) {
  const [metric, select] = useState(initial);
  const bounds = extent(metric, datasets);
  const [area, choose] = useState(search.get('borough') ?? '');
  const [problem, setCategory] = useState(search.get('category_label') ?? '');
  const [adjustment, explain] = useState('');
  const [grain, setGrain] = useState<Grain>(() => {
    if (quick && search.has('baseline_from') && standard(metric) && !staticMetric(metric)) return 'matched';
    if (staticMetric(metric)) return 'borough';
    if (metric === 'mix') return 'matched';
    const g = search.get('grain');
    if (g === 'quarter' || g === 'month' || g === 'year') return g;
    if (g === 'week' && area && withRequests(metric) && metric !== 'association') return g;
    if (metric === 'association') return 'month';
    if (g === 'borough') return g;
    return quick && (g === 'matched' || (!search.has('from') && bounds && matchedYtd(bounds))) ? 'matched' : 'month';
  });
  const [range, setRange] = useState<DayRange>(() => {
    if (!bounds) return { from: '', through: '' };
    if (staticMetric(metric)) return survey(bounds);
    if (search.has('from') || search.has('through')) return { from: search.get('from') ?? '', through: search.get('through') ?? '' };
    return (grain === 'matched' && matchedYtd(bounds)) || fullRange(bounds);
  });

  const category = withRequests(metric) ? problem : '';
  const fixed = staticMetric(metric);
  const question = metric === 'mix' || metric === 'association' ? metric :
    grain === 'borough' || grain === 'matched' ? 'matched' : 'month';
  const [custom, setCustom] = useState<DayRange | null>(() => search.has('baseline_from') ?
    { from: search.get('baseline_from')!, through: search.get('baseline_through') ?? '' } : null);
  const [surveyChoice, setSurvey] = useState(search.get('survey') === 'five_year' ? 'five_year' : 'latest');
  const surveyMetric = fixed || metric === 'per_home' || metric === 'per_person';
  const weekly = !!area && withRequests(metric) && metric !== 'association';
  const interval = grain === 'week' && !weekly ? 'month' : grain;
  const comparison = grain === 'matched';
  const dates = bounds && windowFor(range, { first: bounds.from, last: bounds.through }, RESEARCH_DAYS);
  const previous = comparison && dates && (custom ?
    windowFor(custom, { first: bounds.from, last: bounds.through }, RESEARCH_DAYS) &&
    reconciled(range, bounds) && reconciled(custom, bounds) && (!monthly(metric) || wholeMonths(custom)) ? custom : null
    : pair(range, bounds));
  const validMarket = !monthly(metric) || (dates && wholeMonths(range));
  const recordParams = new URLSearchParams();
  if (area) recordParams.set('borough', area);
  if (category) recordParams.set('category_label', category);
  if (dates && !fixed) {
    recordParams.set('from', range.from);
    recordParams.set('through', range.through);
  }

  function switchTo(next: Metric, target: Grain) {
    const coverage = extent(next, datasets);
    if (next !== metric && monthly(next) !== monthly(metric)) setCustom(null);
    if (target === 'week' && (!withRequests(next) || next === 'association')) target = 'month';
    select(next);
    setGrain(target);
    explain('');
    if (!coverage) return;
    if (staticMetric(next)) {
      setGrain('borough');
      setRange(survey(coverage));
      return;
    }
    const full = fullRange(coverage);
    const valid = !fixed && dates && range.from >= full.from && range.through <= full.through &&
      (!monthly(next) || wholeMonths(range));
    if (target === 'matched') {
      const ytd = matchedYtd(coverage);
      if (custom && valid && monthly(next) === monthly(metric)) return;
      if (!ytd && next !== 'mix') {
        setGrain('month');
        setRange(full);
        explain('No comparable year to date. Showing monthly coverage.');
      } else if (!valid || !pair(range, coverage)) {
        setRange(ytd ?? full);
        if (ytd) explain('Using the same complete months in each year.');
      }
    } else if (!valid || (comparison && !previous)) {
      setRange(full);
      explain('The previous dates do not apply here. Showing full coverage.');
    }
  }

  function changeQuestion(goal: Question) {
    if (goal === 'region') {
      location.hash = metric === 'mix' || metric === 'association' || metric === 'severity'
        ? `#/quick-analysis?view=region&${recordParams}` : `${route('quick-analysis', metric, area, category, range)}&view=region`;
    } else if (goal === 'transit') {
      location.hash = `#/quick-analysis?metric=transit${area ? `&borough=${encodeURIComponent(area)}` : ''}`;
    } else if (goal === 'breakdown') {
      recordParams.set('view', 'breakdown');
      location.hash = `#/quick-analysis?${recordParams}`;
    } else if (goal === 'mix') switchTo('mix', 'matched');
    else if (goal === 'association') switchTo('association', grain === 'quarter' ? 'quarter' : 'month');
    else if (fixed) {
      switchTo('requests', goal);
      explain('ACS is a single survey. Showing 311 requests for a time comparison.');
    } else switchTo(metric === 'mix' ? 'requests' : metric === 'association' ? 'temperature' : metric, goal);
  }

  const controls = <>
    {quick && <Goal value={question} change={changeQuestion} />}
    {(!quick || standard(metric)) && <Measure search={!quick} value={metric} change={(key) => {
      if (key === 'records') location.hash = `#/detailed-search?${recordParams}`;
      else if (key === 'hud' || key === 'transit') location.hash = `#/detailed-search?metric=${key}`;
      else switchTo(key as Metric, key === 'association' && grain === 'borough' ? 'month' : grain);
    }} />}
  </>;
  if (!bounds) return <div className="research-controls">{controls}
    <p role="status">{t('No verified coverage. Select another source.')}</p></div>;

  const ytd = matchedYtd(bounds);
  const last = bounds.complete || bounds.through;
  const scope: Scope = { ...range, borough: area, district: '', category_label: category, agency_code: '', channel: '', status: '' };
  const params = { metric, start: range.from, end: range.through, grain: comparison ? 'borough' : interval, borough: area, category, ...(surveyMetric && surveyChoice === 'five_year' ? { survey: surveyChoice } : {}) };
  const link = (to: string) => route(to, metric, area, category, range, comparison ? 'borough' :
    to === 'explore' && (interval === 'year' || interval === 'week') ? undefined : interval) + (surveyMetric && surveyChoice === 'five_year' && to === 'detailed-search' ? '&survey=five_year' : '');
  function changeRange(dates: DayRange) { setRange(dates); explain(''); }
  return <div className="research-body" style={ink(metric)}>
    <div className="research-controls">
      {controls}
      <SelectField name={t('Borough')} value={area} onChange={choose}>
        <option value="">{t(metric === 'mix' ? 'All NYC' : 'All five boroughs')}</option>
        {boroughs.map((b) => <option value={b.toUpperCase()} key={b}>{t(b)}</option>)}
      </SelectField>
      {quick && !fixed && (comparison || grain === 'borough') && <SelectField name={t('Comparison type')} value={!comparison ? 'borough' : custom ? 'custom' : 'matched'} onChange={v => {
        setCustom(v === 'custom' ? previous || pair(range, bounds) || fullRange(bounds) : null);
        setGrain(v === 'borough' ? 'borough' : 'matched');
        if (v === 'matched' && !pair(range, bounds) && ytd) changeRange(ytd);
      }}>
        <option value="matched">{t('Same period last year')}</option>
        <option value="custom">{t('Two selected periods')}</option>
        {metric !== 'mix' && <option value="borough">{t('Compare regions')}</option>}
      </SelectField>}
      {!fixed && (!quick || question === 'month' || metric === 'association') && <SelectField name={t('Interval')} value={interval} onChange={(v) => setGrain(v as Grain)}>
        <option value="month">{t('Monthly')}</option><option value="quarter">{t('Quarterly')}</option>
        {weekly && <option value="week">{t('Weekly')}</option>}
        <option value="year">{t('Annual')}</option>
        {!quick && metric !== 'association' && <option value="borough">{t('Whole period')}</option>}
      </SelectField>}
      {!fixed && <RangeFields range={range} change={changeRange} bounds={bounds} metric={metric} />}
      {comparison && custom && <RangeFields baseline range={custom} change={setCustom} bounds={bounds} metric={metric} />}
      {(surveyMetric || withRequests(metric)) && <details className="research-extra" key={metric} open={!!category || fixed || surveyChoice !== 'latest'}>
        <summary>{t('Advanced filters')}{category && ' · ' + categoryLabel(category)}</summary>
        <div className="research-controls">
          {withRequests(metric) && dates && <ProblemPicker p={dates} v={scope} change={setCategory} />}
          {surveyMetric && <SelectField name={t('Survey edition')} value={surveyChoice} onChange={setSurvey}>
            <option value="latest">{t('Latest available ACS')}</option>
            <option value="five_year">ACS 2020–2024</option>
          </SelectField>}
        </div>
      </details>}
    </div>
    <div className="research-coverage">
      {fixed ? <strong>{t('Static survey estimate')} · {surveyChoice === 'five_year' ? 'ACS 2020–2024' : periodText(`${bounds.from}/${bounds.through}`)}</strong> : <>
        {ytd && comparison && <button className="link-btn" onClick={() => { setCustom(null); changeRange(ytd); }}>{t('Matched YTD · complete months')}</button>}
        {!comparison && <>
          {bounds.complete && <button className="link-btn" onClick={() => changeRange({ from: last.slice(0, 7) + '-01', through: last })}>{t('Latest complete month')}</button>}
          <button className="link-btn" onClick={() => changeRange(fullRange(bounds))}>{t('Full coverage')}</button>
        </>}
        <details><summary>{t(metric === 'association' ? 'Common coverage' : 'Coverage')}</summary>
          {periodText(`${bounds.from}/${bounds.through}`)}. {bounds.complete && t('Last complete month: {date}.', { date: periodText(bounds.complete.slice(0, 7)) })}
          {metric === 'association' && <p>{bounds.sources.map((s) => `${s.id === 'weather' ? t('Grid') : s.id}: ${periodText(`${s.first}/${s.last}`)}`).join(' · ')}</p>}
        </details>
      </>}
      {comparison && custom && previous && Date.parse(previous.through) - Date.parse(previous.from) !== Date.parse(range.through) - Date.parse(range.from) &&
        <span role="status">{t('Periods differ in length. Totals reflect different exposure.')}</span>}
      {comparison && previous && previous.through >= range.from && previous.from <= range.through &&
        <span role="status">{t('Overlapping windows, not independent samples.')}</span>}
      {adjustment && <span role="status">{t(adjustment)}</span>}
    </div>
    {!dates || !validMarket || (comparison && !previous) ? <p role="alert" className="research-warning">{t(!dates ? 'Choose ordered dates within the available range.' :
      !validMarket ? 'Select whole published calendar months.' : custom ? 'Select two fully covered periods.' :
      'Select a period within one year that is fully covered in both years. Use monthly results to inspect partial observations.')}</p> :
      <section className="research-results sheet report-sheet" key={JSON.stringify([params, previous])}>
        <div className="section-head">
          <h2>{t(metrics[metric][1])}{category && <span title={category}> · {categoryLabel(category)}</span>}</h2>
          {previous && <p className="muted">{periodText(`${previous.from}/${previous.through}`)} → {periodText(`${range.from}/${range.through}`)}</p>}
        </div>
        {previous ? metric === 'mix' ? <Mix range={range} previous={previous} area={area} /> :
          <Compared params={params} previous={previous} /> : <Single params={params} quick={quick} />}
        <div className="card-actions">
          {standard(metric) && metric !== 'severity' && <>
            <a href={link('explore')}>{t('Explore map')} <ArrowRight size={14} /></a>
            <a href={`${link('quick-analysis')}&view=region`}>{t('Regional overview')}</a>
          </>}
          {metric !== 'mix' && (quick ? <a href={link('detailed-search')}>{t('Inspect summaries')}</a> : <a href={link('quick-analysis')}>{t('Analyze')}</a>)}
          {(withRequests(metric) || metric === 'mix') && <a href={`#/detailed-search?${recordParams}`}>{t('Matching 311 records')}</a>}
        </div>
      </section>}
  </div>;
}

function Indicators(props: { quick: boolean; initial: Metric; search: URLSearchParams }) {
  const query = useApi('research/status', {}, catalogue);
  return <QueryResult query={query}>{(datasets) => <Indicator {...props} datasets={datasets} />}</QueryResult>;
}

function RegionQuestion({ search, snapshot }: { search: URLSearchParams; snapshot: Query<Snapshot> }) {
  const query = useApi('research/status', {}, catalogue);
  const select = (goal: Question) => {
    const next = new URLSearchParams();
    const borough = search.get('borough');
    if (borough && boroughs.some(b => b.toUpperCase() === borough)) next.set('borough', borough);
    if (goal === 'breakdown') {
      next.set('view', 'breakdown');
      for (const key of ['district', 'from', 'through', 'category_label']) if (search.get(key)) next.set(key, search.get(key)!);
    } else if (goal === 'mix' || goal === 'association' || goal === 'transit') next.set('metric', goal);
    else {
      const metric = allMetrics.find(k => k === search.get('metric') && standard(k) && (!staticMetric(k) || goal === 'matched')) ?? 'requests';
      next.set('metric', metric);
      next.set('grain', goal);
      if (withRequests(metric) && search.get('category_label')) next.set('category_label', search.get('category_label')!);
      if (goal !== 'matched' && !staticMetric(metric) && (search.get('metric') || 'requests') === metric)
        for (const key of ['from', 'through']) if (search.get(key)) next.set(key, search.get(key)!);
    }
    location.hash = `#/quick-analysis?${next}`;
  };
  return <div className="research-native">
    <div className="research-choice"><Goal value="region" change={select} />
      <span>{t('Choose a suggestion to see its verified area, not a radius around the point.')}</span>
    </div>
    <QueryResult query={query}>{datasets => <Regional query={snapshot} {...{ datasets, search }} />}</QueryResult>
  </div>;
}

/** Native request cohorts retain their scoped filters, disclosure gates and cursor-based paging. */
export function ResearchWorkspace({ page, children, params, snapshot }: { page: string; children: ReactNode; params?: string; snapshot?: Query<Snapshot> }) {
  const search = new URLSearchParams(params ?? location.hash.split('?')[1]);
  const quick = page === 'quick-analysis';
  if (quick && !search.has('grain') && !search.has('district')) {
    const old = search.get('view') ?? '';
    const legacy: Record<string, string> = { monthly: 'month', quarterly: 'quarter', annual: 'year', yoy: 'matched', comparisons: 'matched', trends: 'month', borough: 'borough' };
    if (Object.hasOwn(legacy, old) && (!search.has('metric') || allMetrics.some(key => key === search.get('metric') && standard(key)))) {
      if (!search.has('metric')) search.set('metric', 'requests');
      search.set('grain', legacy[old]);
    }
  }
  const m = search.get('metric') ?? (quick && !search.size ? 'requests' : null);
  const metric = allMetrics.find((k) => k === m && (quick || k !== 'mix'));
  const hud = !quick && m === 'hud';
  const area = search.get('borough') ?? '';
  const restricted = ['district', 'area', 'agency_code', 'status', 'channel'].some((key) => search.get(key)) ||
    (area && !boroughs.some((b) => b.toUpperCase() === area));
  if (quick && search.get('view') === 'region' && snapshot) return <RegionQuestion search={search} snapshot={snapshot} />;
  if (metric && restricted) return <p role="alert">{t('This indicator supports boroughs only.')} <a href={`#/${page}?metric=${metric}`}>{t('Reset unsupported filters')}</a></p>;
  if (metric) return <Indicators key={search.toString()} initial={metric} {...{ quick, search }} />;
  const transit = m === 'transit';
  if (m && !hud && !transit) return <p role="status">{t('This metric is unavailable here.')} <a href={`#/${page}`}>{t('Reset selection')}</a></p>;

  const dates = search.has('from') && search.has('through') ? { from: search.get('from')!, through: search.get('through')! } : undefined;
  const select = (key: string) => {
    if (key === 'region') {
      const next = new URLSearchParams({ view: 'region' });
      for (const field of ['from', 'through', 'borough', 'district', 'category_label']) if (search.get(field)) next.set(field, search.get(field)!);
      location.hash = `#/quick-analysis?${next}`;
    } else if (key === 'records') location.hash = '#/detailed-search';
    else if (key === 'transit') location.hash = `#/${page}?metric=transit`;
    else if (key === 'breakdown') location.hash = '#/quick-analysis?view=breakdown';
    else if (key === 'hud') location.hash = '#/detailed-search?metric=hud';
    else {
      const next = (quick && key !== 'mix' && key !== 'association' ? 'requests' : key) as Metric;
      const grain = quick && standard(next) ? key as Grain : undefined;
      const keep = !monthly(next) && next !== 'association' && grain !== 'matched' && next !== 'mix';
      location.hash = route(page, next, area, search.get('category_label') ?? '', keep ? dates : undefined, grain);
    }
  };
  if (transit) return <div className="research-native transit-research" key={search.toString()}>
    <div className="research-choice">
      {quick ? <Goal value="transit" change={select} /> : <Measure search value="transit" change={select} />}
      <span>{t('New York time · Historical performance is separate from scheduled journeys.')}</span>
    </div>
    <TransitResearch {...{ quick, search }} />
  </div>;
  return <div className="research-native" style={ink(hud ? 'rental' : '311')}>
    <div className="research-choice">
      {quick ? <Goal value="breakdown" change={select} /> : <Measure value={hud ? 'hud' : 'records'} search change={select} />}
      {hud ? <span>{t('Fiscal benchmarks by bedroom count, not asking rents or payment limits.')}</span> :
        <span>{t(quick ? 'Problems, agencies, areas, closure time and cross-tabulation.' : 'Select an identifier to see the released request details.')}
          {restricted && ` ${t('Other datasets use boroughs, not individual records or districts.')}`}</span>}
    </div>
    {hud ? <HudStandards initialZip={search.get('zip') ?? ''} /> : children}
  </div>;
}
