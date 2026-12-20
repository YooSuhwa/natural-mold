import Link from 'next/link'
import { useLayoutEffect } from 'react'
import { useLocale, useTranslations } from 'next-intl'
import { TrendLine } from './trend-line'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/shared/empty-state'
import {
  type Navigate,
  type Report,
  type Budget,
  type Evidence,
  type Results,
  sortNames,
  ms,
  percent,
  usd,
} from './model'
import { Indicators, Trends, Outcomes } from './summary'
import { Choice, Panel, Stat } from './shared'

function BillingNote({ billing, compact }: { billing: Evidence; compact?: boolean }) {
  const t = useTranslations('dashboard.analytics')
  return (
    <>
      {!compact && t('billingInfo')}
      {billing.status === 'partial' && (
        <p>{t('billingGaps', { pending: billing.pending, missing: billing.missing_count })}</p>
      )}
      {billing.adjustments > 0 && <p>{t('adjusted')}</p>}
    </>
  )
}

function RunTrend({ name, trend }: Pick<Results['agents']['items'][number], 'name' | 'trend'>) {
  const t = useTranslations('dashboard.analytics')
  if (!trend.length) return <p className="text-caption text-muted-foreground">{t('unmeasured')}</p>
  const measured = trend.filter(({ started }) => started !== null)
  const count = (value: number | null) =>
    value === null ? t('beforeCollection') : t('count', { count: value })
  return (
    <details>
      <summary tabIndex={0} className="min-h-11 cursor-pointer content-center py-2 text-caption">
        <span className="sr-only">
          {name} · {t('started')} ·{' '}
        </span>
        <span className="mr-2 inline-block font-medium text-primary-strong-text">{t('table')}</span>
        {measured.length > 1 ? (
          <TrendLine values={trend.map((day) => day.started)} />
        ) : (
          <span className="inline-block max-w-full break-words tabular-nums">
            {measured.length
              ? `${measured[0].day} · ${count(measured[0].started)}`
              : t('beforeCollection')}
          </span>
        )}
      </summary>
      <dl
        className="max-h-48 overflow-y-auto text-caption tabular-nums"
        tabIndex={0}
        aria-label={t('started')}
      >
        {trend.map(({ day, started }) => (
          <div key={day} className="flex flex-wrap justify-between gap-1 py-1">
            <dt>{day}</dt>
            <dd>{count(started)}</dd>
          </div>
        ))}
      </dl>
    </details>
  )
}

function Limit({ value }: { value: Budget }) {
  const t = useTranslations('dashboard.analytics')
  const locale = useLocale()
  return (
    <div className="min-w-0 space-y-1 break-words text-body tabular-nums">
      <strong>
        {usd(value.used)} / {value.limit === null ? t('noLimit') : usd(value.limit)}
      </strong>
      {value.ratio !== null && <> · {percent(value.ratio)}</>}
      {value.exceeded && (
        <span className="ml-2 text-status-danger-text">
          {t(Number(value.limit) === 0 ? 'noSpend' : 'exceeded')}
        </span>
      )}
      <p className="text-caption text-muted-foreground">
        {value.period} ·{' '}
        {t('resetAt', {
          time: new Date(value.resets_at).toLocaleString(locale, { timeZone: 'UTC' }) + ' UTC',
        })}
      </p>
    </div>
  )
}

type Admin = Exclude<Report, { tab: 'performance' }>
export function AdminView({
  data,
  navigate,
  query,
}: {
  data: Admin
  navigate: Navigate
  query: URLSearchParams
}) {
  const t = useTranslations('dashboard.analytics')
  const locale = useLocale()
  const alert = query.get('attention')
  useLayoutEffect(() => {
    const target = window.history.state?.analyticsReturn
    if (data.tab !== 'agents' || typeof target?.id !== 'string' || !Number.isFinite(target.top))
      return
    const link = document.getElementById(target.id)
    if (!link) return
    link.focus({ preventScroll: true })
    let container = link.parentElement
    while (
      container &&
      !(
        container.scrollHeight > container.clientHeight &&
        ['auto', 'scroll'].includes(getComputedStyle(container).overflowY)
      )
    ) {
      container = container.parentElement
    }
    const delta = link.getBoundingClientRect().top - target.top
    if (container) container.scrollTop += delta
    else window.scrollBy(0, delta)
  }, [data.tab])
  if (data.tab === 'overview') {
    const fail = data.fail_attention
    const limit = data.limit_attention
    return (
      <>
        <Indicators data={data} />
        <div className="grid gap-3 md:grid-cols-2">
          <Stat
            label={t('active')}
            value={data.active}
            hint={t('eligible', { count: data.eligible })}
          />
          <Stat
            label={t('billing')}
            value={usd(data.billing.amount)}
            hint={<BillingNote billing={data.billing} />}
          />
        </div>
        <Panel title={t('attention')}>
          <div className="grid gap-4 lg:grid-cols-2">
            {(['fail', 'limit'] as const).map((kind) => {
              const isFail = kind === 'fail'
              const entry = isFail ? fail : limit
              return (
                <div
                  className="flex min-w-0 flex-col items-start gap-2 rounded-lg bg-muted p-4"
                  key={kind}
                >
                  <h3 className="text-body font-medium">
                    {t(isFail ? 'failAlert' : 'limitAlert')} · {entry.count}
                  </h3>
                  <p className="text-caption text-muted-foreground">
                    {t(isFail ? 'failRule' : 'limitRule')}
                  </p>
                  {entry.first && (
                    <p className="w-full break-words text-body font-semibold">
                      {entry.first.name} ·{' '}
                      {isFail
                        ? t('count', { count: fail.first?.outcomes.failed ?? 0 })
                        : percent(limit.first?.budget.ratio ?? null)}
                    </p>
                  )}
                  <Button
                    variant="outline"
                    className="mt-auto min-h-11"
                    aria-label={t(isFail ? 'failAlert' : 'limitAlert') + ' ' + t('list')}
                    onClick={() =>
                      navigate(
                        { tab: isFail ? 'agents' : 'cost', attention: kind, as_of: data.as_of },
                        true,
                      )
                    }
                  >
                    {t('list')}
                  </Button>
                </div>
              )
            })}
          </div>
        </Panel>
        <Outcomes data={data} />
        <Trends data={data} />
      </>
    )
  }
  return (
    <>
      {alert && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-muted p-3 text-body">
          <p>
            {t(alert === 'fail' ? 'failAlert' : 'limitAlert')} ·{' '}
            {t(alert === 'fail' ? 'failRule' : 'limitRule')}
          </p>
          <Button variant="outline" className="min-h-11" onClick={() => navigate({}, true)}>
            {t('reset')}
          </Button>
        </div>
      )}
      {data.tab === 'agents' ? (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <span className="mr-auto text-body font-medium">
              {t('total', { count: data.total })}
            </span>
            <Choice
              label={t('sort')}
              value={query.get('sort') ?? (alert ? 'bad' : 'n')}
              items={Object.entries(sortNames).map(([key, label]) => [key, t(label)])}
              onChange={(sort) => navigate({ sort, as_of: data.as_of })}
            />
            <Choice
              label={t('order')}
              value={query.get('order') ?? 'desc'}
              items={[
                ['desc', t('desc')],
                ['asc', t('asc')],
              ]}
              onChange={(order) => navigate({ order, as_of: data.as_of })}
            />
          </div>
          <ul className="divide-y rounded-lg border bg-card">
            {data.items.map((row) => {
              const params = new URLSearchParams({
                scope: data.scope.kind,
                period: data.window.period,
                as_of: data.as_of,
              })
              if (data.scope.org_id) params.set('org_id', data.scope.org_id)
              const id = 'performance-' + row.id
              return (
                <li key={row.id} className="grid gap-3 p-4 xl:grid-cols-4 xl:items-center">
                  <div className="min-w-0">
                    <Link
                      prefetch={false}
                      href={`/agents/${row.id}/performance?${params}`}
                      id={id}
                      className="inline-flex min-h-11 min-w-11 max-w-full items-center break-all text-body font-semibold text-primary-strong-text underline underline-offset-4"
                      onClick={(event) =>
                        window.history.replaceState(
                          {
                            ...window.history.state,
                            analyticsReturn: {
                              id,
                              top: event.currentTarget.getBoundingClientRect().top,
                            },
                          },
                          '',
                        )
                      }
                    >
                      {row.name}
                    </Link>
                    <p className="break-words text-caption text-muted-foreground">
                      {row.organization}
                    </p>
                    <RunTrend name={row.name} trend={row.trend} />
                  </div>
                  <dl className="grid min-w-0 grid-cols-2 gap-3 text-caption tabular-nums sm:grid-cols-3 xl:col-span-3 xl:grid-cols-6">
                    {[
                      [t('failed'), row.outcomes.failed],
                      [
                        t('rate'),
                        percent(row.success.value === null ? null : 1 - row.success.value),
                      ],
                      [t('started'), row.started],
                      [t('p95'), ms(row.latency_ms.p95)],
                      [t('linked'), usd(row.cost)],
                      [
                        t('recent'),
                        row.recent
                          ? new Date(row.recent).toLocaleDateString(locale, {
                              timeZone: data.window.timezone,
                            })
                          : '—',
                      ],
                    ].map(([label, value]) => (
                      <div key={label} className="break-words">
                        <dt className="text-muted-foreground">{label}</dt>
                        <dd className="text-body font-medium">
                          {value}
                          {label === t('p95') && (
                            <p className="text-caption text-muted-foreground">
                              {t('samples', {
                                count: row.latency_ms.sample_count,
                                missing: row.latency_ms.missing_count,
                              })}
                            </p>
                          )}
                          {label === t('rate') && row.success.value === null && (
                            <p className="text-caption text-muted-foreground">
                              {t('noDenominator')}
                            </p>
                          )}
                        </dd>
                      </div>
                    ))}
                  </dl>
                </li>
              )
            })}
          </ul>
          <div className="flex flex-wrap gap-2">
            {query.has('cursor') && (
              <Button className="min-h-11" variant="outline" onClick={() => navigate({})}>
                {t('firstPage')}
              </Button>
            )}
            {data.next_cursor && (
              <Button
                className="min-h-11"
                variant="outline"
                onClick={() =>
                  navigate({ cursor: data.next_cursor ?? undefined, as_of: data.as_of })
                }
              >
                {t('more')}
              </Button>
            )}
          </div>
        </>
      ) : data.tab === 'people' ? (
        <Panel title={t('people')}>
          <p className="text-caption text-muted-foreground">{t('billingInfo')}</p>
          <ul className="divide-y">
            {data.items.map((row) => (
              <li className="space-y-2 break-words py-3" key={row.id}>
                <Button
                  className="min-h-11 max-w-full whitespace-normal break-all"
                  variant="link"
                  onClick={() => navigate({ scope: 'org', org_id: row.id, tab: 'overview' }, true)}
                >
                  {row.name}
                </Button>
                <div className="flex flex-wrap gap-4 text-body">
                  <span>
                    {t('started')} {row.started}
                  </span>
                  <span>
                    {t('failed')} {row.outcomes.failed}
                  </span>
                  <span>
                    {t('success')} {percent(row.success.value)}
                  </span>
                  <span>{usd(row.amount)}</span>
                </div>
                <div className="text-caption text-muted-foreground">
                  <BillingNote billing={row} compact />
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      ) : (
        <>
          <div className="grid gap-3 md:grid-cols-3">
            <Stat
              label={t('billing')}
              value={usd(data.billing.amount)}
              hint={<BillingNote billing={data.billing} />}
            />
            {data.billing.company_only !== null && (
              <>
                <Stat label={t('company')} value={usd(data.billing.company_only)} />
                <Stat label={t('unassigned')} value={usd(data.billing.unassigned)} />
              </>
            )}
          </div>
          <Panel title={t('month')}>
            <p className="text-caption text-muted-foreground">{t('monthly')}</p>
            {data.billing.budget && !alert && (
              <>
                <h3 className="text-body font-semibold">{t('tenant')}</h3>
                <Limit value={data.billing.budget} />
              </>
            )}
            <ul className="divide-y">
              {data.items.map((row) => (
                <li key={row.id} className="grid gap-3 py-4 lg:grid-cols-2">
                  <div className="min-w-0 break-words">
                    <h3 className="text-body font-medium">{row.name}</h3>
                    <span className="text-caption">
                      {t('billing')} · {usd(row.amount)}
                    </span>
                    <div className="text-caption text-muted-foreground">
                      <BillingNote billing={row} compact />
                    </div>
                  </div>
                  <Limit value={row.budget} />
                </li>
              ))}
            </ul>
          </Panel>
        </>
      )}
      {!data.items.length && <EmptyState kind="no-results" title={t('noMatches')} />}
    </>
  )
}
