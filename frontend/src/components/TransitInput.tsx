import { useEffect, useId, useState } from 'react';
import { modeName, searchTransit, type Place } from '../api/transit';
import { currentLanguage, dateLabel, labelsFor, publicName, t } from '../i18n';
import './transit-input.css';

const feedNames: Record<string, string> = {
  subway: 'Subway & Staten Island Railway', supplement: 'Subway & SIR · planned changes',
  bronx: 'NYCT Bus · Bronx', brooklyn: 'NYCT Bus · Brooklyn', manhattan: 'NYCT Bus · Manhattan',
  queens: 'NYCT Bus · Queens', staten: 'NYCT Bus · Staten Island', mtabs: 'MTA Bus Company',
  lirr: 'Long Island Rail Road', mnr: 'Metro-North Railroad', siferry: 'Staten Island Ferry', ferry: 'NYC Ferry',
};
export function feedLabel(feed: string) {
  return Object.hasOwn(feedNames, feed) ? t(feedNames[feed]) : feed;
}

// Backend timetable notes include operating-day settings and variable feed lists.
// Preserve unfamiliar provider text; only localize recognized statement forms.
export function timetableNote(note: string, language = currentLanguage()) {
  const { t } = labelsFor(language);
  if (!note || language === 'en') return note;
  return note.split(/(?<=\.) /).map(sentence => {
    const heading = sentence.match(/^(\w+) (\d{4}-\d\d-\d\d) · New York · scheduled only, not live · (.+)\.$/);
    if (heading) return t('{date} · New York · scheduled only, not live · {schedule}.',
      { date: `${dateLabel(heading[2], language)} ${t(heading[1])}`, schedule: t(heading[3]) });
    const missing = sentence.match(/^No service calendar today: (.+)\.$/);
    if (missing) return t('No service calendar today: {feeds}.', { feeds: missing[1] });
    return t(sentence);
  }).join(' ');
}

export function placeCaption(p: Place) {
  return [t(modeName(p.mode)), p.routes.slice(0, 6).join(' · '), p.borough && t(p.borough)].filter(Boolean).join(' · ');
}
export function TransitInput({ label, value, onChange, date, placeholder, required, onSelect }: {
  label: string; value: string; onChange: (value: string) => void; date?: string; placeholder?: string;
  required?: boolean; onSelect?: (place: Place) => void;
}) {
  const id = useId();
  const [selected, select] = useState<Place>();
  const [focused, focus] = useState(false);
  const [index, highlight] = useState(-1);
  const [results, update] = useState<Place[]>([]);
  const chosen = selected?.id === value ? selected : null;
  const search = !chosen && value.trim().length >= 2 && (focused || value.includes(':'));
  useEffect(() => {
    highlight(-1); update([]);
    if (!search) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const { places } = await searchTransit({ q: value.trim(), date }, controller.signal);
        if (controller.signal.aborted) return;
        const match = places.find(p => p.id === value);
        if (match) select(match); else update(places.slice(0, 8));
      } catch { /* A failed suggestion must not prevent explicit place lookup. */ }
    }, 240);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [date, value, search]);
  function choose(p: Place) {
    select(p); onChange(p.id); onSelect?.(p); focus(false);
  }
  const open = focused && !!results.length && !chosen;
  return <div className="transit-input">
    <label htmlFor={id}>{t(label)}</label>
    <input id={id} required={required} autoComplete="off" type="text" maxLength={140} placeholder={t(placeholder ?? 'Public place or stop')}
      role="combobox" aria-autocomplete="list" aria-expanded={open} aria-controls={open ? id + '-list' : undefined}
      aria-activedescendant={open && index >= 0 ? id + '-' + index : undefined}
      title={chosen && placeCaption(chosen) || undefined} value={chosen ? publicName(chosen.name) : value}
      onFocus={() => focus(true)} onBlur={() => focus(false)}
      onChange={e => { select(undefined); onChange(e.target.value); focus(true); }}
      onKeyDown={e => {
        if (!open) return;
        if (e.key === 'Escape') { e.preventDefault(); focus(false); }
        if (e.key === 'Enter' && index >= 0) { e.preventDefault(); choose(results[index]); }
        if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
          e.preventDefault();
          const next = (index + (e.key === 'ArrowDown' ? 1 : -1) + results.length) % results.length;
          highlight(next); document.getElementById(`${id}-${next}`)?.scrollIntoView?.({ block: 'nearest' });
        }
      }} />
    {open && <div id={id + '-list'} role="listbox" aria-label={t('{label} suggestions', { label: t(label) })}>
      {results.map((p, i) => <div id={`${id}-${i}`} key={p.id} role="option" aria-selected={index === i}
        onMouseDown={e => e.preventDefault()} onClick={() => choose(p)}>
        {publicName(p.name)}<small>{placeCaption(p)}</small>
      </div>)}
    </div>}
  </div>;
}
