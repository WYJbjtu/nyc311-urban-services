import { useState } from 'react';
import { ArrowRight, ChevronLeft, PanelRightClose, PanelRightOpen } from 'lucide-react';
import { apiParams, boroughs, districtCodes, href, partial, type Scope } from '../analysis/scope';
import type { Snapshot } from '../api/snapshot';
import {
  format,
  groupRows,
  page,
  profile,
  regions,
  text,
  useApi,
  type Params,
  type Stats,
} from '../api/atlas';
import { LineChart, TrendSnapshot } from '../components/Trend';
import { buckets } from '../analysis/timeSeries';
import { AtlasMap, Legend, type Layer } from '../components/AtlasMap';
import { Filters, SelectField } from '../components/Filters';
import { QueryResult } from '../components/QueryResult';
import { Bars } from '../components/Report';
function Preview({ p }: { p: Params }) {
  const q = useApi('requests', { ...p, limit: '3' }, page);
  return (
    <QueryResult query={q}>
      {(v) => (
        <>
          <h3>Matching requests</h3>
          {v.items.length ? (
            v.items.map((r) => (
              <p className="micro-row" key={r.request_id}>
                <span>{text(r.category_label)}</span>
                <time>{r.created_at?.slice(0, 10)}</time>
              </p>
            ))
          ) : (
            <p>No matching records.</p>
          )}
        </>
      )}
    </QueryResult>
  );
}
function Profile({ p, v, snapshot }: { p: Params; v: Scope; snapshot: Snapshot }) {
  const q = useApi('atlas/profile', p, profile);
  return (
    <QueryResult query={q}>
      {(r) => (
        <>
          {(['problems', 'agencies', 'trends'] as const).map((k, i) => (
            <section key={k}>
              <h3>{['Most reported problems', 'Responsible agencies', 'Monthly request volume'][i]}</h3>
              {k === 'trends' ? (
                <LineChart
                  label="Monthly request volume"
                  grain="monthly"
                  compact
                  series={buckets(r.trends, 'monthly', v, snapshot)}
                />
              ) : r[k].length ? (
                <Bars
                  limit={3}
                  unit="requests"
                  rows={r[k].map((g) => ({
                    name: text(g.secondary ?? g.label),
                    value: g.count,
                  }))}
                />
              ) : (
                <p>No matching records.</p>
              )}
            </section>
          ))}
        </>
      )}
    </QueryResult>
  );
}
function Panel({
  s,
  denom,
  v,
  p,
  snapshot,
}: {
  s: Stats | undefined;
  denom: number;
  v: Scope;
  p: Params;
  snapshot: Snapshot;
}) {
  return (
    <>
      {s ? (
        <>
          <dl className="region-stats">
            <dt>Service requests</dt>
            <dd className="metric">{format(s.count)}</dd>
            <dt>Share of {v.district ? 'borough' : 'citywide'} requests</dt>
            <dd>{denom ? format((s.count / denom) * 100) + '%' : '—'}</dd>
            <dt>Currently closed</dt>
            <dd>{s.closed_percent === null ? '—' : format(s.closed_percent) + '%'}</dd>
            <dt>Median recorded closure</dt>
            <dd>
              {s.hours === null ? '—' : `${format(s.hours)} h`}{' '}
              <small>{format(s.eligible)} eligible closed</small>
            </dd>
          </dl>
          <TrendSnapshot {...{ p, v, snapshot }} panel />
          <Profile {...{ p, v, snapshot }} />
          {v.district && <Preview p={p} />}
        </>
      ) : (
        <p>No matching records in the available data.</p>
      )}
      <a className="action-link" href={href('detailed-search', v)}>
        View requests <ArrowRight size={16} />
      </a>
    </>
  );
}
function MapWorkspace({ v, p, snapshot }: { v: Scope; p: Params; snapshot: Snapshot }) {
  const [layer, setLayer] = useState<Layer>('Request volume'),
    [visible, show] = useState(true);
  const choose = (borough: string, district: string) => {
    location.hash = href('explore', { ...v, borough, district });
  };
  return (
    <>
      <div className="map-toolbar">
        <span className="atlas-index">
          NYC / {v.district ? 'Community district' : v.borough ? 'Borough' : 'Five boroughs'}
        </span>
        {v.borough && (
          <button className="link-btn" onClick={() => choose(v.district ? v.borough : '', '')}>
            <ChevronLeft size={14} />
            {v.district ? 'Back to borough' : 'All NYC'}
          </button>
        )}
        <SelectField name="Map layer" value={layer} onChange={(x) => setLayer(x as Layer)}>
          {['Request volume', 'Currently closed', 'Median closure'].map((x) => (
            <option key={x}>{x}</option>
          ))}
        </SelectField>
        <button
          onClick={() => show(!visible)}
          aria-expanded={visible}
          aria-label="Regional statistics panel"
        >
          {visible ? <PanelRightClose size={17} /> : <PanelRightOpen size={17} />}
        </button>
      </div>
      {v.borough ? (
        <BoroughMap {...{ v, p, snapshot, visible, layer, choose }} />
      ) : (
        <CityMap {...{ v, p, snapshot, visible, layer, choose }} />
      )}
    </>
  );
}
import type { Regions } from '../api/atlas';
import type { Query } from '../api/useQuery';
type MapProps = {
  v: Scope;
  p: Params;
  snapshot: Snapshot;
  visible: boolean;
  layer: Layer;
  choose: (b: string, d: string) => void;
};
function BoroughMap(props: MapProps) {
  const { p, v } = props;
  const district = useApi(
    'atlas/regions',
    { start: p.start, end: p.end, borough: v.borough, category_label: v.category_label },
    regions,
  );
  return v.district ? (
    <MapContent {...props} mapped={district} />
  ) : (
    <WithCityCount {...props} mapped={district} />
  );
}
function WithCityCount(props: MapProps & { mapped: Query<Regions> }) {
  const { p, v } = props;
  const q = useApi(
    'atlas/groups/areas',
    { start: p.start, end: p.end, category_label: v.category_label },
    groupRows,
  );
  return (
    <MapContent
      {...props}
      cityCount={q.state.kind === 'ready' ? q.state.data.reduce((s, r) => s + r.count, 0) : undefined}
    />
  );
}
function CityMap(props: MapProps) {
  const city = useApi('atlas/regions', props.p, regions);
  return <MapContent {...props} mapped={city} />;
}

function MapContent({
  v,
  p,
  snapshot,
  cityCount,
  visible,
  layer,
  choose,
  mapped,
}: MapProps & { mapped: Query<Regions>; cityCount?: number }) {
  const rows = mapped.state.kind === 'ready' ? mapped.state.data.items : undefined;
  const name = boroughs.find((b) => b.toUpperCase() === v.borough) ?? 'New York City';
  return (
    <div className={'map-layout ' + (!visible ? 'collapsed' : '')}>
      <section className="map-sheet">
        <AtlasMap {...{ v, p, layer }} months={snapshot.edition?.months ?? []} complete={!partial(v, snapshot)} items={rows} select={choose} />
        <Legend layer={layer} items={rows} />
        <div className="map-nav">
          <SelectField name="Go to borough" value={v.borough} onChange={(x) => choose(x, '')}>
            <option value="">All NYC</option>
            {boroughs.map((b) => (
              <option key={b} value={b.toUpperCase()}>
                {b}
              </option>
            ))}
          </SelectField>
          {v.borough && (
            <SelectField name="Go to district" value={v.district} onChange={(x) => choose(v.borough, x)}>
              <option value="">Whole borough</option>
              {districtCodes(v.borough).map((x) => (
                <option key={x} value={x}>
                  District {Number(x) % 100}
                </option>
              ))}
            </SelectField>
          )}
        </div>
        <p className="footnote">
          Reported areas, not incident locations. Counts are not population-adjusted. Special and
          unmatched boards are included in borough totals, not district polygons.
        </p>
      </section>
      {visible && (
        <aside className="regional sheet">
          <div className="section-marker">Regional statistics</div>
          <h2 className="place">
            {name}
            {v.district && ` · District ${Number(v.district) % 100}`}
          </h2>
          <QueryResult query={mapped}>
            {(r) => (
              <Panel
                snapshot={snapshot}
                v={v}
                p={p}
                s={v.district ? r.items.find((x) => String(x.district) === v.district) : r.total}
                denom={v.district || !v.borough ? r.total.count : (cityCount ?? 0)}
              />
            )}
          </QueryResult>
        </aside>
      )}
    </div>
  );
}
export function ExplorePage({ snapshot, v }: { snapshot: Snapshot; v: Scope }) {
  const p = apiParams(v, snapshot);
  return (
    <>
      <Filters
        key={JSON.stringify(v)}
        applied={v}
        snapshot={snapshot}
        apply={(x) => {
          location.hash = href('explore', x);
        }}
      />
      {p && <MapWorkspace {...{ v, p, snapshot }} />}
    </>
  );
}
