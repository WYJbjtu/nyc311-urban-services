import { format, useApi, type Params } from '../api/atlas';
import { areaDetail, type AreaDetail } from '../api/neighborhood';
import { categoryLabel, t } from '../i18n';
import { QueryResult } from './QueryResult';

function AreaFacts({ data, title }: { data: AreaDetail; title: boolean }) {
  return (
    <>
      {title && <h3>{data.name}</h3>}
      <strong className="card-total">
        {format(data.count)} <small>{t('requests')}</small>
      </strong>
      <p>{t('Leading problem')} · {data.leading_problem ? categoryLabel(data.leading_problem) : t('Not disclosed')}</p>
      <dl>
        <div>
          <dt>{t('Currently closed')}</dt>
          <dd>
            {data.closed_percent_band === null ? t('Not disclosed') : t('About {value}%', { value: data.closed_percent_band })}
          </dd>
        </div>
        <div>
          <dt title={t('Nonnegative recorded wall-clock time for eligible closed requests')}>
            {t('Median closure · wall hours')}
          </dt>
          <dd>{data.median_hours === null ? t('Not disclosed') : t('{hours} h', { hours: format(data.median_hours) })}</dd>
        </div>
      </dl>
      {data.availability === 'partial' && <p>{t('Partial coverage · observed records only.')}</p>}
    </>
  );
}
export function AreaSummary({ code, p, title = true }: { code: string; p: Params; title?: boolean }) {
  const q = useApi(`neighborhood/areas/${code}`, p, areaDetail);
  return <QueryResult query={q}>{(data) => <AreaFacts data={data} title={title} />}</QueryResult>;
}
