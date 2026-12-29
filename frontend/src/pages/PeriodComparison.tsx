import type { HousingResult } from '../api/housing';
import { dayCount, type StudyResult } from '../api/weather';
import { useLabels } from '../i18n';
import { boroughName, chartInk } from './AnalyticalViews';
import { conditionLabel } from './HousingViews';

// A small cross-source projection, deliberately narrower than a union of schemas.
// A station proxy stays a proxy. Require identical filters and one complete
// weather estimate per period for the very same borough and calendar window.
export function alignedPeriods(weather: StudyResult[], housing: HousingResult[]) {
  if (housing.length < 2 || housing.length !== weather.length) return;
  const { boroughs, conditions } = housing[0].query;
  if (boroughs.length !== 1) return;
  const area = boroughs[0];
  const signature = (h: HousingResult) => {
    const { start: _start, end_inclusive: _end, ...filters } = h.query;
    return JSON.stringify([h.edition_sha256, filters]);
  };
  const rows = [];
  for (const h of housing) {
    const q = h.query, r = h.rows[0];
    if (signature(h) !== signature(housing[0]) || q.districts.length || q.group_by.length ||
        q.categories.length || q.classes.length || q.orders.length || q.status || q.notice ||
        h.rows.length !== 1 || r.borough !== area || r.metrics.violations == null) return;
    const matches = weather.filter(w => w.query.start === q.start && w.query.end_inclusive === q.end_inclusive);
    if (matches.length !== 1) return;
    const w = matches[0], series = w.series[0], m = w.rows[0]?.metrics;
    if (w.query.operation !== 'summary' || w.query.variable !== 'TAVG' || w.series.length !== 1 ||
        series.label.split(' · ')[0] !== area || series.method !== weather[0].series[0]?.method ||
        w.rows.length !== 1 || w.rows[0].series !== 0 || m.daily_n !== dayCount(w.query) || m.daily_mean == null) return;
    rows.push({ area, conditions, from: q.start, to: q.end_inclusive, mean: m.daily_mean,
      method: series.method, stations: series.members.map(s => s.id).sort().join(', '),
      violations: r.metrics.violations, requests: q.compare_311.length ? r.metrics.requests : null,
      categories: q.compare_311, agencies: q.request_agencies });
  }
  rows.sort((a, b) => a.from.localeCompare(b.from));
  return rows.every((r, i, list) => !i || r.from > list[i - 1].to) ? rows : undefined;
}

export function PeriodComparison({ rows, zh }: { rows: NonNullable<ReturnType<typeof alignedPeriods>>; zh: boolean }) {
  const { t, numberLabel, categoryLabel } = useLabels();
  const { area, conditions, method, categories, agencies } = rows[0];
  const requests = categories.length > 0;
  const title = t('Periods compared');
  return <figure className="ai-figure ai-comparison" style={chartInk('weather')}>
    <figcaption><b>{title} · {boroughName(area, zh)}</b>
      <span>{t(method === 'proxy' ? 'Station proxy' : method)} · HPD {conditions.map(k => conditionLabel(k, t)).join(' + ')}
        {requests && ' · 311 ' + [categories.map(categoryLabel).join(' + '), agencies?.join(' + ')].filter(Boolean).join(' · ')}</span>
    </figcaption>
    <div className="ai-scroll" tabIndex={0}><table aria-label={title}>
      <thead><tr><th>{t('Period')}</th><th className="num">{t('Mean temperature')} (°C)</th>
        {requests && <th className="num">{t('311 requests')}</th>}<th className="num">{t('HPD violations')}</th></tr></thead>
      <tbody>{rows.map(r => <tr key={r.from}><td>{r.from} – {r.to}</td>
        <td className="num">{numberLabel(r.mean, 1)}</td>
        {requests && <td className="num">{r.requests == null ? '—' : numberLabel(r.requests)}</td>}
        <td className="num">{numberLabel(r.violations)}</td></tr>)}</tbody>
    </table></div>
    {new Set(rows.map(r => r.stations)).size > 1 && <small>{t('Different stations across periods')}</small>}
  </figure>;
}
