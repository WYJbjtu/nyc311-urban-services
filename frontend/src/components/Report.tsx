import { useState, type ReactNode } from 'react';
import { Download } from 'lucide-react';
import { format, type Stats } from '../api/atlas';
import { t } from '../i18n';
export interface Column {
  title: string;
  num?: boolean;
}
export function Table({
  columns,
  rows,
  caption,
  orderBy,
}: {
  columns: Column[];
  rows: ReactNode[][];
  caption: string;
  orderBy?: (r: number, c: number) => string | number | null;
}) {
  const [sort, setSort] = useState<{ col: number; asc: boolean } | null>(null);
  const indices = rows.map((_, i) => i);
  if (sort && orderBy)
    indices.sort((i, j) => {
      const a = orderBy(i, sort.col),
        b = orderBy(j, sort.col);
      if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1;
      return (
        (sort.asc ? 1 : -1) *
        (typeof a === 'number' && typeof b === 'number'
          ? a - b
          : String(a).localeCompare(String(b), 'en'))
      );
    });
  return (
    <div className="table-scroll" role="region" aria-label={t(caption)} tabIndex={0}>
      <table className="data-table">
        <caption className="sr-only">{t(caption)}</caption>
        <thead>
          <tr>
            {columns.map((c, i) => (
              <th
                key={i}
                scope="col"
                className={c.num ? 'number' : ''}
                aria-sort={
                  orderBy && sort?.col === i ? (sort.asc ? 'ascending' : 'descending') : undefined
                }
              >
                {orderBy ? (
                  <button
                    className="sort-heading"
                    onClick={() => setSort({ col: i, asc: sort?.col === i ? !sort.asc : !c.num })}
                  >
                    {t(c.title)}{' '}
                    <span aria-hidden="true">{sort?.col === i ? (sort.asc ? '↑' : '↓') : '↕'}</span>
                  </button>
                ) : (
                  t(c.title)
                )}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {indices.map((i) => (
            <tr key={i}>
              {rows[i].map((cell, j) => (
                <td key={j} data-column={columns[j] && t(columns[j].title)} className={columns[j]?.num ? 'number' : ''}>
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function Export({
  name,
  headers,
  rows,
}: {
  name: string;
  headers: string[];
  rows: (string | number | null)[][];
}) {
  function download() {
    const esc = (v: string | number | null) => {
      const s = v === null ? '' : String(v);
      return (
        '"' +
        ((typeof v === 'string' && /^[=+@\-\t\r]/.test(s) ? "'" : '') + s).replaceAll('"', '""') +
        '"'
      );
    };
    const url = URL.createObjectURL(
      new Blob(['\uFEFF' + [headers, ...rows].map((r) => r.map(esc).join(',')).join('\r\n')], {
        type: 'text/csv;charset=utf-8',
      }),
    );
    const a = document.createElement('a');
    a.href = url;
    a.download = `cityquery-${name}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return (
    <button className="link-btn" onClick={download}>
      <Download size={15} />
      {t('Export CSV')}
    </button>
  );
}
export function Bars({
  rows,
  unit = 'requests',
  limit = 12,
}: {
  rows: { name: string; value: number }[];
  unit?: string;
  limit?: number;
}) {
  const max = Math.max(...rows.map((r) => r.value), 1);
  return (
    <figure className="bars">
      <figcaption>
        {rows.length > limit && <>{t('First {limit} of {count} groups', { limit, count: rows.length })} · </>}
        {t(unit)}
      </figcaption>
      {rows.slice(0, limit).map((r, i) => (
        <div className="bar-row" key={i}>
          <span>{r.name}</span>
          <div className="track">
            <i style={{ width: `${(r.value / max) * 100}%` }} />
          </div>
          <strong>{format(r.value)}</strong>
        </div>
      ))}
    </figure>
  );
}
export function MetricStrip({ v }: { v: Stats }) {
  return (
    <dl className="metric-strip">
      <div>
        <dt>{t('Matching requests')}</dt>
        <dd>{format(v.count)}</dd>
      </div>
      <div>
        <dt>{t('Currently closed')}</dt>
        <dd>{v.closed_percent === null ? '—' : format(v.closed_percent) + '%'}</dd>
      </div>
      <div>
        <dt>{t('Median closure')}</dt>
        <dd>{v.hours === null ? '—' : t('{hours} h', { hours: format(v.hours) })}</dd>
      </div>
    </dl>
  );
}
export function Definition({ v }: { v: Stats }) {
  return (
    <details className="definition">
      <summary>{t('How closure is measured')}</summary>
      <p>
        {t('Recorded wall-clock hours, not exact elapsed time. Median among {count} currently closed requests with a nonnegative interval.', { count: format(v.eligible) })}{' '}
        {t('Of {closed} closed, {missing} have no close date and {negative} have a reversed interval.', {
          closed: format(v.closed), missing: format(v.missing_close), negative: format(v.negative),
        })}{' '}
        {t('{other} are not currently Closed. {long} eligible intervals exceed a year.', {
          other: format(v.other_status), long: format(v.over_year),
        })}
      </p>
    </details>
  );
}
