import Link from 'next/link'
import { useEffect, useRef, useState } from 'react'
import { useLocale, useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetDescription,
} from '@/components/ui/sheet'
import { EmptyState } from '@/components/shared/empty-state'
import {
  type Drill,
  type RunPage,
  type Report,
  type Navigate,
  states,
  ms,
  percent,
  usd,
} from './model'
import { Indicators, Outcomes, Timing, Trends } from './summary'
import { Choice, Panel, LoadError, Stat } from './shared'
import { useReport } from './use-report'

type Data = Extract<Report, { tab: 'performance' }>

function Records({ data, initial, revoke }: { data: Data; initial: Drill; revoke: () => void }) {
  const t = useTranslations('dashboard.analytics')
  const locale = useLocale()
  const chat = useTranslations('chat')
  const [filter, setFilter] = useState(initial)
  const [revision, retry] = useState(0)
  const [cursor, setCursor] = useState<string | null>(null)
  const params = new URLSearchParams({
    scope: 'self',
    period: data.window.period,
    as_of: data.as_of,
  })
  for (const [key, value] of Object.entries(filter)) if (value) params.set(key, value)
  if (cursor) params.set('cursor', cursor)
  const records = useReport<RunPage>(
    `/api/analytics/v1/agents/${data.agent.id}/runs?${params}`,
    data.as_of,
    revision,
  )
  const denied = records.error && [401, 403, 404, 409].includes(records.error)
  useEffect(() => {
    if (denied) revoke()
  }, [denied, revoke])
  function change(next: Drill) {
    setFilter(next)
    setCursor(null)
  }
  return (
    <>
      <SheetHeader>
        <SheetTitle>{t('runs')}</SheetTitle>
        <SheetDescription>
          {data.agent.name} · {t('self')} · {data.window.timezone}
        </SheetDescription>
      </SheetHeader>
      <div className="space-y-4 overflow-y-auto px-4 pb-6">
        <div className="flex flex-wrap gap-2">
          <Choice
            label={t('day')}
            value={filter.day ?? ''}
            items={[
              ['', t('all')],
              ...data.daily.filter((d) => d.started).map((d) => [d.day, d.day] as const),
            ]}
            onChange={(day) => change({ ...filter, day })}
          />
          <Choice
            label={t('status')}
            value={filter.status ?? ''}
            items={[['', t('all')], ...states.map((s) => [s, t(s)] as const)]}
            onChange={(value) =>
              change({
                ...filter,
                status: states.find((s) => s === value),
                error_code: value === 'failed' ? filter.error_code : undefined,
              })
            }
          />
          <Choice
            label={t('reason')}
            value={filter.error_code ?? ''}
            items={[['', t('reason')], ...data.failures.map((r) => [r.code, t(r.code)] as const)]}
            onChange={(value) =>
              change({
                ...filter,
                status: value ? 'failed' : filter.status,
                error_code: data.failures.find((r) => r.code === value)?.code,
              })
            }
          />
        </div>
        {records.error ? (
          <LoadError
            status={records.error}
            retry={() => retry(revision + 1)}
            reset={() => change({})}
          />
        ) : !records.data ? (
          <p role="status">{t('loading')}</p>
        ) : records.data.items.length === 0 ? (
          <p>{t('noMatches')}</p>
        ) : (
          <ul className="divide-y">
            {records.data.items.map((row, i) => (
              <li className="space-y-1 py-3 text-body" key={row.started_at + i}>
                <strong>{t(row.status)}</strong> · {ms(row.elapsed_ms)}{' '}
                {row.error_code && t(row.error_code)}
                <p className="text-caption text-muted-foreground">
                  {new Date(row.started_at).toLocaleString(locale, {
                    timeZone: data.window.timezone,
                  })}
                </p>
                {row.conversation_id && (
                  <div className="flex flex-wrap gap-3 text-primary-strong-text underline underline-offset-4">
                    <Link
                      className="inline-flex min-h-11 items-center"
                      prefetch={false}
                      href={`/agents/${data.agent.id}/conversations/${row.conversation_id}`}
                    >
                      {chat('resourceContext.conversation')}
                    </Link>
                    {row.can_trace && (
                      <Link
                        className="inline-flex min-h-11 items-center"
                        prefetch={false}
                        href={`/agents/${data.agent.id}/conversations/${row.conversation_id}/traces`}
                      >
                        {chat('page.traceDebugger')}
                      </Link>
                    )}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
        {cursor && (
          <Button variant="outline" onClick={() => setCursor(null)}>
            {t('firstPage')}
          </Button>
        )}
        {records.data?.next_cursor && (
          <Button variant="outline" onClick={() => setCursor(records.data?.next_cursor ?? null)}>
            {t('more')}
          </Button>
        )}
      </div>
    </>
  )
}

export function PerformanceView({
  data,
  navigate,
  refresh,
  retry,
  retrying,
}: {
  data: Data
  navigate: Navigate
  refresh: () => void
  retry: () => void
  retrying: boolean
}) {
  const t = useTranslations('dashboard.analytics')
  const [filter, setFilter] = useState<Drill | null>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const open = data.can_list
    ? (next: Drill) => {
        trigger.current =
          document.activeElement instanceof HTMLElement ? document.activeElement : null
        setFilter(next)
      }
    : undefined
  const cost = data.settled
  const failedPanel = (title: string) => (
    <Panel title={title}>
      <p role="alert" className="text-body">
        {t('failedLoad')}
      </p>
      <Button variant="outline" className="min-h-11" disabled={retrying} onClick={retry}>
        {t(retrying ? 'loading' : 'retry')}
      </Button>
    </Panel>
  )
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 break-words">
          <h2 className="text-heading font-semibold">{data.agent.name}</h2>
          <p className="text-caption text-muted-foreground">
            {data.agent.organization} · {t(data.scope.kind)} ·{' '}
            {t(data.can_list ? 'selfOnly' : 'aggregates')}
          </p>
        </div>
        {data.can_edit && (
          <Button
            variant="outline"
            className="min-h-11"
            onClick={() => navigate({ scope: data.can_list ? 'agent' : 'self' }, true)}
          >
            {t(data.can_list ? 'agent' : 'switch')}
          </Button>
        )}
        {data.can_list && data.started > 0 && (
          <Button variant="outline" className="min-h-11" onClick={() => open?.({})}>
            {t('runs')}
          </Button>
        )}
      </div>
      {data.started === 0 ? (
        <EmptyState
          kind={data.has_history ? 'no-results' : 'first-use'}
          title={t(data.has_history ? 'periodEmpty' : 'empty')}
        />
      ) : (
        <>
          <Indicators data={data} />
          {data.failures.length > 0 && (
            <Panel title={t('reasons')}>
              <ul className="divide-y">
                {data.failures.map(({ code, count, share }, i) => {
                  const content = (
                    <>
                      <span className="break-words">
                        {i === 0 && (
                          <span className="mr-2 text-caption text-status-danger-text">
                            {t('most')}
                          </span>
                        )}
                        {t(code)}
                      </span>
                      <span className="tabular-nums">
                        {t('count', { count })} · {percent(share)}
                      </span>
                    </>
                  )
                  return (
                    <li key={code}>
                      {data.can_list ? (
                        <Button
                          className="min-h-11 w-full flex-wrap justify-between whitespace-normal text-left"
                          variant="ghost"
                          onClick={() => open?.({ status: 'failed', error_code: code })}
                        >
                          {content}
                        </Button>
                      ) : (
                        <div className="flex flex-wrap justify-between gap-2 py-3 text-body">
                          {content}
                        </div>
                      )}
                    </li>
                  )
                })}
              </ul>
            </Panel>
          )}
          <Outcomes data={data} open={open} />
        </>
      )}
      {(data.started > 0 || cost?.amount != null) && (
        <Trends
          data={data}
          open={open}
          costs={cost?.amount != null ? cost.daily : undefined}
          previousCosts={cost?.previous_daily}
        />
      )}
      {data.unavailable.includes('timing')
        ? failedPanel(t('duration'))
        : data.started > 0 && <Timing data={data} />}
      {!cost ? (
        failedPanel(t('linked'))
      ) : (
        <Stat
          label={t('linked')}
          value={usd(cost.amount)}
          hint={
            <>
              {cost.amount !== null
                ? t('linkedInfo')
                : cost.pending || cost.missing_count
                  ? t('unmeasured')
                  : t('unsupported')}
              <p>
                {t('missing', {
                  pending: cost.pending,
                  missing: cost.missing_count,
                  legacy: cost.legacy,
                })}
              </p>
              {cost.adjustments > 0 && t('adjusted')}
            </>
          }
        />
      )}
      {filter && (
        <Sheet
          open
          onOpenChange={(value) => {
            if (!value) setFilter(null)
          }}
        >
          <SheetContent finalFocus={trigger} className="w-full sm:max-w-lg">
            <Records data={data} initial={filter} revoke={refresh} />
          </SheetContent>
        </Sheet>
      )}
    </>
  )
}
