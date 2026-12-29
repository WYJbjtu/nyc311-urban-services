import { useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import { useStreetMap } from './useStreetMap';
import { interior, type Atlas, type Area } from '../analysis/cartography';
import { href, type Scope } from '../analysis/scope';
import { categoryLabel, t, useLanguage } from '../i18n';
import { format, groupRows, useApi, type Params, type Region } from '../api/atlas';
import { QueryResult } from './QueryResult';

function DistrictCard({ row, v, p, close }: { row: Region; v: Scope; p: Params; close: () => void }) {
  const scope = { ...v, district: String(row.district) };
  const q = useApi('atlas/groups/problems', { ...p, district: scope.district }, groupRows);
  const dismiss = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    // Leaflet also manages focus after marker activation. Hand it to the card last.
    const frame = requestAnimationFrame(() => dismiss.current?.focus({ preventScroll: true }));
    return () => cancelAnimationFrame(frame);
  }, [row.district]);
  useEffect(() => {
    const escape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        close();
      }
    };
    document.addEventListener('keydown', escape, true);
    return () => document.removeEventListener('keydown', escape, true);
  }, [close]);
  return (
    <section role="dialog" aria-label={t('District summary')} className="district-card">
      <div className="section-head">
        <small>{t('Reported area · district total')}</small>
        <button ref={dismiss} onClick={close} aria-label={t('Close district summary')}>
          ×
        </button>
      </div>
      <h3>
        {t(v.borough)} · {t('District {number}', { number: row.district! % 100 })}
      </h3>
      <strong className="card-total">
        {format(row.count)} <small>{t('requests')}</small>
      </strong>
      <QueryResult query={q}>
        {(rows) => (
          <p>
            {t('Top problem')} · <strong>{categoryLabel(rows[0]?.label)}</strong>
          </p>
        )}
      </QueryResult>
      <dl>
        <div>
          <dt>{t('Currently closed')}</dt>
          <dd>{row.closed_percent === null ? '—' : format(row.closed_percent) + '%'}</dd>
        </div>
        <div>
          <dt>{t('Median closure')}</dt>
          <dd>{row.hours === null ? '—' : t('{hours} h', { hours: format(row.hours) })}</dd>
        </div>
      </dl>
      <div className="card-actions">
        <a href={href('detailed-search', scope)}>{t('View requests')}</a>
        <a href={href('quick-analysis', scope)}>{t('Open in Quick Analysis')}</a>
      </div>
    </section>
  );
}
export function LocalMap({
  geo,
  v,
  p,
  rows,
  fill,
  choose,
}: {
  geo: Atlas;
  v: Scope;
  p: Params;
  rows?: Region[];
  fill: (f: Area) => string;
  choose: (b: string, d: string) => void;
}) {
  const language = useLanguage();
  const trigger = useRef<HTMLElement | null>(null);
  const [card, open] = useState<number | null>(null);
  const selected = geo.features.find(
    (f) => f.properties.borough === v.borough && String(f.properties.district) === v.district,
  )!;
  const { ref, map, tileError } = useStreetMap(selected);
  // Rebuild overlays only; changing a measure or opening a card must not reset pan/zoom.
  useEffect(() => {
    const m = map.current;
    if (!m) return;
    const g = L.layerGroup().addTo(m);
    for (const f of geo.features) {
      const { borough, district } = f.properties;
      if (borough !== v.borough || district === null) continue;
      const active = String(district) === v.district,
        name = t('District {number}', { number: district % 100 });
      const poly = L.geoJSON(f, {
        style: {
          color: active ? '#244c42' : '#84968d',
          weight: active ? 2.6 : 1,
          fillColor: fill(f),
          fillOpacity: active ? 0.18 : 0.1,
        },
      }).addTo(g);
      poly.bindTooltip(name, { sticky: true });
      poly.on('click', () => choose(borough, String(district)));
      const row = rows?.find((r) => r.district === district);
      if (!row) continue;
      const [lng, lat] = interior(f);
      const badge = document.createElement('span');
      badge.textContent = format(row.count);
      const title = t('{name}: {count} requests', { name, count: format(row.count) });
      const marker = L.marker([lat, lng], {
        keyboard: true,
        title,
        zIndexOffset: active ? 500 : 0,
        icon: L.divIcon({
          className: 'district-count' + (active ? ' current' : ''),
          html: badge,
          iconSize: [60, 30],
          iconAnchor: [30, 15],
        }),
      }).addTo(g);
      marker
        .getElement()
        ?.setAttribute('aria-label', `${title}. ${t('Open district summary')}`);
      const activate = () => {
        trigger.current = marker.getElement() ?? null;
        open(district);
      };
      marker.on('click', activate);
      // A divIcon has button semantics but is not a native button.
      marker.getElement()?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          e.stopPropagation();
          activate();
        }
      });
    }
    return () => {
      g.remove();
    };
  }, [geo, selected, v.borough, v.district, fill, choose, rows, language]);
  // Unmapped board groups also carry null. Null card means closed, not an unmapped area.
  const row = card === null ? undefined : rows?.find((r) => r.district === card);
  return (
    <>
      <div className="local-sheet">
        <header>
          <span className="plate-number">{t('Plate 03')}</span>
          <strong>{t('Street context')}</strong>
          <small>{t('District totals')}</small>
        </header>
        <div className="local-field">
          <div ref={ref} className="atlas-map" aria-label={t('Street map with district summary markers')} />
          {row && (
            <DistrictCard
              row={row}
              v={v}
              p={p}
              close={() => {
                open(null);
                trigger.current?.focus({ preventScroll: true });
              }}
            />
          )}
        </div>
      </div>
      <small className="map-key">
        {t('Numbered labels are whole reported districts, not incident clusters. Select a number for its summary.')}
      </small>
      {tileError && (
        <small role="status">
          {t('Some street tiles are unavailable. District boundaries are independent of street tiles.')}
        </small>
      )}
    </>
  );
}
