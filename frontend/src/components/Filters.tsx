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
import { categoryLabel, t } from '../i18n';

export function ProblemPicker({ v, p, change }: { v: Scope; p: Params; change: (s: string) => void }) {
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
  const current = v.category_label ? categoryLabel(v.category_label) : t('All problems');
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
      <span>{t('Problem category')}</span>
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
        <summary aria-label={t('Problem category: {name}', { name: current })}>
          <span title={v.category_label || undefined}>{current}</span>
          <ChevronDown size={15} />
        </summary>
        <div className="picker-menu">
          <label>
            {t('Find category')}
            <input type="search" value={term} onChange={(e) => setTerm(e.target.value)} />
          </label>
          <button type="button" onClick={() => choose('')}>
            {t('All problems')} <span>{facet ? format(facet.total) : '—'}</span>
          </button>
          {facet ? (
            rankedOptions(facet, v.category_label, term).map(([k, n]) => (
              <button
                key={k}
                type="button"
                onClick={() => choose(k)}
                aria-pressed={k === v.category_label}
                title={k}
              >
                {categoryLabel(k)}
                <span>{format(n)}</span>
              </button>
            ))
          ) : (
            <p role="status">
              {t(state.kind === 'loading' ? 'Loading counts…' : 'Counts unavailable.')}{' '}
              {state.kind !== 'loading' && (
                <button type="button" onClick={reload}>
                  {t('Retry')}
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
      {t(name)}
      <select aria-label={t(name)} value={value} onChange={(e) => onChange(e.target.value)}>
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
            <option value="">{t('All')}</option>
            {[...new Set([...(v[key] ? [v[key]] : []), ...vals])].map((x) => (
              <option key={x} value={x}>{key === 'agency_code' ? x : t(x)}</option>
            ))}
          </SelectField>
        );
      })}
      {q.state.kind !== 'ready' && (
        <p>
          {t(q.state.kind === 'loading' ? 'Filter values loading…' : 'Filter values unavailable.')}{' '}
          <button type="button" onClick={q.reload}>
            {t('Retry')}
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
  const months = snapshot.edition?.months ?? [];
  const years = [...new Set(months.map((m) => m.slice(0, 4)))];
  const presets = [
    { key: 'latest', label: `${t('Latest complete month')} · ${base.from.slice(0, 7)}`, from: base.from, through: base.through },
    { key: 'all', label: t('All complete months'), from: all, through: base.through },
    ...(years.length > 1 ? years.map((year) => {
      const available = months.filter((m) => m.startsWith(year));
      const from = available[0], through = lastDay(available.at(-1)!);
      return { key: year, label: available.length === 12 ? `${t('Full year')} · ${year}` : `${from.slice(0, 7)} ${t('to')} ${through.slice(0, 7)}`, from, through };
    }) : []),
  ].filter((item) => !partial({ ...v, from: item.from, through: item.through }, snapshot));
  const [period, setPeriod] = useState(
    presets.find((item) => v.from === item.from && v.through === item.through)?.key ?? 'custom',
  );
  const unrestricted = snapshot.localReview && v.district;
  const bounds = unrestricted ? {} : { min: snapshot.coverage?.first.slice(0, 10), max: snapshot.coverage?.last.slice(0, 10) };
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
          <option value="">{t('All NYC')}</option>
          {boroughs.map((x) => (
            <option value={x.toUpperCase()} key={x}>
              {t(x)}
            </option>
          ))}
        </SelectField>
        {p ? (
          <ProblemPicker v={v} p={p} change={(x) => update('category_label', x)} />
        ) : (
          <label>
            {t('Problem category')}
            <input disabled value={v.category_label ? categoryLabel(v.category_label) : t('All problems')} readOnly />
          </label>
        )}
        <SelectField
          name="Date range"
          value={period}
          onChange={(x) => {
            setPeriod(x);
            const item = presets.find((item) => item.key === x);
            if (item) set({ ...v, from: item.from, through: item.through });
          }}
        >
          {presets.map(({ key, label }) => <option key={key} value={key}>{label}</option>)}
          <option value="custom">{t('Custom dates')}</option>
        </SelectField>
        <button className="apply" disabled={!p}>
          <Check size={16} />
          {t('Apply filters')}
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
          {t('Reset')}
        </button>
      </div>
      <div className="filter-meta">
        {period === 'custom' ? (
          <>
            <label>
              {t('From')}
              <input type="date" {...bounds} value={v.from} onChange={(e) => update('from', e.target.value)} />
            </label>
            <label>
              {t('Through (inclusive)')}
              <input type="date" {...bounds} value={v.through} onChange={(e) => update('through', e.target.value)} />
            </label>
          </>
        ) : (
          <span>
            {v.from} {t('through')} {v.through}
          </span>
        )}
        <details className="coverage-note">
          <summary>{t('Dataset coverage')}</summary>
          <p>
            {t('{count} accepted requests. Complete: {complete}. Partial months: {partial}.', {
              count: format(snapshot.accepted),
              complete: presets.some((x) => x.key === 'all') ? `${all} ${t('through')} ${base.through}` : months.map((m) => m.slice(0, 7)).join(', '),
              partial: snapshot.edition?.partial.map((m) => m.slice(0, 7)).join(', ') || t('none'),
            })}{' '}
            {t('Observed creation bounds: {start} to {end} (source wall time). An unobserved period is not zero.', {
              start: snapshot.coverage?.first.replace('T', ' ') ?? '—', end: snapshot.coverage?.last.replace('T', ' ') ?? '—',
            })}
          </p>
        </details>
        {search && (
          <button className="link-btn" type="button" aria-expanded={more} onClick={() => setMore(!more)}>
            <SlidersHorizontal size={14} />
            {t('More filters')}
          </button>
        )}
        {JSON.stringify(applied) !== JSON.stringify(v) && <em>{t('Changes not applied')}</em>}
      </div>
      {!p && (
        <p role="alert">
          {t(unrestricted ? 'Choose ordered dates and a district in its matching borough.' : 'Choose ordered dates within the observed range and a district in its matching borough.')}
        </p>
      )}
      {p && partial(v, snapshot) && (
        <p className="footnote">{t('Not fully covered. Counts describe observed records only; an unobserved period is not zero.')}</p>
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
              <option value="">{t(v.borough ? 'All districts' : 'Select a borough first')}</option>
              {districtCodes(v.borough).map((x) => (
                <option key={x} value={x}>
                  {t('District {number}', { number: Number(x) % 100 })}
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
  return [
    t(v.borough || 'All NYC'),
    v.district && t('District {number}', { number: Number(v.district) % 100 }),
    `${v.from} – ${v.through}`,
    v.category_label && categoryLabel(v.category_label),
    t(v.status), v.agency_code, t(v.channel),
  ].filter(Boolean).join(' · ');
}
export { lastDay };
