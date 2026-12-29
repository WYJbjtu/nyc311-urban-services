import { useEffect, useState } from 'react';
import L from 'leaflet';
import { t, useLanguage } from '../i18n';
import { scaleFor, mapInk } from '../analysis/palettes';
import { format, object, useApi } from '../api/atlas';
import { boundariesRead, type Boundary } from '../api/neighborhood';
import { QueryResult } from './QueryResult';
import { SelectField } from './Filters';

interface Tract extends Omit<Boundary, 'name'> { value: number | null; moe: number | null }
function decode(raw: unknown) {
  boundariesRead(raw);
  const result = object<{ cdta: string; metric: string; items: Tract[]; unmapped: string[] }>(raw);
  if (!Array.isArray(result.unmapped) || !result.unmapped.every(id => /^\d{11}$/.test(id)) ||
    result.items.length > 256 || result.items.some(t => !/^\d{11}$/.test(t.code) ||
    [t.value, t.moe].some(v => v !== null && (!Number.isFinite(v) || v < 0)))) throw Error();
  return result;
}
const tractLabel = (code: string) => t('Tract {tract} · {county}', { tract: Number(code.slice(5)) / 100, county: code.slice(0, 5) });
const tractValue = (value: number | null) => value == null ? t('Unavailable') : format(value);

/** Only requested for a selected five-year CDTA, never in a request cohort. */
export function CensusTracts({ map, cdta, metric }: { map: L.Map; cdta: string; metric: string }) {
  const language = useLanguage();
  const q = useApi('research/map/tracts', { cdta, metric }, decode);
  const [code, select] = useState('');
  const items = q.state.kind === 'ready' && q.state.data.cdta === cdta && q.state.data.metric === metric ? q.state.data.items : undefined;
  const selected = items?.find(t => t.code === code);
  const scale = scaleFor('tract_' + metric, []);
  useEffect(() => {
    if (!items) return;
    const layer = L.layerGroup().addTo(map);
    const ink = scaleFor('tract_' + metric, []);
    for (const t of items) {
      const active = selected === t;
      const label = `${tractLabel(t.code)} · ${tractValue(t.value)}`;
      L.geoJSON(t.geometry, { pane: 'analysis', style: { color: active ? mapInk.selected : '#50698a',
        weight: active ? 2.8 : .85, fillColor: ink.color(t.value), fillOpacity: active ? .57 : .32 } })
        .bindTooltip(label).on('click', () => select(t.code)).addTo(layer);
    }
    return () => { layer.remove(); };
  }, [items, map, metric, selected, language]);
  return <QueryResult query={q}>{result => items && <div className="atlas-local-index">
    <SelectField name={t('ACS 2020–2024 · {cdta} tracts', { cdta })} value={selected?.code ?? ''} onChange={code => {
      select(code);
      const t = items.find(t => t.code === code);
      if (t) map.panTo([t.anchor[1], t.anchor[0]]);
    }}>
      <option value="">{t('Select a census tract')}</option>
      {items.map(t => <option key={t.code} value={t.code}>{tractLabel(t.code)} · {tractValue(t.value)}</option>)}
    </SelectField>
    {selected && <p>GEOID {selected.code} · {selected.value == null ? t('No estimate') : format(selected.value)}
      {selected.moe != null && ` ±${format(selected.moe)} (${t('90% MOE')})`}</p>}
    <div className="atlas-legend"><strong>{t('Tract estimates')} · {t(metric === 'units' ? 'housing units' : 'people')}</strong>
      <span><i style={{ background: mapInk.zero }} />0</span>
      {scale.colors.map((c, i) => <span key={c}><i style={{ background: c }} />{!i ? `< ${format(scale.stops[0])}` :
        i === scale.stops.length ? `${format(scale.stops[i-1])}+` : `${format(scale.stops[i-1])}–<${format(scale.stops[i])}`}</span>)}
      {items.some(t => t.value == null) && <span><i style={{ background: mapInk.missing }} />{t('Unavailable')}</span>}
    </div>
    <small>{t('Fixed citywide bands. The side comparison remains at CDTA level.')}
      {!!result.unmapped.length && <> {t('No shoreline outline for {tracts}; included in the CDTA estimate only.', { tracts: result.unmapped.join(', ') })}</>}</small>
  </div>}</QueryResult>;
}
