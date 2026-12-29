import type { CommuteRow } from '../api/transit';
import { numberLabel, t } from '../i18n';
import { ServiceContext, type Service } from './JourneyContext';
import './transit-intel.css';

type Sample = CommuteRow & { boardings?: Service[]; sample_walk_min?: (number | null)[]; sample_wait_min?: (number | null)[] };
const minutes = (values: (number | null)[]) => values.map(value => value == null ? '—' : numberLabel(value, 1)).join(' / ');
export function CommuteContext({ rows }: { rows: Sample[] }) {
  const unique = new Map<string, Service>();
  for (const row of rows) for (const item of row.boardings ?? []) unique.set([item.station, item.mode, item.route].join('|'), item);
  return <div className="intel-commutes">
    <div>{rows.map(row => <section key={row.origin.id}>
      <h4>{row.area}</h4><p>{row.routes.join(' · ')}</p>
      <p>{t('Median: {time} min · up to {changes} transfers', { time: row.median == null ? '—' : numberLabel(row.median, 1), changes: row.transfers })}</p>
      {row.sample_walk_min && <small>{t('Walk · min')} {minutes(row.sample_walk_min)}</small>}
      {row.sample_wait_min && <small>{t('Wait · min')} {minutes(row.sample_wait_min)}</small>}
    </section>)}</div>
    <ServiceContext services={[...unique.values()]} />
  </div>;
}
