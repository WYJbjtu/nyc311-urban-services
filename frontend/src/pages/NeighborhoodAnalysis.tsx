import { apiParams, href, type Scope } from '../analysis/scope';
import { supportedMonth } from '../analysis/neighborhood';
import type { Snapshot } from '../api/snapshot';
import { useApi, type Params } from '../api/atlas';
import { areaDetail } from '../api/neighborhood';
import { AreaFacts } from '../components/NeighborhoodMap';
import { QueryResult } from '../components/QueryResult';

function Summary({ code, p }: { code: string; p: Params }) {
  const q = useApi(`neighborhood/areas/${code}`, p, areaDetail);
  return <QueryResult query={q}>{(data) => <AreaFacts data={data} />}</QueryResult>;
}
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
    known && /^[A-Z]{2}\d{4}$/.test(code) && supportedMonth(v, snapshot.edition?.months ?? []);
  return (
    <section className="sheet area-analysis">
      <div className="section-marker">Neighborhood review · {code}</div>
      <p>
        {v.borough} · Reported district {v.district} · {v.from} through {v.through}
      </p>
      {p && ok ? (
        <>
          <p>All problems · Only requests uniquely matched to this NTA.</p>
          <Summary code={code} p={p} />
        </>
      ) : (
        <p role="alert">Unsupported neighborhood scope. Select an area from Explore.</p>
      )}
      <p>
        Problem, agency, area, closure, trend and cross-tabulation reports, individual records and CSV
        are unavailable at neighborhood level. Primary navigation returns to district scope.
      </p>
      <a href={href('quick-analysis', v)}>Analyze the whole reported district instead</a>
    </section>
  );
}
