import { apiParams, href, type Scope } from '../analysis/scope';
import { supportedFilters } from '../analysis/neighborhood';
import type { Snapshot } from '../api/snapshot';
import { AreaSummary } from '../components/AreaSummary';
import { t } from '../i18n';

export function NeighborhoodAnalysis({
  v,
  params,
  snapshot,
}: {
  v: Scope;
  params: URLSearchParams;
  snapshot: Snapshot;
}) {
  const code = params.get('area') ?? '',
    p = apiParams(v, snapshot);
  let known = true;
  params.forEach((_, k) => {
    if (
      !['area', 'borough', 'district', 'from', 'through', 'category_label'].includes(k) ||
      params.getAll(k).length !== 1
    )
      known = false;
  });
  const ok =
    known &&
    /^[A-Z]{2}\d{4}$/.test(code) &&
    supportedFilters(v) &&
    params.has('from') &&
    params.has('through');
  return (
    <section className="sheet area-analysis">
      <div className="section-marker">{t('Neighborhood review')} · {code}</div>
      <p>
        {t(v.borough)} · {t('Reported district')} {v.district} · {v.from} {t('through')} {v.through}
      </p>
      {p && ok ? (
        <>
          <p>{t('All problems · Only requests uniquely matched to this NTA.')}</p>
          <AreaSummary code={code} p={p} />
        </>
      ) : (
        <p role="alert">{t('Unsupported neighborhood scope. Choose a district in Regional overview.')}</p>
      )}
      <p>
        {t('Problem, agency, area, closure, trend and cross-tabulation reports, individual records and CSV are unavailable at neighborhood level. Primary navigation returns to district scope.')}
      </p>
      <a href={href('quick-analysis', v)}>{t('Analyze the whole reported district instead')}</a>
    </section>
  );
}
