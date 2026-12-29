import { useFormatter, useTranslations } from 'next-intl'
import type { GateSummary } from '@/lib/types/guardrails'

export function GateSummaryPanel({ summary }: { summary: GateSummary }) {
  const t = useTranslations('guardrails.conversationGate')
  const format = useFormatter()
  const rate = (value: number | null) =>
    value === null ? '—' : format.number(value, { style: 'percent', maximumFractionDigits: 2 })
  return (
    <section className="space-y-2 rounded-md border p-3">
      <h3 className="text-sm font-semibold">{t('summary.title', { days: summary.days })}</h3>
      <p className="text-sm tabular-nums">
        {t('summary.totals', {
          confirmed: summary.confirmed_count,
          wrong: summary.incorrect_count,
          rate: rate(summary.false_positive_rate),
        })}
      </p>
      {summary.review_required && (
        <p className="text-xs text-muted-foreground">
          {t(summary.can_enforce ? 'summary.eligible' : 'summary.criteria')}
        </p>
      )}
      {summary.items.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer font-medium">{t('summary.details')}</summary>
          <div className="mt-2 max-h-72 overflow-auto">
            <table className="w-full whitespace-nowrap tabular-nums">
              <caption className="sr-only">{t('summary.details')}</caption>
              <thead className="sticky top-0 bg-card">
                <tr>
                  {(
                    [
                      'date',
                      'entity',
                      'inputs',
                      'outputs',
                      'confirmed',
                      'incorrect',
                      'rate',
                    ] as const
                  ).map((column) => (
                    <th key={column} scope="col" className="px-2 py-1 text-start">
                      {t(`summary.${column}`)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {summary.items.map((item) => (
                  <tr
                    className="border-t [&>td]:px-2 [&>td]:py-1"
                    key={`${item.date}-${item.entity}`}
                  >
                    <td>{item.date}</td>
                    <td>
                      {t.has(`entity.${item.entity}`) ? t(`entity.${item.entity}`) : item.entity}
                    </td>
                    <td>{item.inputs}</td>
                    <td>{item.outputs}</td>
                    <td>{item.confirmed_count}</td>
                    <td>{item.incorrect_count}</td>
                    <td>{rate(item.false_positive_rate)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </section>
  )
}
