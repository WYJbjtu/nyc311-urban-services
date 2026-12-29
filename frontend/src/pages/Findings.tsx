import { t, useLabels, type Language } from '../i18n';
import { ArrowUpRight } from 'lucide-react';
import { navigation, type Evidence, type Reply } from '../api/assistant';
import type { Snapshot } from '../api/snapshot';
import { chartInk, Grid, scope } from './AnalyticalViews';
import { RequestViews } from './RequestViews';
import { WeatherSelection, WeatherStudies } from './WeatherViews';
import AcsViews, { ProfileEvidence } from './AcsViews';
import { HousingEvidence, HousingViews } from './HousingViews';
import { commercial, rentalExport } from '../api/rentals';
import { RentalEvidence, RentalViews } from './RentalViews';
import { AssistantTransit } from './AssistantTransit';
import { alignedPeriods, PeriodComparison } from './PeriodComparison';

function disposition(reply: Reply, translate = t) {
  switch (reply.status) {
    case 'success': return reply.execution.outcome === 'recovered_success' ? translate('Recovered') : '';
    case 'partial': return translate('Partial analysis');
    case 'clarify': return translate('Clarification needed');
    case 'unavailable': return translate('Outside coverage');
    case 'unsupported': return translate('Not sent to provider');
    default: return translate('Unsuccessful');
  }
}

function Denominator({ e }: { e: Evidence }) {
  const { t, locale } = useLabels();
  if (!e.query?.baseline || e.total == null || e.before_total == null) return null;
  const change = e.total - e.before_total;
  const overlap = e.query.start <= e.query.baseline.end_inclusive && e.query.baseline.start <= e.query.end_inclusive;
  return <p className="ai-baseline">{t('Total requests')} · {e.before_total.toLocaleString(locale())} → {e.total.toLocaleString(locale())}
    {' · '}{t('Net')} {change > 0 ? '+' : ''}{change.toLocaleString(locale())}.{' '}
    {overlap && <strong>{t('Overlapping windows, not independent samples.')} </strong>}
    {e.query.all_categories_base && <strong>{t('Totals use selected categories; shares, ranks and contributions use all categories after exclusions.')} </strong>}
    {t('Contribution = component change / group net change. Negative values offset it; undefined for zero net change.')}</p>;
}

// Only the already published data from this turn, never the conversation,
// narrative, capability token, diagnostics or a second request to the server.
function download({ evidence, profiles = [], studies = [], housing = [], rentals = [], calculations = [], supporting = [] }: Reply) {
  const data = JSON.stringify({ evidence, profiles, studies, calculations, ...rentalExport(rentals), ...(housing.length ? { housing } : {}),
    ...(supporting.length ? { supporting } : {}) }, null, 2);
  const url = URL.createObjectURL(new Blob([data], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'cityquery-aggregates.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function Sources({ reply, snapshot, zh }: { reply: Reply; snapshot: Snapshot | null; zh: boolean }) {
  const { t, locale } = useLabels();
  const count = [reply.evidence, reply.supporting, reply.calculations, reply.profiles, reply.studies, reply.housing, reply.rentals]
    .reduce((n, list) => n + (list?.length ?? 0), 0);
  if (!count) return null;
  const excluded = reply.rentals?.filter(commercial).length ?? 0;
  return <details className="ai-sources" style={chartInk('311')}><summary>{t('Sources & calculations')} · {count}</summary>
    {excluded > 0 && <p>{t('Market data is for local viewing only. It is excluded from JSON downloads because redistribution rights are limited.')}</p>}
    {count > excluded && <button type="button" onClick={() => download(reply)}>{t('Download aggregates (JSON)')}</button>}
    {reply.calculations?.map(c => <section key={c.id}>
      <h3>{t(c.op === 'min' ? 'Minimum' : c.op === 'max' ? 'Maximum' : c.op)} ({c.values.join(', ')}) = {c.value}{['percent', 'change'].includes(c.op) && '%'}</h3>
      <p>{t(c.args.every(a => typeof a === 'string') ? 'Observed cells' :
        c.args.every(a => typeof a === 'number') ? 'Supplied or illustrative inputs, not observations' :
        'Calculation with observed and illustrative inputs')} · {c.args.join(', ')}</p>
    </section>)}
    {reply.evidence.map(e => <section key={e.id}>
      <h3>{e.id} · {scope(e, false, zh)} {e.reused && <>· {t('Reused')}</>}</h3>
      <p>{t(e.dataset)} · {e.edition} · {t(e.coverage)}{e.total != null && <> · {t('{count} requests before top N', { count: e.total.toLocaleString(locale()) })}</>}</p>
      <Denominator e={e} />
      <Grid e={e} cited={reply.references} zh={zh} />
      {e.query && !!e.query.group_by.length && <p>{t('Share = requests / {base} within {scope}, before top N.', {
        base: t(e.query.all_categories_base ? 'all categories after exclusions' : 'filtered requests'),
        scope: e.query.group_by.slice(0, -1).map(key => t(key)).join(' / ') || t('the selection'),
      })}{' '}{t(e.query.baseline ?
        'Groups aligned across both periods. Difference = target − baseline; relative change uses baseline. Rank gain = prior − current. pp = percentage points.' :
        'Observed groups only. Calendar buckets are clipped to the requested dates; daily means use selected calendar days.')}</p>}
      {e.truncated && <p>{t('Only the requested top groups are displayed.')} {e.ties_cut && t('The cutoff splits a tie.')}</p>}
      {e.contrast && <p>{t('Difference = compared − baseline. Change = difference / baseline. Differences in percentages are percentage points.')}</p>}
      {e.query?.closure && <p>{t('Closed % uses all row requests. Median and quartile hours use only Closed requests with a nonnegative recorded interval.')}</p>}
      <div className="ai-links">{['quick-analysis', 'detailed-search'].map(page => {
        const url = navigation(e, page, snapshot);
        return url && <a key={page} href={url}>{t(page === 'detailed-search' ? 'Open in Detailed Search' : 'Open in Quick Analysis')} <ArrowUpRight size={14} aria-hidden /></a>;
      })}</div>
    </section>)}
    {reply.references.length > 0 && <p>{t('Cited cells')} · {reply.references.join(', ')}</p>}
    {!!reply.supporting?.length && <details><summary>{t('Other queries this turn (not cited)')}</summary>
      {reply.supporting.map(e => <section key={e.id}>
        <h3>{e.id} · {scope(e, false, zh)}</h3>
        <p>{t(e.dataset)} · {e.edition} · {t(e.coverage)}</p>
        <Denominator e={e} />
        <Grid e={e} cited={[]} zh={zh} />
      </section>)}
    </details>}
  </details>;
}

// A model sometimes supplies a compact comparison in prose rather than a chart.
// Only recognize rectangular pipe tables. All cell contents stay plain React text.
function Paragraph({ text }: { text: string }) {
  const lines = text.trim().split('\n').map(line => line.trim());
  if (lines.length >= 3 && lines.every(line => line.startsWith('|') && line.endsWith('|'))) {
    const [head, rule, ...body] = lines.map(line => line.slice(1, -1).split('|').map(s => s.trim()));
    if (head.length > 1 && rule.every(cell => /^:?-{3,}:?$/.test(cell)) &&
        [rule, ...body].every(row => row.length === head.length)) {
      return <div className="ai-scroll" tabIndex={0}><table>
        <thead><tr>{head.map((cell, i) => <th key={i} scope="col">{cell}</th>)}</tr></thead>
        <tbody>{body.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>)}</tbody>
      </table></div>;
    }
  }
  return <p>{text.split(/(\*\*[^*]+\*\*)/g).map((s, j) => s.startsWith('**') ? <strong key={j}>{s.slice(2, -2)}</strong> : s)}</p>;
}

// Rendering is a projection. An explicit empty list is a prose-only answer.
// Legacy receipts still support their requested 311 views and standalone findings.
function primaryVisuals(reply: Reply) {
  if (reply.hide_study_charts) return [];
  if (reply.visuals != null) return [...new Set(reply.visuals)];
  const transit = reply.transit ?? [];
  const trips = transit.filter(t => t.comparison || t.query.operation === 'journey');
  if (trips.length) return trips.map(t => t.id);
  const requests = reply.views.map(v => v.source);
  if (requests.length) return requests;
  if (transit.length && !reply.evidence.length) return transit.map(t => t.id);
  if (reply.profiles?.length) return reply.profiles.map(p => p.id);
  if (!reply.evidence.length) return [...(reply.studies ?? []), ...(reply.housing ?? [])].map(w => w.id);
  return [];
}

export function Findings({ reply, snapshot, question = '', language, previous, onChoice }: {
  reply: Reply; snapshot: Snapshot | null; question?: string; language?: Language; previous?: Reply; onChoice?: (key: string, label: string) => void;
}) {
  const { t } = useLabels();
  const x = reply.execution;
  const primary = primaryVisuals(reply);
  const transit = reply.transit ?? [];
  const selected = transit.filter(t => primary.includes(t.id));
  const background = transit.filter(t => !primary.includes(t.id));
  const weather = (reply.studies ?? []).filter(w => primary.includes(w.id));
  const violations = (reply.housing ?? []).filter(h => primary.includes(h.id));
  const periods = (!reply.artifact_kind || reply.artifact_kind === 'table') && alignedPeriods(weather, violations);
  const profiles = reply.profiles ?? [], housing = reply.housing ?? [], rentals = reply.rentals ?? [];
  const credits = [...new Set(rentals.filter(commercial).map(p => p.attribution))];
  const localOnly = credits.length > 0 || transit.some(r => r.comparison?.criteria.rent);
  // The shared shell supplies the display language. Previously saved stand-alone
  // reports may have no preference; never rewrite an answer on a language change.
  const answerChinese = /[\u3400-\u9fff]/u.test(reply.answer);
  const zh = language ? language === 'zh-CN' : answerChinese;
  const scopes = [...new Set(reply.evidence.filter(e => e.query).map(e => scope(e, true, zh)))];
  // Never resolve a stray or malformed slot from prose on the client.
  const prose = reply.answer.replace(/\[\s*(?:[EAWCHRT]\d+)(?:\s*\.\s*\w+)*\s*\][%％]?/gi, '—');
  const choices = onChoice ? Object.entries(reply.choices ?? {}) : [];
  const list = choices.map(([, label]) => label).join(' · ');
  // Suppress only the exact standalone list already rendered as actionable labels.
  const answer = choices.length > 1 && prose.includes(list) ? prose.replace('？' + list + '。', '？')
    .replace(/\s+$/, '').replace('。 可选地点有' + list + '。', '。')
    .replace(' Options include ' + list + '.', '') : prose;
  const status = disposition(reply, t);
  const goal = (key: string) => t(key.replaceAll('_', ' '));
  return <section className="ai-finding" data-local-only={localOnly || undefined} lang={zh ? "zh-CN" : "en"}>
    {localOnly && <p className="ai-print-note">{t('Local market comparison omitted from print.')}</p>}
    <div className="ai-byline">CityQuery {status && <span>{status}</span>}</div>
    <div className="ai-answer" lang={(reply.language ? reply.language === 'zh-CN' : answerChinese) ? 'zh' : 'en'}>{answer.split(/\n\s*\n/).map((p, i) => <Paragraph key={i} text={p} />)}</div>
    {!!choices.length && <div className="ai-next">
      {choices.map(([id, label]) => <button type="button" className="ai-choice" key={id}
        onClick={() => onChoice?.(id, label)}>{label}</button>)}
    </div>}
    {credits.length > 0 && <p className="ai-rent-credit">{credits.join(' · ')}</p>}
    {selected.length > 0 && <AssistantTransit reply={{ ...reply, transit: selected }} question={question} previous={previous} />}
    {!reply.hide_study_charts && <>
      {!!rentals.length && <RentalViews results={rentals} housing={housing} primary={primary} zh={zh} question={question} artifact_kind={reply.artifact_kind} />}
      {periods ? <PeriodComparison rows={periods} zh={zh} /> : <>
        {!!violations.length && <HousingViews results={violations} primary={primary} zh={zh} question={question} artifact_kind={reply.artifact_kind} />}
        <WeatherSelection studies={weather} zh={zh} kind={reply.artifact_kind} detail={/逐日|每日|每天|daily|by day/i.test(question)} />
      </>}
      <RequestViews question={question} reply={reply} primary={primary} zh={zh} />
      {!!profiles.length && <AcsViews results={profiles} zh={zh} question={question} primary={primary} artifact_kind={reply.artifact_kind} />}
    </>}
    <details className="ai-inspector"><summary>{t('Evidence & run details')}</summary>
    {background.length > 0 && <details><summary>{t('Transit evidence & local calculations')}</summary>
      <AssistantTransit reply={{ ...reply, transit: background, hide_study_charts: true }} previous={previous} />
    </details>}
    {(reply.details || scopes.length > 0) && <details className="ai-scope"><summary>{t('Places & scope')}</summary>
      {reply.details && <p>{reply.details}</p>}
      {scopes.map(text => <p key={text}>{text}</p>)}
    </details>}
    {rentals.map(r => <RentalEvidence key={r.id} result={r} zh={zh} cited={reply.study_references} />)}
    {housing.map(h => <HousingEvidence key={h.id} result={h} zh={zh} cited={reply.study_references} />)}
    {profiles.map(p => <ProfileEvidence key={p.id} p={p} zh={zh} />)}
    <WeatherStudies studies={reply.studies ?? []} zh={zh} hideCharts primary={[]} />
    <Sources reply={reply} snapshot={snapshot} zh={zh} />
    <details className="ai-diagnostics"><summary>{t('Run details')} · {t('{seconds}s', { seconds: (x.elapsed_ms / 1000).toFixed(1) })}</summary>
      <p>{t(x.outcome)} · {x.model}{x.reasoning && <> · {t('thinking {effort}', { effort: t(x.reasoning) })}</>} · {t(x.policy)} · {t('{rounds} rounds · {requests} HTTP · {tools} tools · {edits} revisions · {reused} reused', {
        rounds: x.model_calls, requests: x.attempts.length, tools: x.tool_calls, edits: x.revisions, reused: x.reused_tools,
      })}</p>
      {x.routing && <p>{t(x.profile ?? 'Server')} · {t(x.routing)} · {t('Answer checks')} {x.answer_checks ?? '—'} ({x.validation_ms?.toFixed(1)} ms) · {t('Recovery')} {x.recovery_ms?.toFixed(1)} ms</p>}
      <p>{t('Completed')}: {x.completed.map(goal).join(', ') || '—'} · {t('Unanswered')}: {x.unanswered.map(goal).join(', ') || '—'}</p>
      {x.investigation != null && <>
        <p>{t('Investigation')} {x.investigation} · {x.relation && t(x.relation)} · {t('Recalled')}: {x.recalled?.join(', ') || '—'} · {t('Withdrawn')}: {x.invalidated?.join(', ') || '—'} · {t('Superseded')}: {x.superseded?.join(', ') || '—'}</p>
        <p>{t('Context')} {x.context_ms?.toFixed(1)} ms · {t('Semantic checks')} {x.semantic_ms?.toFixed(1)} ms · {t('{count} values checked · {omissions} omissions', { count: x.checked_metrics, omissions: x.removed_claims })} · {t('Scope blocks')} {x.scope_blocks} · {t('Scope repairs')}: {x.scope_repairs?.flat().map(key => t(key)).join(', ') || '—'}</p>
      </>}
      <p>{Object.entries(x.basis).map(([k, v]) => `${t(k)}: ${t(String(v))}`).join(' · ')}</p>
      <p>{t('Model')} {x.model_ms.toFixed()} ms · {t('DB')} {x.db_ms.toFixed()} ms · {t('checks (summed)')} {x.verification_ms.toFixed()} ms · {t('Tokens {input} in / {output} out', { input: x.input_tokens ?? '?', output: x.output_tokens ?? '?' })}
        {x.reasoning && x.reasoning !== 'disabled' && <> ({t('including {tokens} reasoning', { tokens: x.reasoning_tokens ?? '?' })})</>} · {t('cache hit/miss')} {x.cache_hit_tokens ?? '?'}/{x.cache_miss_tokens ?? '?'} · {t('estimate')} {x.estimated_usd == null ? t('unknown') : `$${x.estimated_usd.toFixed(7)}`}</p>
      {!!x.events?.length && <ol className="ai-events">{x.events.map(({ event, round, ...meta }, i) =>
        <li key={i}>{round} · {goal(event)} {Object.keys(meta).length > 0 && <code>{JSON.stringify(meta)}</code>}</li>)}</ol>}
      {x.timeline.map((step, i) => <p key={i}>{t('Batch')} {step.batch} · {t(step.tool)} {step.dimensions.map(key => t(key)).join(' / ')} {step.inputs?.length ? `${t('from')} ${step.inputs.map(key => t(key)).join(', ')}` : ''} {step.evidence_id && `→ ${step.evidence_id}`} · {t(step.status)} · {step.tool_ms.toFixed()} ms
        {step.route_ms != null && <> · {t(step.reused_schedule ? 'Reused timetable' : 'Timetable calculation')} {step.route_ms.toFixed(1)} ms</>}
        {step.join_ms != null && <> · {t('Local comparison')} {step.join_ms.toFixed(1)} ms</>}</p>)}
      {x.recovery.map((r, i) => <p key={i}>{t(r.strategy)} · {t(r.category)} · {t(r.resolved ? 'resolved' : 'unresolved')}</p>)}
      <p>{x.failure && <>{t(x.failure)} · </>}{t('Run')} {x.run_id} · {t('Conversation')} {x.conversation_id} · {t('Turn')} {x.turn_id}</p>
    </details>
    </details>
  </section>;
}
