import { useState } from 'react';
import { ArrowRight, Copy } from 'lucide-react';
import { format, object, useApi } from '../api/atlas';
import { SelectField } from '../components/Filters';
import { QueryResult } from '../components/QueryResult';
import { Table } from '../components/Report';
interface Measure {
  rows: number;
  layout: string;
  configuration: string;
  series: string;
  measured_at: string;
  selection: string;
  write_repetitions: number;
  load_ms: number | null;
  table_bytes: number;
  index_bytes: number;
  total_bytes: number;
  bytes_per_request: number;
  dimension_bytes: number;
  build_ms: number | null;
  upsert_ms: number;
  queries: {
    case: string;
    matched: number;
    agency: string | null;
    repetitions: number;
    server_ms: Spread;
    client_ms: Spread;
    nodes: Record<string, string | number>[];
  }[];
}
type Spread = { min: number; median: number; max: number };
interface Evidence {
  version: number;
  contracts: { name: string; purpose: string; sql: string }[];
  accepted: number;
  months: string[];
  disposition: Record<string, number>;
  missing_points: number;
  stop_reason: string;
  board_client_ms: Spread;
  board_matches: number;
  routes_passed: number;
  routes_tested: number;
  measurements: Measure[];
}
const decode = (v: unknown) => {
  const d = object<Evidence>(v);
  if (d.version !== 1 || d.contracts.length !== 6 || !d.measurements.length)
    throw Error('Missing evidence');
  return d;
};
const stages = [
  ['NYC Open Data', 'Public source'],
  ['ETL', 'Verified captures'],
  ['PostgreSQL / PostGIS', 'Accepted facts'],
  ['FastAPI', 'Read-only cohorts'],
  ['React', 'Atlas & tables'],
];
const model = [
  ['data_sources', 'source_id', 'Unique source_key', 'One source → many agencies and requests'],
  [
    'agencies',
    'source_id + agency_code',
    'FK source_id → data_sources',
    'Exact source-specific code; optional curated name',
  ],
  ['categories', 'category_id', 'Unique category_label', 'One global exact label → many requests'],
  [
    'service_requests',
    'request_id',
    'Unique (source_id, external_request_id)',
    'FK source_id; (source_id, agency_code); category_id',
  ],
];
const caption = (x: string) => x.replaceAll('_', ' ');
function SQL({ data }: { data: Evidence }) {
  const [i, set] = useState('0'),
    [msg, say] = useState('');
  const q = data.contracts[Number(i)];
  return (
    <section className="lab-section">
      <h2>SQL contracts</h2>
      <SelectField
        name="Query definition"
        value={i}
        onChange={(v) => {
          set(v);
          say('');
        }}
      >
        {data.contracts.map((r, j) => (
          <option key={r.name} value={j}>
            {caption(r.name)}
          </option>
        ))}
      </SelectField>
      <p>{q.purpose}</p>
      <div className="code-toolbar">
        <span>PostgreSQL · parameterized definition</span>
        <button
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(q.sql);
              say('Copied');
            } catch {
              say('Select the SQL to copy manually.');
            }
          }}
        >
          <Copy size={14} /> Copy SQL
        </button>
        <span role="status">{msg}</span>
      </div>
      <pre tabIndex={0}>
        <code>
          {q.sql
            .split(
              /\b(SELECT|FROM|WHERE|AND|OR|GROUP BY|ORDER BY|LEFT JOIN|JOIN|AS|CASE|WHEN|THEN|ELSE|END|LIMIT|WITH|FILTER|DESC|NULLS LAST)\b/g,
            )
            .map((s, j) => (j % 2 ? <b key={j}>{s}</b> : s))}
        </code>
      </pre>
    </section>
  );
}
function Experiments({ d }: { d: Evidence }) {
  const [n, setN] = useState('1000000'),
    [layout, setL] = useState('normalized'),
    [config, setC] = useState('baseline'),
    [key, setK] = useState('q1_agency_search');
  const m = d.measurements.find(
    (x) => x.rows === +n && x.layout === layout && x.configuration === config,
  )!;
  const q = m.queries.find((x) => x.case === key) ?? m.queries[0];
  const base = d.measurements.filter((x) => x.configuration === 'baseline');
  const choices = (xs: string[]) =>
    xs.map((x) => (
      <option key={x} value={x}>
        {caption(x)}
      </option>
    ));
  return (
    <section className="lab-section">
      <h2>Storage and query performance</h2>
      <p>
        Matched temporary relations; table bytes include TOAST. Dimension bytes are already included in
        totals. Pilot and campaign use different distributions and selection orders.
      </p>
      <Table
        caption="Baseline storage by cohort and layout"
        columns={[
          'Series / rows',
          'Layout',
          'Tables (bytes)',
          'Indexes (bytes)',
          'Total (bytes)',
          'Bytes / request',
          'Dimensions (bytes)',
        ].map((title, i) => ({ title, num: i >= 2 }))}
        rows={base.map((r) => [
          `${r.series} · ${format(r.rows)}`,
          r.layout,
          ...[r.table_bytes, r.index_bytes, r.total_bytes, r.bytes_per_request, r.dimension_bytes].map(
            format,
          ),
        ])}
      />
      <div className="lab-controls">
        <SelectField name="Experiment cohort" value={n} onChange={setN}>
          {[...new Set(base.map((x) => x.rows))].map((x) => (
            <option value={x} key={x}>
              {format(x)}
            </option>
          ))}
        </SelectField>
        <SelectField name="Layout" value={layout} onChange={setL}>
          {choices(['normalized', 'flat'])}
        </SelectField>
        <SelectField name="Index configuration" value={config} onChange={setC}>
          {choices(['baseline', 'candidate'])}
        </SelectField>
        <SelectField name="Read case" value={q.case} onChange={setK}>
          {choices(m.queries.map((x) => x.case))}
        </SelectField>
      </div>
      <p>
        {m.series} · {m.measured_at.slice(0, 10)} UTC · {m.selection} · PostgreSQL 16.16 / PostGIS 3.7.
        Warm, alternating layouts after answer parity. Client time includes round trip and result
        transfer, not browser rendering.
      </p>
      <p>
        {format(q.matched)} matching facts{q.agency && ` · Agency ${q.agency}`} · {q.repetitions}{' '}
        measured reads
      </p>
      <Table
        caption="Read trial timings"
        columns={['Measurement', 'Median (ms)', 'Min (ms)', 'Max (ms)'].map((title, i) => ({
          title,
          num: i > 0,
        }))}
        rows={[
          ['PostgreSQL execution', q.server_ms],
          ['Client latency', q.client_ms],
        ].map(([title, val]) => [
          title as string,
          ...(['median', 'min', 'max'] as const).map((k) => format((val as Spread)[k])),
        ])}
      />
      <p>
        Selected layout: {format(m.total_bytes)} bytes · 1,000-key upsert probe {format(m.upsert_ms)} ms{' '}
        ({m.write_repetitions} trial{m.write_repetitions !== 1 ? 's' : ''})
        {m.build_ms !== null && ` · index build ${format(m.build_ms)} ms`}
        {m.load_ms !== null && ` · layout insert ${format(m.load_ms)} ms`}. Server plan and client timer
        are separate executions.
      </p>
      <details>
        <summary>Representative plan and buffers</summary>
        <Table
          caption="Median server run, redacted plan tree order"
          columns={[
            'Node',
            'Relation / index',
            'Estimated rows',
            'Actual rows',
            'Loops',
            'Local hits',
            'Local reads',
            'Temp reads / writes',
          ].map((title, i) => ({ title, num: i > 1 }))}
          rows={q.nodes.map((r) => [
            r['Node Type'],
            r['Index Name'] ?? r['Relation Name'] ?? '—',
            r['Plan Rows'],
            r['Actual Rows'],
            r['Actual Loops'],
            r['Local Hit Blocks'] ?? 0,
            r['Local Read Blocks'] ?? 0,
            `${r['Temp Read Blocks'] ?? 0} / ${r['Temp Written Blocks'] ?? 0}`,
          ])}
        />
      </details>
      <h3>Index decision</h3>
      <p>
        At 1M the temporary (agency_code, created_at DESC, request_id DESC) index reduced selective DCWP
        normalized server median from 2.950 to 0.096 ms, but cost 40,583,168 additional bytes and did not
        speed broad NYPD search. It needs additional storage and maintenance. Keep the time-page and
        partial spatial indexes; no permanent agency candidate.
      </p>
    </section>
  );
}
export function LabPage() {
  const q = useApi('lab', {}, decode);
  return (
    <div className="lab">
      <section className="lab-section">
        <h2>Application architecture</h2>
        <ol className="pipeline">
          {stages.map(([k, v], i) => (
            <li key={k}>
              <strong>{k}</strong>
              <span>{v}</span>
              {i < 4 && <ArrowRight size={15} />}
            </li>
          ))}
        </ol>
        <h2>Relational model</h2>
        <Table
          caption="Four related tables"
          columns={['Relation', 'Primary key', 'Constraint', 'Relationship'].map((title) => ({ title }))}
          rows={model.map(([a, ...rest]) => [<code>{a}</code>, ...rest])}
        />
        <small>
          Requests are unique within a feed. Categories share an exact global label. Reported names
          remain on requests, not last-seen replacements for agency names.
        </small>
      </section>
      <QueryResult query={q}>
        {(d) => (
          <>
            <section className="lab-section">
              <h2>Data engineering</h2>
              <p>
                <strong>{format(d.accepted)} accepted requests.</strong> {d.months.length} complete
                months (Jan–Oct 2025), plus a partial December 2024 pilot. {format(d.disposition.insert)}{' '}
                campaign inserts and {format(d.disposition.update)} updates. Zero rejections or conflicts
                in the accepted campaign.
              </p>
              <p>
                Checksummed keyset pages preserve observation times. Atomic part and fact checkpoints
                permit replay without duplicate keys. Conflicting or stale observations cannot silently
                overwrite a newer fact. WGS84 validation compares both source representations;{' '}
                {format(d.missing_points)} accepted requests lack a point. No incident coordinates are
                published.
              </p>
            </section>
            <SQL data={d} />
            <Experiments d={d} />
            <section className="lab-section">
              <h2>Full-population application check</h2>
              <p>
                After a scoped board query and transaction-local custom planning, {d.routes_passed}/
                {d.routes_tested} original API cases passed on the accepted database. Bronx:{' '}
                {format(d.board_matches)} matching requests; median in-process client latency{' '}
                {format(d.board_client_ms.median)} ms (range {format(d.board_client_ms.min)}–
                {format(d.board_client_ms.max)} ms). The original run recorded one five-second
                cancellation. These are separate runs, not a guarantee against future timeouts. The
                ten-month citywide median-by-region query remains expensive.
              </p>
              <h2>Experiment limits</h2>
              <p>
                1k/5k pilot and 100k/1M campaign comparisons completed. The 3M dual-layout comparison
                stopped: {d.stop_reason}. No 3M timing is available. Full-application API validation is a
                separate workload. Upstream reads were not transactionally frozen, closure durations
                follow recorded wall time, and cross-city portability is untested.
              </p>
            </section>
          </>
        )}
      </QueryResult>
    </div>
  );
}
