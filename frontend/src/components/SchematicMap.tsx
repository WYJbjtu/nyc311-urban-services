import { useEffect, useMemo, useRef, useState } from 'react';
import { t, useLanguage } from '../i18n';
import { researchText } from '../analysis/research';
import { drawing, interior, placeLabel, type Area, type Atlas, type Box } from '../analysis/cartography';
import { landmarks } from '../analysis/landmarks';
import { boroughs } from '../analysis/scope';
import { mapInk } from '../analysis/palettes';
const title = (f: Area) =>
  f.properties.native ? researchText(f.properties.name || f.properties.native) : f.properties.district
    ? t('District {number}', { number: f.properties.district % 100 })
    : t(boroughs.find((b) => b.toUpperCase() === f.properties.borough)!);
const symbols = {
  park: 'M-6,4l4,-7 4,7z M-2,4v3 M0,1l3,-6 4,8H2 M4,3v3',
  building: 'M-7,-2l7,-4 7,4z M-6,5H6 M-4,-1v5 M0,-1v5 M4,-1v5 M-7,7H7',
  bridge: 'M-8,3H8 M-4,-5v11 M4,-5v11 M-8,2l4,-6q4,8 8,0l4,6',
  monument: 'M-5,6H5 M-4,4h8 M-2,3l2,-6 2,6z M0,-2l-3,-4 -1,-3 M-4,-10v2',
};
export function SchematicMap({
  geo,
  borough,
  fill,
  choose, hover, highlight, describe, points, selectPoint,
}: {
  geo: Atlas;
  borough: string;
  fill: (f: Area) => string;
  choose: (b: string, d: string) => void;
  hover?: (code: string) => void;
  highlight?: string;
  describe?: (f: Area) => string;
  points?: { code: string; label: string; lon: number; lat: number; fill: string; selected: boolean }[];
  selectPoint?: (code: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const language = useLanguage();
  const [[width, height], size] = useState([620, 410]);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() =>
      size([Math.max(160, el.clientWidth), Math.max(160, el.clientHeight)]),
    );
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const city = !borough;
  const plate = useMemo(() => {
    const areas = geo.features.filter((f) =>
      city
        ? f.properties.district === null
        : f.properties.borough === borough && f.properties.district !== null,
    );
    const outline = geo.features.find(
      (f) => f.properties.borough === borough && f.properties.district === null,
    );
    const { project, path } = drawing(outline ? [outline, ...areas] : areas, width, height);
    // Keep the selected weather station at its true position. Colliding sites are still
    // individually selectable in the station index, never jittered or averaged.
    const pins: { p: NonNullable<typeof points>[number]; x: number; y: number }[] = [];
    for (const p of [...(points ?? [])].sort((a,b) => Number(b.selected) - Number(a.selected))) {
      const [x, y] = project([p.lon, p.lat]);
      if (x < 9 || x > width - 9 || y < 9 || y > height - 9 || pins.some(a => Math.hypot(a.x - x, a.y - y) < 17)) continue;
      pins.push({ p, x, y });
    }
    const places = landmarks
      .filter((l) => city ? l.city : l.views.includes(borough))
      .map((l) => ({ ...l, short: t(l.short), point: project(l.at) }))
      .filter(l => !pins.some(a => Math.hypot(a.x - l.point[0], a.y - l.point[1]) < 20));
    const taken: Box[] = pins.map(({ x, y }) => ({ x: x - 10, y: y - 10, w: 20, h: 20 }));
    taken.push(...places.map(({ point: [x, y] }) => ({ x: x - 6, y: y - 6, w: 12, h: 12 })));
    const regions = areas.map((f) => {
      const xy = project(interior(f));
      const label = city ? title(f) : f.properties.native ?? String(f.properties.district! % 100);
      const w = city ? label.length * (language === 'zh-CN' ? 17 : 8.8) + 8 : f.properties.native ? 42 : 22;
      return {
        f,
        path: path(f),
        name: title(f),
        label,
        box: placeLabel(...xy, w, city ? 20 : 17, width, height, taken, true),
      };
    });
    const oriented = places.map((p, i) => ({
      ...p,
      box:
        width < 450 && i % 2 === 1
          ? null
          : placeLabel(...p.point, p.short.length * (language === 'zh-CN' ? 12 : 6.4) + 5, 15, width, height, taken, false),
    }));
    return { regions, places: oriented, outline: outline ? path(outline) : null, pins };
  }, [geo, city, borough, width, height, points, language]);
  const cdta = !!plate.regions[0]?.f.properties.native;
  const geography = cdta ? t('CDTAs') : t('community districts');
  const code = (f: Area) => f.properties.native ?? String(f.properties.district ?? f.properties.borough);
  const active = plate.regions.find(r => code(r.f) === highlight);
  return (
    <div className="atlas-plate">
      <header>
        <span className="plate-number">{t('Plate')} {city ? '01' : '02'}</span>
        <strong>
          {city
            ? t('The five boroughs')
            : `${t(boroughs.find((b) => b.toUpperCase() === borough)!)} · ${geography}`}
        </strong>
        <span className="plate-north" aria-label={t('North up')}>
          {t('↑ N')}
        </span>
      </header>
      <div className="plate-field" ref={ref}>
        <svg
          className="schematic"
          viewBox={`0 0 ${width} ${height}`}
          role="group"
          aria-label={city ? t('Schematic map of NYC boroughs') : t('Schematic map of {geography}', { geography })}
        >
          <defs>
            <pattern id="reference" patternUnits="userSpaceOnUse" width="7" height="7">
              <rect width="7" height="7" fill={mapInk.reference} />
              <path d="M0,7 L7,0" stroke="#cad4cf" strokeWidth="1.3" />
            </pattern>
          </defs>
          {plate.outline && <path className="plate-outline" d={plate.outline} fillRule="evenodd" />}
          {plate.regions.map(({ f, path, name }) => {
            const activate = () => choose(f.properties.borough, String(f.properties.district ?? ''));
            return (
              <path
                className="plate-region"
                key={name}
                d={path}
                fill={fill(f)}
                fillRule="evenodd"
                role="button"
                tabIndex={0}
                aria-label={t('Explore {name}', { name })}
                aria-description={describe?.(f)}
                onPointerEnter={() => hover?.(code(f))}
                onPointerLeave={() => hover?.('')}
                onFocus={() => hover?.(code(f))}
                onBlur={() => hover?.('')}
                onClick={activate}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    activate();
                  }
                }}
              >
                <title>{describe?.(f) || name}</title>
              </path>
            );
          })}
          {active && <path className="plate-halo" d={active.path} fill="none" stroke={mapInk.selected} strokeWidth={2.25} pointerEvents="none" />}
          <g className="plate-ink" aria-hidden="true">
            {plate.regions.map(
              ({ name, label, box }) =>
                box && (
                  <text
                    key={name}
                    className={city ? 'borough-type' : 'district-type'}
                    x={box.x + box.w / 2}
                    y={box.y + box.h / 2}
                    dominantBaseline="central"
                    textAnchor="middle"
                  >
                    {label}
                  </text>
                ),
            )}
            {plate.places.map(({ name, symbol, short, point: [x, y], box }) => (
              <g key={name} className="landmark">
                <title>{t(name)}</title>
                <path d={symbols[symbol]} transform={`translate(${x} ${y})`} />
                {box && (
                  <text
                    x={box.x + box.w <= x ? box.x + box.w - 2 : box.x + 2}
                    textAnchor={box.x + box.w <= x ? 'end' : 'start'}
                    y={box.y + box.h / 2}
                    dominantBaseline="central"
                  >
                    {short}
                  </text>
                )}
              </g>
            ))}
          </g>
          {plate.pins.map(({ p, x, y }) => {
            return <circle key={p.code} className="station-point" cx={x} cy={y} r={p.selected ? 8 : 5}
              role="button" aria-label={p.label} aria-pressed={p.selected} tabIndex={0} fill={p.fill}
              stroke={p.selected ? mapInk.selected : '#fff'} strokeWidth={2}
              onClick={() => selectPoint?.(p.code)} onKeyDown={e => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectPoint?.(p.code); }
              }}><title>{p.label}</title></circle>;
          })}
        </svg>
      </div>
      <footer>
        <span>{t('Schematic map · not for navigation')}</span>
        <span>{t('NYC Planning boundaries')}</span>
      </footer>
    </div>
  );
}
