import { useState } from 'react';
import { object, useApi } from '../api/atlas';
import { periodText } from '../analysis/research';
import { t, usd } from '../i18n';
import { QueryResult } from '../components/QueryResult';
import { Table } from '../components/Report';

interface Standard {
  revision: string; year: number; effective: string; end: string; release: string; rents: number[];
}
interface Standards { edition: string; proxy: boolean; items: Standard[] }
function decode(value: unknown) {
  const data = object<Standards>(value);
  if (typeof data.proxy !== 'boolean' || typeof data.edition !== 'string' || !Array.isArray(data.items) ||
    data.items.some(r => !Number.isInteger(r.year) || typeof r.revision !== 'string' ||
      !Array.isArray(r.rents) || r.rents.length !== 5 || r.rents.some(v => !Number.isFinite(v) || v < 0)))
    throw Error('Invalid HUD standard');
  return data;
}

function Series({ zip }: { zip: string }) {
  const query = useApi('research/hud', { postal_code: zip }, decode);
  return <QueryResult query={query}>{data => <>
    <h2>{zip ? t('ZIP {zip} · Small Area FMR', { zip }) : t('New York, NY · HUD Metro FMR Area')}</h2>
    {data.proxy && <p>{t('NYC association is based on ZCTA overlap only, not USPS delivery coverage.')}</p>}
    {data.items.length ? <><p className="muted">{t('Gross rent standards · USD per month')}</p><Table caption={t('HUD gross rent standards · USD per month')}
      columns={['Period', 'Effective dates', 'Studio', '1 bed', '2 beds', '3 beds', '4 beds'].map((title, i) => ({ title: t(title), num: i > 1 }))}
      rows={data.items.map(r => [r.revision, periodText(`${r.effective}/${r.end}`), ...r.rents.map(v => usd(v))])} /></> :
      <p role="status">{t('No verified standard for this ZIP. Try another ZIP or select the metro area.')}</p>}
    <details className="research-source"><summary>{t('HUD PD&R · Source & editions')}</summary>{t('Edition {id}', { id: data.edition })}
      {data.items.map(r => <p key={r.year}>{t('FY{year} published {date}.', { year: r.year, date: periodText(r.release) })}</p>)}
      <p>{t('Only verified periods are shown. A metro standard cannot fill a missing ZIP or fiscal year.')}</p>
    </details>
  </>}</QueryResult>;
}

export function HudStandards({ initialZip = '' }: { initialZip?: string }) {
  const [scope, select] = useState(initialZip ? 'zip' : 'metro');
  const [zip, enter] = useState(initialZip);
  return <>
    <div className="research-controls">
      <label>{t('Area type')}<select value={scope} onChange={e => select(e.target.value)}>
        <option value="metro">{t('Metro area · FMR')}</option><option value="zip">{t('ZIP · SAFMR')}</option>
      </select></label>
      {scope === 'zip' && <label>{t('Five-digit ZIP')}<input value={zip} inputMode="numeric" maxLength={5}
        placeholder={t('e.g. 11201')} onChange={e => enter(e.target.value)} /></label>}
    </div>
    <section className="sheet report-sheet research-hud">
      {scope === 'metro' || /^\d{5}$/.test(zip) ? <Series zip={scope === 'zip' ? zip : ''} /> :
        <p role="status">{t('Enter a five-digit ZIP to see available fiscal years.')}</p>}
    </section>
  </>;
}
