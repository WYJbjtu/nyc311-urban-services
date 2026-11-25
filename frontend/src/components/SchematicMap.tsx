import { useEffect, useMemo, useRef, useState } from 'react';
import { drawing, interior, placeLabel, type Area, type Atlas, type Box } from '../analysis/cartography';
import { landmarks } from '../analysis/landmarks';
import { boroughs } from '../analysis/scope';
const title = (f: Area) =>
  f.properties.district
    ? `District ${f.properties.district % 100}`
    : boroughs.find((b) => b.toUpperCase() === f.properties.borough)!;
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
  choose,
}: {
  geo: Atlas;
  borough: string;
  fill: (f: Area) => string;
  choose: (b: string, d: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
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
    const places = landmarks
      .filter((l) => (city ? l.city : l.views.includes(borough)))
      .map((l) => ({ ...l, point: project(l.at) }));
    const taken: Box[] = places.map(({ point: [x, y] }) => ({ x: x - 6, y: y - 6, w: 12, h: 12 }));
    const regions = areas.map((f) => {
      const xy = project(interior(f));
      const label = city ? title(f) : String(f.properties.district! % 100);
      const w = city ? label.length * 7.9 + 8 : 22;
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
          : placeLabel(...p.point, p.short.length * 6.4 + 5, 15, width, height, taken, false),
    }));
    return { regions, places: oriented, outline: outline ? path(outline) : null };
  }, [geo, city, borough, width, height]);
  return (
    <div className="atlas-plate">
      <header>
        <span className="plate-number">Plate {city ? '01' : '02'}</span>
        <strong>
          {city
            ? 'The five boroughs'
            : `${boroughs.find((b) => b.toUpperCase() === borough)} · community districts`}
        </strong>
        <span className="plate-north" aria-label="North up">
          ↑ N
        </span>
      </header>
      <div className="plate-field" ref={ref}>
        <svg
          className="schematic"
          viewBox={`0 0 ${width} ${height}`}
          role="group"
          aria-label={city ? 'Schematic map of NYC boroughs' : 'Schematic map of community districts'}
        >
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
                aria-label={`Explore ${name}`}
                onClick={activate}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    activate();
                  }
                }}
              >
                <title>{name}</title>
              </path>
            );
          })}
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
                <title>{name}</title>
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
        </svg>
      </div>
      <footer>
        <span>Schematic map · not for navigation</span>
        <span>NYC Planning boundaries</span>
      </footer>
    </div>
  );
}
