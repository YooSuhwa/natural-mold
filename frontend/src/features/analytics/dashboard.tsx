'use client'

import { useCallback, useEffect, useState } from 'react'
import { useLocale, useTranslations } from 'next-intl'
import { usePathname, useSearchParams } from 'next/navigation'
import { RefreshCwIcon } from 'lucide-react'
import { useActiveOrganization, useTenantOverview } from '@/lib/hooks/use-organizations'
import { useSession } from '@/lib/auth/session'
import { useOrgContext } from '@/lib/providers/org-context-provider'
import { ResourcePage } from '@/components/shared/resource-layout'
import { IconButton } from '@/components/shared/icon-button'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsContent } from '@/components/ui/tabs'
import { LineTabsList, LineTabsTrigger } from '@/components/ui/line-tabs'
import { AdminView } from './admin'
import { PerformanceView } from './performance'
import { Choice, LoadError } from './shared'
import {
  periods,
  tabs,
  requestPath,
  updateFilters,
  type Report,
  type Navigate,
  type Results,
} from './model'
import { useReport } from './use-report'

export function Dashboard({ agentId }: { agentId?: string }) {
  const { data: user } = useSession()
  const { activeOrganization: org } = useActiveOrganization()
  const { isSwitching } = useOrgContext()
  const t = useTranslations('dashboard.analytics')
  const { data: company } = useTenantOverview(org?.tenant_id)
  const identity = JSON.stringify([
    user?.id,
    org?.tenant_id,
    org?.id,
    org?.roles,
    company?.access,
    agentId,
  ])
  const companyOnly =
    company &&
    company.access !== 'member' &&
    !org?.roles.some((role) => role === 'admin' || role === 'auditor')
  return (
    <ResourcePage
      variant="embedded"
      title={t(agentId ? 'performance' : 'admin')}
      description={t('intro')}
      className={agentId ? 'mx-auto w-full max-w-7xl flex-1 overflow-y-auto p-5 md:p-8' : ''}
    >
      {!isSwitching && user && org && (
        <Reader key={identity} agentId={agentId} identity={identity} companyOnly={!!companyOnly} />
      )}
    </ResourcePage>
  )
}

function Reader({
  agentId,
  identity,
  companyOnly,
}: {
  agentId?: string
  identity: string
  companyOnly: boolean
}) {
  const t = useTranslations('dashboard.analytics')
  const locale = useLocale()
  const pathname = usePathname()
  const params = useSearchParams()
  const query = new URLSearchParams(params.toString())
  if (!agentId && !query.has('scope') && !query.has('org_id') && companyOnly)
    query.set('scope', 'tenant')
  const tab: keyof Results = agentId
    ? 'performance'
    : (tabs.find((item) => item === query.get('tab')) ?? 'overview')
  const [revision, setRevision] = useState(0)
  const refresh = useCallback(() => setRevision((value) => value + 1), [])
  const [visible, setVisible] = useState(true)
  useEffect(() => {
    const visibility = () => {
      setVisible(!document.hidden)
      refresh()
    }
    document.addEventListener('visibilitychange', visibility)
    window.addEventListener('focus', refresh)
    window.addEventListener('online', refresh)
    return () => {
      document.removeEventListener('visibilitychange', visibility)
      window.removeEventListener('focus', refresh)
      window.removeEventListener('online', refresh)
    }
  }, [refresh])
  const path = requestPath(tab, query.toString(), agentId)
  const result = useReport<Report>(path, identity, revision)
  const data = result.data ? ({ ...result.data, tab } as Report) : null
  const navigate: Navigate = (patch, reset) => {
    const next = updateFilters(query.toString(), patch, reset)
    window.history.pushState(null, '', pathname + '?' + next)
  }
  function reset() {
    window.history.replaceState(null, '', pathname)
    refresh()
  }
  if (!visible) return null
  const period = query.get('period') ?? '30d'
  const changeTab = (next: string) => {
    if (next !== tab) navigate({ tab: next }, true)
  }
  const body = result.error ? (
    <LoadError status={result.error} retry={refresh} reset={reset} />
  ) : !data ? (
    <div role="status" className="space-y-3">
      <p className="text-caption">{t('loading')}</p>
      <Skeleton className="h-24" />
      <Skeleton className="h-48" />
    </div>
  ) : (
    <div data-analytics-ready={tab} className="min-w-0 space-y-4">
      <p className="text-caption text-muted-foreground">
        {data.window.from.slice(0, 10)} – {data.window.to_exclusive.slice(0, 10)} ·{' '}
        {t('asOf', {
          time: new Date(data.as_of).toLocaleString(locale, { timeZone: data.window.timezone }),
          zone: data.window.timezone,
        })}{' '}
        · {t('provisional')}
      </p>
      {data.tab === 'performance' ? (
        <PerformanceView
          key={result.key}
          data={data}
          navigate={navigate}
          refresh={refresh}
          retry={() => result.retryAt(data.as_of, data.scope.kind)}
          retrying={!!result.retrying}
        />
      ) : (
        <AdminView key={result.key} data={data} query={query} navigate={navigate} />
      )}
    </div>
  )
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        {data &&
          !agentId &&
          (data.can_tenant ? (
            <Choice
              label={t('scope')}
              value={data.scope.org_id ?? 'tenant'}
              items={[
                ['tenant', t('tenant')],
                ...data.organizations.map((o) => [o.id, o.name] as const),
              ]}
              onChange={(id) =>
                navigate(
                  {
                    scope: id === 'tenant' ? 'tenant' : 'org',
                    org_id: id === 'tenant' ? undefined : id,
                  },
                  true,
                )
              }
            />
          ) : (
            <span className="break-words text-body font-medium">{data.organizations[0]?.name}</span>
          ))}
        <Choice
          label={t('period')}
          value={period}
          items={periods.map((p) => [p, t('days', { days: p.slice(0, -1) })])}
          onChange={(period) => navigate({ period }, true)}
        />
        <IconButton
          label={t('refresh')}
          className="size-11"
          onClick={() => {
            if (query.has('as_of') || query.has('cursor')) navigate({ as_of: undefined })
            else refresh()
          }}
        >
          <RefreshCwIcon />
        </IconButton>
      </div>
      {agentId ? (
        body
      ) : (
        <Tabs value={tab} onValueChange={changeTab} className="min-w-0 gap-5">
          <LineTabsList className="hidden sm:flex" aria-label={t('tab')}>
            {tabs.map((item) => (
              <LineTabsTrigger value={item} key={item} className="min-h-11 text-foreground">
                {t(item)}
              </LineTabsTrigger>
            ))}
          </LineTabsList>
          <div className="sm:hidden">
            <Choice
              label={t('tab')}
              value={tab}
              items={tabs.map((item) => [item, t(item)])}
              onChange={changeTab}
            />
          </div>
          {tabs.map((item) => (
            <TabsContent key={item} value={item}>
              {tab === item && body}
            </TabsContent>
          ))}
        </Tabs>
      )}
    </>
  )
}
