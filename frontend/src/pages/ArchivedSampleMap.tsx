// Retained for local reproduction of the earlier schematic. Not imported by the product.
import { useMemo, useState } from 'react';
import { drawing } from '../analysis/cartography';
import { publicName, t } from '../i18n';
import { format } from '../api/atlas';
import { transitLink, type CompareRequest, type CompareResults } from '../api/transit';
import { useQuery } from '../api/useQuery';
import { shapes } from '../components/AtlasMap';
import { SelectField } from '../components/Filters';
import { QueryResult } from '../components/QueryResult';

const minutes = (value: number | null) => value == null ? '—' : format(value);
export function SampleMap({ data, body, assistant = false }: { data: CompareResults; body: CompareRequest; assistant?: boolean }) {
  const [selection, select] = useState(0);
  const { destination, rows } = data;
  const query = useQuery(shapes);
  const geo = query.state.kind === 'ready' ? query.state.data : null;
  const plate = useMemo(() => {
    if (!geo) return null;
    const areas = geo.features.filter(f => f.properties.district === null);
    const { path, project } = drawing(areas, 450, 350);
    return { paths: areas.map(path), project };
  }, [geo]);
  if (!plate) return <QueryResult query={query}>{() => null}</QueryResult>;
  const { preference, modes, max_transfers, walk_m, typical } = body;
  const [x, y] = plate.project([destination.lon, destination.lat]);
  const visible = x >= 5 && y >= 5 && x <= 445 && y <= 345;
  const row = rows[selection];
  return <figure className="transit-samples">
    <svg viewBox="0 0 450 350" role="img" aria-label={t(assistant ? 'Candidate anchors on a schematic NYC map.' : 'Reachable public starting points on a schematic NYC map. Select an area in the adjacent list.')}>
      {plate.paths.map((d, i) => <path key={i} d={d} fillRule="evenodd" fill="var(--surface)" stroke="var(--control-rule)" />)}
      {rows.map((r, i) => {
        const [cx, cy] = plate.project([r.origin.lon, r.origin.lat]);
        return <circle key={i} cx={cx} cy={cy} r={4} stroke={r.within ? 'var(--surface)' : 'var(--muted)'} fill={r.within ? 'var(--accent-text)' : 'var(--surface)'}
          onClick={() => select(i)}><title>{publicName(r.area)} · {minutes(r.median)} {t('min')}</title></circle>;
      })}
      <circle transform={`translate(${plate.project([row.origin.lon, row.origin.lat])})`} r={8} fill="none" stroke="var(--ink)" strokeWidth={2} pointerEvents="none" />
      {visible && <path d={`M${x} ${y - 6}l6 6-6 6-6-6Z`} stroke="white" fill="#9e502e" pointerEvents="none" />}
    </svg>
    <figcaption>
      <p>● {t('Meets limit at all three departures')} · {rows.some(r => !r.within) && <>○ {t('Outside limit or incomplete')} · </>}{visible ? `◆ ${t('Destination')}` : t('Destination outside view')}</p>
      <SelectField name={t(assistant ? 'Candidate area' : 'Reachable area')} value={String(selection)} onChange={s => select(Number(s))}>
        {rows.map((r, i) => <option value={i} key={i}>{publicName(r.area)}</option>)}
      </SelectField>
      <p>{publicName(row.origin.name)} → {publicName(destination.name)}</p>
      <p><strong>{t('{n} min median', { n: minutes(row.median) })}</strong> · {minutes(row.min)}–{minutes(row.max)} {t('min')}</p>
      {row.samples[0] != null && <a href={transitLink({ origin: row.origin.id, destination: destination.id, date: data.date, time: data.time,
        preference, modes, max_transfers, walk_m, typical })} target={assistant ? '_blank' : undefined} rel="noreferrer">{t('Plan {time} departure', { time: data.time })} →</a>}
      <small>{t('Schematic points only. Unmarked areas were not necessarily tested. No travel-time boundary is inferred.')}</small>
    </figcaption>
  </figure>;
}
function Reachability({ data, body }: { data: CompareResults; body: CompareRequest }) {
  const [show, toggle] = useState(false);
  return <details className="transit-options" onToggle={e => toggle(e.currentTarget.open)}>
    <summary>{t('Map reachable starting points')}</summary>
    {show && <SampleMap {...{ data, body }} />}
  </details>;
}
