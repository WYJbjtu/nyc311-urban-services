import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowUp, ArrowUpRight, Building2, ChartNoAxesCombined, ListFilter, MessageCirclePlus } from 'lucide-react';
import { ask, profiles, type Capability, type Profile, type Reply } from '../api/assistant';
import type { Snapshot } from '../api/snapshot';
import { PresentationLanguage, t, useLanguage } from '../i18n';
import './assistant.css';

// Keep charts, evidence tables and decision cards off the first-load path.
const Findings = lazy(() => import('./Findings').then(m => ({ default: m.Findings })));
const examples = [
  { icon: Building2, title: 'Meet the boroughs', question: 'I’m new to NYC. What stands out about the mix of 311 requests in each borough?' },
  { icon: ChartNoAxesCombined, title: 'Subway reliability', question: 'How has the 7 train performed over the past year? Compare journey times and major incidents.' },
  { icon: ListFilter, title: 'Before signing a lease', question: 'I have $2,000 a month for rent and want a commute of at most 40 minutes to Columbia University. Compare noise, heat and transit reliability.' },
];
const options = {
  fast: 'Fast · Flash', thinking: 'Thinking · Flash High', deep: 'Deep Analysis · V4 Pro High', adaptive: 'Adaptive · Experimental',
};
const retryable = ['database_timeout', 'database_unavailable', 'provider_failure', 'unverified', 'partial'];
interface Entry { id: string; question: string; choice?: string; parent: string | null; reply?: Reply; error?: string }
const id = () => crypto.randomUUID().replaceAll('-', '');

const stages: Record<string, string> = {
  pair: 'Aligning both periods and checking the net change…',
  places: 'Looking up public places and checking nearby areas…',
  weather: 'Checking station coverage and observation dates…',
  profiles: 'Checking survey estimates and statistical universes…',
  housing: 'Checking HPD housing violations and buildings…',
  transit: 'Checking transit services in New York…',
  rentals: 'Checking rent measures, periods and costs…',
  followup: 'Checking earlier findings…',
  calculate: 'Calculating differences…',
  repair: 'Rechecking scope and evidence…',
  review_evidence: 'Examining the results…',
  validate: 'Checking cited values…',
};
function stage(event: string) {
  const [kind, detail = ''] = event.split(':');
  if (kind === 'query') return t('Aggregating historical requests · {groups}…', {
    groups: detail.split(',').map(d => t(d)).join(' / '),
  });
  if (kind === 'observed') return t('Received {n} verified result sets', { n: detail });
  return t(Object.hasOwn(stages, kind) ? stages[kind] : 'Reading your question…');
}

function coverage(snapshot: Snapshot | null) {
  const e = snapshot?.edition;
  if (!e?.verified || !e.version || !e.months.length) return t('Coverage not yet verified');
  const months = e.months.map(m => m.slice(0,7));
  const n = (m: string) => Number(m.slice(0,4)) * 12 + Number(m.slice(-2));
  const span = months.length > 1 && months.every((m, i) => n(m) === n(months[0]) + i)
    ? t('{first} to {last}', { first: months[0], last: months.at(-1) }) : months.join(', ');
  return t('311 · Complete months: {span}', { span }) + (e.partial.length ? ` · ${t('Partial: {months}', { months: e.partial.map(m => m.slice(0,7)).join(', ') })}` : '');
}

export function Assistant({ capability, snapshot, activePage = true }: { capability: Capability; snapshot: Snapshot | null; activePage?: boolean }) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [session] = useState(id);
  const [conversation, setConversation] = useState(id);
  const [draft, setDraft] = useState('');
  const [profile, setProfile] = useState<Profile | undefined>(capability.profile ?? undefined);
  const adaptive = profile ? profile === 'adaptive' : capability.adaptive;
  const model = profile ? (profile === 'deep' ? 'deepseek-v4-pro' : 'deepseek-flash') : capability.model;
  const effort = profile ? (profile === 'deep' || profile === 'thinking' ? 'high' : 'disabled') : capability.reasoning;
  const [progress, setProgress] = useState('');
  const [seconds, setSeconds] = useState(0);
  const active = useRef<AbortController | null>(null);
  const latest = useRef<HTMLElement>(null);
  const thread = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const input = useRef<HTMLTextAreaElement>(null);
  const pending = !!progress;
  const last = entries.at(-1);
  const language = useLanguage();
  useEffect(() => () => active.current?.abort(), [activePage]);
  useEffect(() => {
    if (!pending) return;
    const start = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - start) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [pending]);
  useLayoutEffect(() => {
    const list = thread.current;
    if (!list || !activePage) return;
    // Mobile keyboards can resize only the visual viewport, leaving 100dvh unchanged.
    // Leave pinch zoom alone. The shell is scoped to this route, not the other workspaces.
    const shell = list.closest<HTMLElement>('.app-shell');
    const viewport = window.visualViewport;
    const resize = () => {
      if (!shell || !viewport) return;
      if (viewport.scale === 1) shell.style.setProperty('--ai-height', `${viewport.height}px`);
      else shell.style.removeProperty('--ai-height');
    };
    resize();
    viewport?.addEventListener('resize', resize);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (latest.current && pinned.current) list.scrollTop = list.scrollHeight;
    });
    observer?.observe(list);
    return () => {
      viewport?.removeEventListener('resize', resize);
      shell?.style.removeProperty('--ai-height');
      observer?.disconnect();
    };
  }, [capability.configured, activePage]);
  useLayoutEffect(() => {
    const list = thread.current;
    if (!list) return;
    if (!entries.length) { list.scrollTop = 0; pinned.current = true; return; }
    if (!pinned.current) return;
    // A long answer opens at its start, not at the bottom of the charts. Only
    // scroll this pane; scrollIntoView could also move the app header or page.
    list.scrollTop = pending ? list.scrollHeight : latest.current?.offsetTop ?? 0;
  }, [entries, pending]);

  async function send(value: string, retry = false, choice?: string) {
    const question = value.trim();
    if (!question || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    const previous = (retry ? entries.slice(0, -1) : entries).slice(-11);
    const parent = (retry ? last?.parent : last?.reply?.parent ?? last?.parent) ?? null;
    const entry = { id: id(), question, parent, choice };
    pinned.current = true;
    setSeconds(0); setEntries([...previous, entry]); setDraft(''); setProgress('initial');
    try {
      // Only the loopback validator may reconsider a rejected question. Never add it to history.
      const blocked = previous.at(-1);
      const reconsider = blocked?.reply?.status === 'unsupported' && /个人信息|隐私|私密|私人信息|敏感信息|personal|private|sensitive/i.test(question);
      const reply = await ask(question, parent, controller.signal, { session, conversation }, setProgress, profile,
        reconsider ? blocked.question : undefined, language, choice);
      if (!controller.signal.aborted) setEntries([...previous, { ...entry, reply }]);
    } catch (error) {
      if (!controller.signal.aborted) setEntries([...previous, { ...entry,
        error: error instanceof Error && error.message === 'expired' ? 'Conversation expired. Start a new conversation.' : 'No complete response was received.' }]);
    } finally {
      if (controller.signal.aborted) { pinned.current = false; setEntries(entries); setDraft(question); }
      active.current = null; setProgress('');
    }
  }

  if (!capability.configured) return <p hidden={!activePage} role="alert">{t('Assistant disabled: {reason}.', { reason: t(capability.configuration_error ?? 'configuration unavailable') })}</p>;
  return <div hidden={!activePage} className={activePage ? 'ai-layout' : undefined}>
    <header className="ai-heading">
      <div><b>{t('NYC 311 · Transit · Rents · HPD · Weather · ACS 2020–24 & 2025')}</b><p aria-label={t('Dataset coverage')}>{coverage(snapshot)}</p></div>
      <button type="button" aria-label={t('New conversation')} title={t('New conversation')} disabled={pending || !entries.length} onClick={() => {
        setEntries([]); setDraft(''); setConversation(id()); input.current?.focus();
      }}><MessageCirclePlus size={18} aria-hidden /><span>{t('New conversation')}</span></button>
    </header>
    <div className="ai-thread" role="region" aria-label={t('Conversation')} tabIndex={0} ref={thread} onScroll={e => {
      const el = e.currentTarget;
      pinned.current = el.scrollHeight - el.clientHeight - el.scrollTop <= 2;
    }}>
    {!entries.length && <section className="ai-welcome">
      <h2>{t('What do you want to understand about New York?')}</h2>
      <p>{t('Compare commutes, rents and housing violations using published statistics, not live listings. Use public place names, not home addresses.')}</p>
      <div className="ai-examples">{examples.map(({ icon: Icon, question, title }) =>
        <button key={title} onClick={() => { setDraft(t(question)); input.current?.focus(); }}>
          <span><Icon size={18} aria-hidden />{t(title)}<ArrowUpRight size={15} aria-hidden /></span>{t(question)}
        </button>)}</div>
    </section>}
    {entries.map(({ id: key, question, reply, error, choice }, i) => <article key={key} ref={i === entries.length - 1 ? latest : null}>
      <h2>{question}</h2>
      {reply && <Suspense fallback={<p role="status">{t('Opening results…')}</p>}>
        <PresentationLanguage.Provider value={reply.language ?? language}>
          <Findings question={question} reply={reply} snapshot={snapshot} language={reply.language ?? language}
            previous={entries[i - 1]?.reply} onChoice={i === entries.length - 1 && !pending && reply.parent ?
              (id, label) => send(label, false, id) : undefined} />
        </PresentationLanguage.Provider>
      </Suspense>}
      {error && <p role="alert">{t(error)}</p>}
      {i === entries.length - 1 && !pending && <div className="ai-next">
        {(error || (reply && retryable.includes(reply.status))) && <button onClick={() => send(question, true, choice)}>{t('Retry')}</button>}
        {reply?.follow_up && !Object.keys(reply.choices ?? {}).length && <button onClick={() => { setDraft(reply.follow_up!); input.current?.focus(); }}>
          <ArrowUpRight size={16} aria-hidden />{reply.follow_up}</button>}
        {reply && reply.evidence.length > 0 && reply.status === 'success' && !reply.follow_up && !Object.keys(reply.choices ?? {}).length &&
          <button onClick={() => { setDraft(t('Could you explain what matters most in simpler terms, with fewer numbers?')); input.current?.focus(); }}>
            <ArrowUpRight size={16} aria-hidden />{t('Explain simply')}</button>}
      </div>}
    </article>)}
    {pending && <p className="ai-progress"><span role="status">{stage(progress)}</span> <small>{t('{seconds}s', { seconds })}</small></p>}
    </div>
    <div className="ai-dock">
      <form onSubmit={e => { e.preventDefault(); void send(draft); }}>
        <textarea id="ai-message" ref={input} rows={2} value={draft} disabled={pending} required maxLength={750}
          aria-label={t(last?.reply?.pending ? 'Clarify your question' : entries.length ? 'Ask a follow-up' : 'Your question')}
          onChange={e => setDraft(e.target.value)} onKeyDown={e => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(draft); }
          }} placeholder={t(entries.length ? 'Ask a follow-up or change the scope…' : 'Ask in English or Chinese…')} />
        <label className="ai-profile"><span>{t('Model')}</span>
          <select aria-label={t('Model')} value={profile ?? ''} disabled={pending}
            onChange={e => setProfile(profiles.find(p => p === e.target.value))}>
            {!capability.profile && <option value="">{t('Server default')}</option>}
            {profiles.map(p => <option key={p} value={p}>{t(options[p])}</option>)}
          </select>
        </label>
        {pending ? <button key="cancel" type="button" onClick={e => { e.preventDefault(); active.current?.abort(); }}>{t('Cancel')}</button> :
          <button key="send" type="submit" disabled={!draft.trim()}>{t('Send')} <ArrowUp size={16} aria-hidden /></button>}
      </form>
      <p className="ai-mode"><span>DeepSeek · {model} · {t(capability.resource_policy)}{effort && ` · ${t('thinking {effort}', { effort: t(effort) })}`}{adaptive && ` · ${t('Adaptive: may switch to Thinking or Deep Analysis for complex or stalled work')}`} · </span>{t('Paid calls send your question, analysis context and public aggregates. Public venue names may go to NYC GeoSearch. Don’t enter private data.')}</p>
    </div>
  </div>;
}
