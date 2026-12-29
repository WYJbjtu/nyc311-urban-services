import { useState } from 'react';
import type { Snapshot } from '../api/snapshot';
import {
  durationRows,
  format,
  groupRows,
  stats,
  text,
  useApi,
  type Group,
  type Params,
} from '../api/atlas';
import { LineChart, TrendSnapshot } from '../components/Trend';
import { buckets } from '../analysis/timeSeries';
import { apiParams, href, type Scope } from '../analysis/scope';
import { cohortCaption, Filters } from '../components/Filters';
import { Bars, Definition, Export, MetricStrip, Table } from '../components/Report';
import { QueryResult } from '../components/QueryResult';
import { categoryLabel, t } from '../i18n';
const views = {
  Problems: 'problems',
  Agencies: 'agencies',
  Areas: 'areas',
  'Closure time': 'closure',
  Trends: 'trends',
  'Cross-tabulation': 'cross-tabulation',
} as const;
type View = keyof typeof views;
function Summary({ p }: { p: Params }) {
  const q = useApi('atlas/summary', p, stats);
  return (
    <QueryResult query={q}>
      {(v) => (
        <>
          <MetricStrip v={v} />
          <Definition v={v} />
        </>
      )}
    </QueryResult>
  );
}
function Cross({ rows, dimension }: { rows: Group[]; dimension: 'Agency' | 'Borough' }) {
  const totals = new Map<string | null, number>();
  for (const r of rows) totals.set(r.secondary, (totals.get(r.secondary) ?? 0) + r.count);
  const cols = [...totals.keys()].sort(
    (a, b) => totals.get(b)! - totals.get(a)! || text(a).localeCompare(text(b)),
  );
  const [offset, setOffset] = useState(0);
  const visible = cols.slice(offset, offset + 4);
  const agencies = [...new Set(rows.map((r) => r.label))].sort((a, b) => text(a).localeCompare(text(b)));
  const maximum = Math.max(1, ...rows.map((r) => r.count));
  const counts = new Map(rows.map((r) => [JSON.stringify([r.label, r.secondary]), r.count]));
  const total = rows.reduce((n, r) => n + r.count, 0);
  return (
    <>
      <div className="report-actions">
        <label>
          {t('Problem columns')}
          <select value={offset} onChange={(e) => setOffset(+e.target.value)}>
            {cols
              .filter((_, i) => i % 4 === 0)
              .map((_, i) => (
                <option key={i} value={i * 4}>
                  {t('{start}–{end} of {count}', { start: i * 4 + 1, end: Math.min(cols.length, i * 4 + 4), count: cols.length })}
                </option>
              ))}
          </select>
        </label>
        <Export
          name={`all-${dimension.toLowerCase()}-category-cells`}
          headers={[dimension, 'Problem', 'Requests']}
          rows={rows.map((r) => [r.label, r.secondary, r.count])}
        />
      </div>
      <Table
        caption={t('{dimension} by problem; totals include every problem', { dimension: t(dimension) })}
        columns={[dimension, ...visible.map(categoryLabel), 'Row total'].map((title, i) => ({
          title,
          num: i > 0,
        }))}
        rows={[
          ...agencies.map((a) => [
            t(text(a)),
            ...visible.map((c) => {
              const n = counts.get(JSON.stringify([a, c])) ?? 0;
              return (
                <span
                  className={`heat heat-${n ? Math.ceil(4 * Math.sqrt(n / maximum)) : 0}`}
                >
                  {format(n)}
                </span>
              );
            }),
            format(rows.reduce((n, r) => n + (r.label === a ? r.count : 0), 0)),
          ]),
          [
            t(dimension === 'Agency' ? 'All agencies' : 'All boroughs'),
            ...visible.map((c) =>
              format(rows.reduce((n, r) => n + (r.secondary === c ? r.count : 0), 0)),
            ),
            format(total),
          ],
        ]}
      />
      <div className="heat-key">
        <span>0</span>
        {[0, 1, 2, 3, 4].map((i) => (
          <i aria-hidden="true" className={`heat-${i}`} key={i} />
        ))}
        <span>{t('{count} requests · square-root scale', { count: format(maximum) })}</span>
      </div>
      <small>
        {t('Columns ranked by total requests. Row totals include hidden columns. Export includes all observed pairs.')}
      </small>
    </>
  );
}
function Closure({ p, v, chart }: { p: Params; v: Scope; chart: boolean }) {
  const q = useApi('atlas/closure', p, durationRows);
  return (
    <QueryResult query={q}>
      {(rows) => {
        const headers = [
          'Problem category',
          'All requests',
          'Currently closed',
          'Eligible closed',
          'Median (hours)',
          'Over 365 days',
          'Missing close',
          'Reversed',
          'Other status',
        ];
        return rows.length ? (
          <>
            <Export
              name="closure"
              headers={headers}
              rows={rows.map((r) => [
                r.label,
                r.count,
                r.closed,
                r.eligible,
                r.hours,
                r.over_year,
                r.missing_close,
                r.negative,
                r.other_status,
              ])}
            />
            {chart ? (
              <Bars
                rows={rows
                  .filter((r) => r.hours !== null)
                  .map((r) => ({ name: categoryLabel(r.label), value: r.hours! }))}
                unit="Median recorded hours"
              />
            ) : (
              <Table
                caption="Recorded closure duration"
                orderBy={(i, c) => {
                  const r = rows[i];
                  return [
                    r.label,
                    r.count,
                    r.closed,
                    r.eligible,
                    r.hours,
                    r.over_year,
                    r.missing_close,
                    r.negative,
                    r.other_status,
                  ][c];
                }}
                columns={headers.map((title, i) => ({ title: title === 'Currently closed' ? 'Closed requests' : title, num: !!i }))}
                rows={rows.map((r) => [
                  r.label ? (
                    <a title={r.label} href={href('detailed-search', { ...v, category_label: r.label })}>{categoryLabel(r.label)}</a>
                  ) : (
                    t(text(null))
                  ),
                  format(r.count),
                  format(r.closed),
                  format(r.eligible),
                  r.hours === null ? '—' : format(r.hours),
                  format(r.over_year),
                  format(r.missing_close),
                  format(r.negative),
                  format(r.other_status),
                ])}
              />
            )}
          </>
        ) : (
          <p>{t('No matching records.')}</p>
        );
      }}
    </QueryResult>
  );
}
function Trends({
  rows,
  snapshot,
  v,
  chart,
}: {
  rows: Group[];
  snapshot: Snapshot;
  v: Scope;
  chart: boolean;
}) {
  const months = buckets(rows, 'monthly', v, snapshot);
  const series = months.map(({ start: month, count: n, partial }, i) => {
    const prev = months[i - 1];
    return {
      month,
      n,
      complete: !partial,
      change:
        !partial && prev && !prev.partial && prev.count && n !== null
          ? format((100 * (n - prev.count)) / prev.count) + '%'
          : '—',
    };
  });
  return (
    <>
      <Export
        name="monthly-volume"
        headers={['Month', 'Requests', 'Coverage', 'Change']}
        rows={series.map((r) => [r.month, r.n, r.complete ? 'Complete' : 'Partial', r.change])}
      />
      {chart ? (
        <LineChart series={months} label="Monthly request volume" grain="monthly" />
      ) : (
        <Table
          caption="Calendar-month volume"
          columns={[
            { title: 'Month' },
            { title: 'Requests', num: true },
            { title: 'Coverage' },
            { title: 'Change', num: true },
          ]}
          rows={series.map((r) => [
            r.month.slice(0, 7),
            r.n === null ? t('Unavailable') : format(r.n),
            t(r.complete ? 'Complete' : 'Partial'),
            r.change,
          ])}
        />
      )}
    </>
  );
}
function Groups({
  p,
  v,
  view,
  chart,
  snapshot,
}: {
  p: Params;
  v: Scope;
  view: Exclude<View, 'Closure time'>;
  chart: boolean;
  snapshot: Snapshot;
}) {
  const [dimension, setDimension] = useState<'Agency' | 'Borough'>('Agency');
  const cross = view === 'Cross-tabulation';
  const q = useApi(
    `atlas/groups/${cross && dimension === 'Borough' ? 'borough-cross' : views[view]}`,
    p,
    groupRows,
  );
  return (
    <>
      {cross && !v.borough && (
        <div className="toggle" role="group" aria-label={t('Heatmap rows')}>
          {(['Agency', 'Borough'] as const).map((d) => (
            <button key={d} aria-pressed={d === dimension} onClick={() => setDimension(d)}>
              {t(d)}
            </button>
          ))}
        </div>
      )}
      <QueryResult query={q}>
        {(rows) => {
          if (view === 'Trends') return <Trends {...{ rows, v, chart, snapshot }} />;
          if (!rows.length) return <p>{t('No matching records in the available data.')}</p>;
          if (cross) return <Cross key={dimension} rows={rows} dimension={dimension} />;
          const total = rows.reduce((a, r) => a + r.count, 0),
            title =
              view === 'Problems'
                ? 'Problem category'
                : view === 'Agencies'
                  ? 'Agency'
                  : v.borough
                    ? 'Reported community board'
                    : 'Reported borough';
          function link(r: Group) {
            if (!r.label) return null;
            if (view === 'Problems') return href('detailed-search', { ...v, category_label: r.label });
            if (view === 'Agencies') return href('detailed-search', { ...v, agency_code: r.label });
            if (r.district) return href('detailed-search', { ...v, district: String(r.district) });
            if (
              !v.borough &&
              ['MANHATTAN', 'BROOKLYN', 'BRONX', 'QUEENS', 'STATEN ISLAND'].includes(r.label)
            )
              return href('detailed-search', { ...v, borough: r.label });
            return null;
          }
          const label = (r: Group) =>
            view === 'Agencies' && r.secondary ? `${r.secondary} (${r.label})` : text(r.label);
          // Sorting and CSV retain source labels; the UI may show a translated alias.
          const display = (r: Group) => {
            if (view === 'Problems') return categoryLabel(r.label);
            if (view === 'Areas' && r.district && v.borough) {
              return `${t(v.borough)} · ${t('District {number}', { number: r.district % 100 })}`;
            }
            return t(label(r));
          };
          return (
            <>
              <Export
                name={views[view]}
                headers={[title, 'Requests', 'Share (%)']}
                rows={rows.map((r) => [label(r), r.count, (r.count / total) * 100])}
              />
              {chart ? (
                <Bars rows={rows.map((r) => ({ name: display(r), value: r.count }))} />
              ) : (
                <Table
                  caption={view}
                  orderBy={(i, c) => (c === 0 ? label(rows[i]) : rows[i].count)}
                  columns={[{ title }, { title: 'Requests', num: true }, { title: 'Share', num: true }]}
                  rows={rows.map((r) => [
                    link(r) ? <a href={link(r)!} title={label(r)}>{display(r)}</a> : display(r),
                    format(r.count),
                    format((r.count / total) * 100) + '%',
                  ])}
                />
              )}
            </>
          );
        }}
      </QueryResult>
    </>
  );
}
export function Analysis({ snapshot, v }: { snapshot: Snapshot; v: Scope }) {
  const [view, setView] = useState<View>('Problems');
  const [chart, setChart] = useState(false);
  const p = apiParams(v, snapshot);
  return (
    <>
      <Filters
        key={JSON.stringify(v)}
        applied={v}
        snapshot={snapshot}
        apply={(x) => {
          location.hash = href('quick-analysis', x);
        }}
      />
      {p && (
        <>
          <p className="scope-note">{t('Applied')} · {cohortCaption(v)}</p>
          <Summary p={p} />
          <div role="group" aria-label={t('Analysis view')} className="view-switch">
            {(Object.keys(views) as View[]).map((k) => (
              <button aria-pressed={k === view} onClick={() => setView(k)} key={k}>
                {t(k)}
              </button>
            ))}
          </div>
          <section className="report-sheet sheet">
            <div className="section-head">
              <h2>{t(view === 'Trends' ? 'Monthly request volume' : view)}</h2>
              {view !== 'Cross-tabulation' && (
                <div className="toggle">
                  {['Table', 'Chart'].map((k, i) => (
                    <button key={k} aria-pressed={chart === !!i} onClick={() => setChart(!!i)}>
                      {t(k)}
                    </button>
                  ))}
                </div>
              )}
            </div>
            {view === 'Closure time' ? (
              <Closure {...{ v, p, chart }} />
            ) : (
              <Groups key={view + JSON.stringify(p)} {...{ view, v, p, chart, snapshot }} />
            )}
          </section>
          <TrendSnapshot key={`${v.from}/${v.through}`} {...{ p, v, snapshot }} />
        </>
      )}
    </>
  );
}
