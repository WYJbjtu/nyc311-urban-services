import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Check, ChevronDown, SlidersHorizontal } from 'lucide-react';
import type { Snapshot } from '../api/snapshot';
import { useApi, groupRows, format, options, type Params } from '../api/atlas';
import {
  apiParams,
  boroughs,
  defaults,
  districtCodes,
  lastDay,
  partial,
  type Scope,
} from '../analysis/scope';
import { rankedOptions } from '../analysis/problemFacet';

function ProblemPicker({ v, p, change }: { v: Scope; p: Params; change: (s: string) => void }) {
  const { state, reload } = useApi(
    'atlas/facets',
    {
      start: p.start,
      end: p.end,
      borough: v.borough,
      district: v.district,
      agency_code: v.agency_code,
      status: v.status,
      channel: v.channel,
    },
    groupRows,
  );
  const [term, setTerm] = useState('');
  const ref = useRef<HTMLDetailsElement>(null);
  const facet =
    state.kind === 'ready'
      ? {
          total: state.data.reduce((a, x) => a + x.count, 0),
          counts: new Map(
            state.data.flatMap((r) => (r.label === null ? [] : [[r.label, r.count] as const])),
          ),
        }
      : null;
  function choose(label: string) {
    change(label);
    ref.current?.removeAttribute('open');
    ref.current?.querySelector('summary')?.focus();
    setTerm('');
  }
  useEffect(() => {
    function outside(e: PointerEvent) {
      if (!ref.current?.contains(e.target as Node)) ref.current?.removeAttribute('open');
    }
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, []);
  return (
    <div className="field">
      <span>Problem category</span>
      <details
        className="picker"
        ref={ref}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            ref.current?.removeAttribute('open');
            ref.current?.querySelector('summary')?.focus();
          }
        }}
      >
        <summary aria-label={`Problem category: ${v.category_label || 'All problems'}`}>
          <span>{v.category_label || 'All problems'}</span>
          <ChevronDown size={15} />
        </summary>
        <div className="picker-menu">
          <label>
            Find category
            <input type="search" value={term} onChange={(e) => setTerm(e.target.value)} />
          </label>
          <button type="button" onClick={() => choose('')}>
            All problems <span>{facet ? format(facet.total) : '—'}</span>
          </button>
          {facet ? (
            rankedOptions(facet, v.category_label, term).map(([k, n]) => (
              <button
                key={k}
                type="button"
                onClick={() => choose(k)}
                aria-pressed={k === v.category_label}
              >
                {k}
                <span>{format(n)}</span>
              </button>
            ))
          ) : (
            <p role="status">
              {state.kind === 'loading' ? 'Loading counts…' : 'Counts unavailable.'}{' '}
              {state.kind !== 'loading' && (
                <button type="button" onClick={reload}>
                  Retry
                </button>
              )}
            </p>
          )}
        </div>
      </details>
    </div>
  );
}
export function SelectField({
  name,
  value,
  onChange,
  children,
}: {
  name: string;
  value: string;
  onChange: (v: string) => void;
  children: ReactNode;
}) {
  return (
    <label>
      {name}
      <select aria-label={name} value={value} onChange={(e) => onChange(e.target.value)}>
        {children}
      </select>
    </label>
  );
}
function Extra({
  v,
  update,
  more,
}: {
  v: Scope;
  more: boolean;
  update: (k: keyof Scope, val: string) => void;
}) {
  const q = useApi('atlas/options', {}, options);
  return (
    <>
      {(['status', 'agency_code', 'channel'] as const).map((key, i) => {
        if (!more && key !== 'status') return null;
        const vals =
          q.state.kind === 'ready'
            ? [q.state.data.statuses, q.state.data.agencies, q.state.data.channels][i]
            : [];
        return (
          <SelectField
            key={key}
            name={['Status', 'Responsible agency', 'Submission channel'][i]}
            value={v[key]}
            onChange={(x) => update(key, x)}
          >
            <option value="">All</option>
            {[...new Set([...(v[key] ? [v[key]] : []), ...vals])].map((x) => (
              <option key={x}>{x}</option>
            ))}
          </SelectField>
        );
      })}
      {q.state.kind !== 'ready' && (
        <p>
          Filter values {q.state.kind === 'loading' ? 'loading…' : 'unavailable.'}{' '}
          <button type="button" onClick={q.reload}>
            Retry
          </button>
        </p>
      )}
    </>
  );
}
export function Filters({
  applied,
  snapshot,
  apply,
  search = false,
}: {
  applied: Scope;
  snapshot: Snapshot;
  apply: (v: Scope) => void;
  search?: boolean;
}) {
  const [v, set] = useState(applied);
  const p = apiParams(v, snapshot);
  const [more, setMore] = useState(!!(v.status || v.agency_code || v.channel || v.district));
  const base = defaults(snapshot),
    all = snapshot.edition?.months[0] ?? '';
  const [period, setPeriod] = useState(
    v.from === base.from && v.through === base.through
      ? 'latest'
      : v.from === all && v.through === base.through
        ? 'all'
        : 'custom',
  );
  function update(k: keyof Scope, val: string) {
    set((x) => ({ ...x, [k]: val, ...(k === 'borough' ? { district: '' } : {}) }));
  }
  return (
    <form
      className="filters"
      onSubmit={(e) => {
        e.preventDefault();
        if (p) apply(v);
      }}
    >
      <div className="toolbar">
        <SelectField name="Borough" value={v.borough} onChange={(x) => update('borough', x)}>
          <option value="">All NYC</option>
          {boroughs.map((x) => (
            <option value={x.toUpperCase()} key={x}>
              {x}
            </option>
          ))}
        </SelectField>
        {p ? (
          <ProblemPicker v={v} p={p} change={(x) => update('category_label', x)} />
        ) : (
          <label>
            Problem category
            <input disabled value={v.category_label || 'All problems'} readOnly />
          </label>
        )}
        <SelectField
          name="Date range"
          value={period}
          onChange={(x) => {
            setPeriod(x);
            if (x !== 'custom')
              set({ ...v, from: x === 'latest' ? base.from : all, through: base.through });
          }}
        >
          <option value="latest">Latest complete month · {base.from.slice(0, 7)}</option>
          <option value="all">All complete months</option>
          <option value="custom">Custom dates</option>
        </SelectField>
        <button className="apply" disabled={!p}>
          <Check size={16} />
          Apply filters
        </button>
        <button
          type="button"
          className="link-btn"
          onClick={() => {
            set(base);
            setPeriod('latest');
            apply(base);
          }}
        >
          Reset
        </button>
      </div>
      <div className="filter-meta">
        {period === 'custom' ? (
          <>
            <label>
              From
              <input type="date" value={v.from} onChange={(e) => update('from', e.target.value)} />
            </label>
            <label>
              Through (inclusive)
              <input type="date" value={v.through} onChange={(e) => update('through', e.target.value)} />
            </label>
          </>
        ) : (
          <span>
            {v.from} through {v.through}
          </span>
        )}
        <details className="coverage-note">
          <summary>Dataset coverage</summary>
          <p>
            {format(snapshot.accepted)} accepted requests. Complete: {all} through {base.through}.
            Partial pilot: {snapshot.edition?.partial.map((m) => m.slice(0, 7)).join(', ')}. Observed
            creation bounds: {snapshot.coverage?.first.replace('T', ' ')} to{' '}
            {snapshot.coverage?.last.replace('T', ' ')} (source wall time). An unobserved period is not
            zero.
          </p>
        </details>
        {search && (
          <button className="link-btn" type="button" aria-expanded={more} onClick={() => setMore(!more)}>
            <SlidersHorizontal size={14} />
            More filters
          </button>
        )}
        {JSON.stringify(applied) !== JSON.stringify(v) && <em>Changes not applied</em>}
      </div>
      {!p && (
        <p role="alert">
          Choose valid dates (at most 366 days){snapshot.localReview && v.district ? '' : ' within the observed range'} and a district in its matching borough.
        </p>
      )}
      {p && partial(v, snapshot) && (
        <p className="footnote">Not fully covered. Counts describe observed records only; an unobserved period is not zero.</p>
      )}
      {search && (
        <div className="more-filters">
          <Extra v={v} update={update} more={more} />
          {more && (
            <SelectField
              name="Community district"
              value={v.district}
              onChange={(x) => update('district', x)}
            >
              <option value="">{v.borough ? 'All districts' : 'Select a borough first'}</option>
              {districtCodes(v.borough).map((x) => (
                <option key={x} value={x}>
                  District {Number(x) % 100}
                </option>
              ))}
            </SelectField>
          )}
        </div>
      )}
    </form>
  );
}
export function cohortCaption(v: Scope) {
  return `${v.borough || 'All NYC'}${v.district ? ` · District ${Number(v.district) % 100}` : ''} · ${v.from} – ${v.through}${[
    v.category_label,
    v.status,
    v.agency_code,
    v.channel,
  ]
    .filter(Boolean)
    .map((x) => ` · ${x}`)
    .join('')}`;
}
export { lastDay };
