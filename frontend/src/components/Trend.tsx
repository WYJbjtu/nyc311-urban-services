import { useEffect, useRef, useState } from 'react';
import { buckets, preferredGrain, spanDays, type Bucket, type Grain } from '../analysis/timeSeries';
import type { Scope } from '../analysis/scope';
import type { Snapshot } from '../api/snapshot';
import { groupRows, format, useApi, type Params } from '../api/atlas';
import { QueryResult } from './QueryResult';
import { locale, t } from '../i18n';
const shortDate = (s: string) =>
  new Intl.DateTimeFormat(locale(), { month: 'short', day: 'numeric', timeZone: 'UTC' }).format(
    new Date(s + 'T00:00:00Z'),
  );
const tick = (n: number) =>
  new Intl.NumberFormat(locale(), { notation: 'compact', maximumFractionDigits: 1 }).format(n);
export function LineChart({
  series,
  grain,
  label,
  compact = false,
}: {
  series: Bucket[];
  grain: Grain;
  label: string;
  compact?: boolean;
}) {
  const box = useRef<HTMLElement>(null);
  const [w, size] = useState(400),
    [selected, choose] = useState<number | null>(null);
  useEffect(() => {
    if (!box.current) return;
    const el = box.current;
    const ro = new ResizeObserver(() => size(Math.max(150, el.clientWidth)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  if (!series.length) return <p>{t('No dated buckets.')}</p>;
  const h = compact ? 96 : 146,
    left = 40,
    right = w - 16,
    top = 9,
    bottom = h - 20,
    idx = Math.min(selected ?? series.length - 1, series.length - 1);
  const max = Math.max(1, ...series.map((b) => b.count ?? 0)),
    x = (i: number) =>
      series.length === 1 ? (left + right) / 2 : left + ((right - left) * i) / (series.length - 1),
    y = (n: number) => bottom - ((bottom - top) * n) / max;
  const tickCount = Math.min(series.length, Math.max(2, Math.min(8, Math.floor((right - left) / 85))));
  const ticks = Array.from({ length: tickCount }, (_, i) =>
    Math.round((i * (series.length - 1)) / Math.max(1, tickCount - 1)),
  );
  let prev = false;
  const path = series
    .map((b, i) => {
      if (b.count === null) {
        prev = false;
        return '';
      }
      const op = prev ? 'L' : 'M';
      prev = true;
      return `${op}${x(i)},${y(b.count)}`;
    })
    .join(' ');
  const b = series[idx];
  const period =
    b.from === b.through ? shortDate(b.from) : `${shortDate(b.from)} – ${shortDate(b.through)}`;
  const value = b.count === null ? t('unavailable') : t('{count} requests', { count: format(b.count) });
  const readout = `${period} · ${value}${b.partial ? ` · ${t('partial')}` : ''}`;
  return (
    <figure ref={box} className="time-line" aria-label={t(label)}>
      <figcaption>
        <span>
          {t(grain === 'weekly' ? 'Weekly requests · Monday start'
            : grain === 'monthly' ? 'Calendar month requests' : 'Daily requests')}
        </span>
        <strong>{readout}</strong>
      </figcaption>
      <svg
        viewBox={`0 0 ${w} ${h}`}
        role="slider"
        tabIndex={0}
        aria-label={t('{label}: inspect period', { label: t(label) })}
        aria-valuemin={1}
        aria-valuemax={series.length}
        aria-valuenow={idx + 1}
        aria-valuetext={readout}
        onKeyDown={(e) => {
          const n = (
            { ArrowLeft: idx - 1, ArrowRight: idx + 1, Home: 0, End: series.length - 1 } as Record<
              string,
              number
            >
          )[e.key];
          if (n !== undefined) {
            e.preventDefault();
            choose(Math.min(series.length - 1, Math.max(0, n)));
          }
        }}
        onPointerMove={(e) => {
          const bounds = e.currentTarget.getBoundingClientRect();
          choose(
            Math.max(
              0,
              Math.min(
                series.length - 1,
                Math.round(
                  ((((e.clientX - bounds.left) * w) / bounds.width - left) / (right - left)) *
                    (series.length - 1),
                ),
              ),
            ),
          );
        }}
      >
        {[...new Set([max, Math.round(max / 2), 0])].map((n) => (
          <g key={n}>
            <line className="line-rule" x1={left} x2={right} y1={y(n)} y2={y(n)} />
            <text x={left - 6} y={y(n) + 3} textAnchor="end">
              {tick(n)}
            </text>
          </g>
        ))}
        <path className="series-path" d={path} />
        {series.map((b, i) =>
          b.count !== null &&
          (b.partial ||
            series.length <= 32 ||
            i === idx ||
            series[i - 1]?.count === null ||
            series[i + 1]?.count === null) ? (
            <circle
              key={b.start}
              className={b.partial ? 'partial-dot' : 'line-dot'}
              cx={x(i)}
              cy={y(b.count)}
              r={i === idx ? 4 : 2.4}
            />
          ) : null,
        )}
        {ticks.map((i) => (
          <text
            key={i}
            x={x(i)}
            y={h - 3}
            textAnchor={
              series.length === 1
                ? 'middle'
                : i === 0
                  ? 'start'
                  : i === series.length - 1
                    ? 'end'
                    : 'middle'
            }
          >
            {grain === 'monthly'
              ? new Intl.DateTimeFormat(locale(), {
                  month: 'short',
                  year: '2-digit',
                  timeZone: 'UTC',
                }).format(new Date(series[i].start + 'T00:00:00Z'))
              : shortDate(series[i].from)}
          </text>
        ))}
      </svg>
      {series.some((r) => r.partial) && <small>{t('Open dot: partial period. Gaps: unavailable.')}</small>}
    </figure>
  );
}
export function TrendSnapshot({
  p,
  v,
  snapshot,
  panel = false,
}: {
  p: Params;
  v: Scope;
  snapshot: Snapshot;
  panel?: boolean;
}) {
  const [selected, set] = useState<'daily' | 'weekly'>(preferredGrain(v));
  const grain = panel ? preferredGrain(v) : selected;
  const q = useApi(`atlas/groups/${grain}`, p, groupRows);
  const title = t(panel ? 'Recent trend' : 'Trend snapshot');
  return (
    <section className={'trend-snapshot ' + (panel ? 'panel-trend' : 'wide-trend')} aria-label={title}>
      <div className="section-head">
        <h3>{title}</h3>
        {!panel && (
          <div className="toggle" role="group" aria-label={t('Trend interval')}>
            {(['daily', 'weekly'] as const).map((k) => (
              <button
                key={k}
                aria-pressed={grain === k}
                disabled={k === 'weekly' && spanDays(v) < 7}
                onClick={() => set(k)}
              >
                {t(k === 'daily' ? 'Daily' : 'Weekly')}
              </button>
            ))}
          </div>
        )}
      </div>
      <QueryResult query={q}>
        {(rows) => (
          <LineChart
            series={buckets(rows, grain, v, snapshot)}
            label={title}
            grain={grain}
            compact={panel}
          />
        )}
      </QueryResult>
    </section>
  );
}
