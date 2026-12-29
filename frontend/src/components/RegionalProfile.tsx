import { buckets } from '../analysis/timeSeries';
import type { Scope } from '../analysis/scope';
import { profile, text, useApi, type Params } from '../api/atlas';
import type { Snapshot } from '../api/snapshot';
import { categoryLabel, t } from '../i18n';
import { QueryResult } from './QueryResult';
import { Bars } from './Report';
import { LineChart } from './Trend';

export function Profile({ p, v, snapshot }: { p: Params; v: Scope; snapshot: Snapshot }) {
  const q = useApi('atlas/profile', p, profile);
  return (
    <QueryResult query={q}>
      {(r) => (
        <>
          {(['problems', 'agencies', 'trends'] as const).map((k, i) => (
            <section key={k}>
              <h3>{t(['Most reported problems', 'Responsible agencies', 'Monthly request volume'][i])}</h3>
              {k === 'trends' ? (
                <LineChart
                  label="Monthly request volume"
                  grain="monthly"
                  compact
                  series={buckets(r.trends, 'monthly', v, snapshot)}
                />
              ) : r[k].length ? (
                <Bars
                  limit={3}
                  unit="requests"
                  rows={r[k].map((g) => ({
                    name: k === 'problems' ? categoryLabel(g.label) : t(text(g.secondary ?? g.label)),
                    value: g.count,
                  }))}
                />
              ) : (
                <p>{t('No matching records.')}</p>
              )}
            </section>
          ))}
        </>
      )}
    </QueryResult>
  );
}
