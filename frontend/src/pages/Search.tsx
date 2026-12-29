import { useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, X } from 'lucide-react';
import { apiParams, href, type Scope } from '../analysis/scope';
import { page, record, text, useApi, wall, type Params, type RequestRow } from '../api/atlas';
import type { Snapshot } from '../api/snapshot';
import { cohortCaption, Filters } from '../components/Filters';
import { Table } from '../components/Report';
import { QueryResult } from '../components/QueryResult';
import { categoryLabel, t } from '../i18n';

const detailText = (r: RequestRow) => t(r.detail_withheld ? 'Not released' : text(r.problem_detail));
function Detail({ id, close }: { id: string; close: () => void }) {
  const q = useApi(`requests/${id}`, {}, record);
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    d?.showModal();
    return () => d?.close();
  }, []);
  return (
    <dialog ref={ref} onCancel={close} aria-labelledby="detail-heading" className="detail-dialog">
      <div className="section-head">
        <h2 id="detail-heading">{t('Request details')}</h2>
        <button onClick={close} aria-label={t('Close details')}>
          <X size={16} />
        </button>
      </div>
      <QueryResult query={q}>
        {(r) => (
          <dl className="register">
            {Object.entries({
              'Request identifier': r.external_request_id,
              'Problem category': r.category_label,
              'Problem detail': detailText(r),
              'Current status': r.status,
              'Created (wall time)': wall(r.created_at),
              'Closed (wall time)': wall(r.closed_at),
              'Responsible agency': r.reported_agency_name ?? r.agency_display_name,
              'Agency code': r.agency_code,
              Borough: r.administrative_area,
              'Community district': r.district ? String(r.district) : null,
              'Submission channel': r.submission_channel,
            }).map(([k, val]) => (
              <div key={k}>
                <dt>{t(k)}</dt>
                <dd>{k === 'Problem category' ? categoryLabel(val) : k === 'Request identifier' && val ? val : t(text(val))}
                  {k === 'Problem category' && val && val !== categoryLabel(val) && <small> · {val}</small>}
                </dd>
              </div>
            ))}
          </dl>
        )}
      </QueryResult>
    </dialog>
  );
}
function Results({ p }: { p: Params }) {
  const [cursors, set] = useState<string[]>(['']);
  const [id, select] = useState('');
  const q = useApi('requests', { ...p, limit: '25', cursor: cursors.at(-1)! }, page);
  return (
    <section className="sheet report-sheet request-results">
      <div className="section-head">
        <h2>{t('Service requests')}</h2>
        <small>{t('Newest first · fixed order across pages')}</small>
      </div>
      <QueryResult query={q}>
        {(r) => (
          <>
            {!r.items.length ? (
              <p role="status">{t('No matching records in the available data.')}</p>
            ) : (
              <Table
                key={cursors.length}
                caption="Select an identifier for details"
                columns={[
                  'Request identifier',
                  'Problem / detail',
                  'Borough',
                  'Agency',
                  'Created · wall time',
                  'Status',
                  'Closed · wall time',
                ].map((title) => ({ title }))}
                rows={r.items.map((row) => [
                  <button className="link-btn" onClick={() => select(row.request_id)}>
                    {row.external_request_id}
                  </button>,
                  <>
                    {categoryLabel(row.category_label)}
                    <small>{detailText(row)}</small>
                  </>,
                  t(text(row.administrative_area)),
                  t(text(row.agency_display_name ?? row.agency_code)),
                  t(wall(row.created_at)),
                  t(text(row.status)),
                  t(wall(row.closed_at)),
                ])}
              />
            )}
            <div className="pager">
              <button disabled={cursors.length === 1} onClick={() => set(cursors.slice(0, -1))}>
                <ChevronLeft size={15} />
                {t('Previous')}
              </button>
              <span role="status">
                {t('Page {page} · {count} shown', { page: cursors.length, count: r.items.length })}
              </span>
              <button
                disabled={!r.next_cursor}
                onClick={() => r.next_cursor && set([...cursors, r.next_cursor])}
              >
                {t('Next')}
                <ChevronRight size={15} />
              </button>
            </div>
          </>
        )}
      </QueryResult>
      {q.state.kind === 'error' && cursors.length > 1 && (
        <button onClick={() => set([''])}>{t('Restart from first page')}</button>
      )}
      {id && <Detail id={id} close={() => select('')} />}
    </section>
  );
}
export function SearchPage({ v, snapshot }: { v: Scope; snapshot: Snapshot }) {
  const p = apiParams(v, snapshot);
  return (
    <>
      <Filters
        key={JSON.stringify(v)}
        applied={v}
        snapshot={snapshot}
        search
        apply={(x) => {
          location.hash = href('detailed-search', x);
        }}
      />
      {p && (
        <>
          <p className="scope-note">{t('Applied')} · {cohortCaption(v)}</p>
          <Results key={JSON.stringify(p)} p={p} />
        </>
      )}
    </>
  );
}
