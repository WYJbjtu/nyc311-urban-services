import { useCallback, useState } from 'react';
import { readProblemFacet, rankedOptions } from '../analysis/problemFacet';
import type { ProblemFacet } from '../analysis/problemFacet';
import { useQuery } from '../api/useQuery';
import { categoryLabel, locale, t } from '../i18n';

interface Selection { selected: string; onSelect: (label: string) => void }

export function ProblemFilter({ selected, onSelect, facet, note }: Selection & {
  facet?: ProblemFacet; note?: string;
}) {
  const [search, setSearch] = useState('');
  const options = facet ? rankedOptions(facet, selected, search) : [];
  return <div>
    <label>{t('Problem category')}<select value={selected} onChange={e => onSelect(e.target.value)}
      disabled={!facet && !selected} aria-describedby="category-note">
      <option value="">{t('All problems')}{facet && ` — ${facet.total.toLocaleString(locale())}`}</option>
      {!facet && selected && <option value={selected}>{categoryLabel(selected)} — {t('count unavailable')}</option>}
      {options.map(([label, count]) => <option key={label} value={label} title={label}>{categoryLabel(label)} — {count.toLocaleString(locale())}</option>)}
    </select></label>
    {facet && <label className="category-search">{t('Find category')}<input type="search" value={search}
      onChange={e => setSearch(e.target.value)} /></label>}
    <small id="category-note" role="status">{t(note ?? (selected && !facet?.counts.has(selected)
      ? 'No requests for the selected category in this range.' : 'Counts exclude the problem filter.'))}</small>
  </div>;
}

export function ScopedProblemFilter({ selected, onSelect, borough, start, end }: Selection & {
  borough: string; start: string; end: string;
}) {
  const read = useCallback((signal: AbortSignal) => readProblemFacet(borough, start, end, signal), [borough, start, end]);
  const { state, reload } = useQuery(read);
  const note = state.kind === 'loading' ? 'Loading category counts…' : state.kind === 'unavailable'
    ? state.message : state.kind === 'error' ? 'Could not read category counts.' : undefined;
  return <div>
    <ProblemFilter selected={selected} onSelect={onSelect} facet={state.kind === 'ready' ? state.data : undefined} note={note} />
    {state.kind === 'error' && <button type="button" onClick={reload}>{t('Retry counts')}</button>}
  </div>;
}
