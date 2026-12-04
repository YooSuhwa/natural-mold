'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useFormatter, useTranslations } from 'next-intl'

import { ApprovalRequestCard } from '@/components/approvals/approval-request-card'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { PageShell } from '@/components/shared/page-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { LineTabsList, LineTabsTrigger } from '@/components/ui/line-tabs'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs } from '@/components/ui/tabs'
import { useApprovals, useEmergencyStops, useRunStatus } from '@/lib/hooks/use-approvals'
import type { EmergencyStopView, RunState } from '@/lib/types/approval'

import { RegistrationRequestCard } from './registration-request-card'
import { ReleaseStopDialog } from './release-stop-dialog'

export type ApprovalTab = 'pending' | 'done' | 'runs' | 'stops'
const TABS: readonly ApprovalTab[] = ['pending', 'done', 'runs', 'stops']
const RUN_STATES: readonly RunState[] = ['running', 'waiting', 'failed']

/** 승인함 (plan 17.2): requests from every run, the run status tab and emergency stops. */
export function ApprovalsPageClient({ initialTab = 'pending' }: { initialTab?: ApprovalTab }) {
  const t = useTranslations('approvals')
  const [tab, setTab] = useState<ApprovalTab>(initialTab)
  return (
    <PageShell title={t('title')} description={t('description')}>
      <Tabs value={tab} onValueChange={(value) => setTab(value as ApprovalTab)}>
        <LineTabsList aria-label={t('title')}>
          {TABS.map((value) => (
            <LineTabsTrigger key={value} value={value}>
              {t(`tabs.${value}`)}
            </LineTabsTrigger>
          ))}
        </LineTabsList>
      </Tabs>
      {tab === 'pending' || tab === 'done' ? <RequestList status={tab} /> : null}
      {tab === 'runs' ? <RunStatusList /> : null}
      {tab === 'stops' ? <StopList /> : null}
    </PageShell>
  )
}

function RequestList({ status }: { status: 'pending' | 'done' }) {
  const t = useTranslations('approvals')
  const page = useApprovals(status)
  const checkingAccess = !page.isFetchedAfterMount || page.fetchStatus !== 'idle'
  if (page.isLoading) return <Skeleton className="h-24 w-full" />
  if (page.isError || !page.data)
    return <ApiErrorState error={page.error} onRetry={() => void page.refetch()} />
  if (page.data.items.length === 0)
    return <p className="text-sm text-muted-foreground">{t(`empty.${status}`)}</p>
  return (
    <ul className="space-y-3">
      {page.data.items.map((request) => (
        <li key={request.id}>
          {request.kind === 'registration' ? (
            <RegistrationRequestCard request={request} />
          ) : (
            <ApprovalRequestCard
              request={request}
              checkingAccess={request.source === 'room' && checkingAccess}
            />
          )}
        </li>
      ))}
    </ul>
  )
}

function RunStatusList() {
  const t = useTranslations('approvals')
  const [state, setState] = useState<RunState>('running')
  const runs = useRunStatus(state)
  const format = useFormatter()
  return (
    <SettingsSectionCard title={t('tabs.runs')}>
      <Tabs value={state} onValueChange={(value) => setState(value as RunState)} className="mb-3">
        <LineTabsList aria-label={t('tabs.runs')}>
          {RUN_STATES.map((value) => (
            <LineTabsTrigger key={value} value={value}>
              {t(`runs.${value}`)}
            </LineTabsTrigger>
          ))}
        </LineTabsList>
      </Tabs>
      {runs.isLoading ? (
        <Skeleton className="h-24 w-full" />
      ) : !runs.data ? (
        <ApiErrorState error={runs.error} onRetry={() => void runs.refetch()} />
      ) : runs.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t(`runs.empty.${state}`)}</p>
      ) : (
        <ul className="divide-y divide-border">
          {runs.data.items.map((run) => (
            <li key={run.run_id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <div className="min-w-0 text-sm">
                <span className="font-medium">{run.agent_name || t('unknownAgent')}</span>
                <span className="ml-2 text-xs text-muted-foreground">
                  {run.mine ? t('runs.mine') : t('runs.ofMyAgent')}
                  {run.error_code ? ` · ${run.error_code}` : ''}
                </span>
              </div>
              <div className="flex items-center gap-3 text-xs text-muted-foreground">
                <span>{format.relativeTime(new Date(run.created_at))}</span>
                {run.conversation_id && run.agent_id ? (
                  <Link
                    className="underline"
                    href={`/agents/${run.agent_id}/conversations/${run.conversation_id}`}
                  >
                    {t('openConversation')}
                  </Link>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      )}
    </SettingsSectionCard>
  )
}

function StopList() {
  const t = useTranslations('approvals')
  const stops = useEmergencyStops(true)
  const [releasing, setReleasing] = useState<EmergencyStopView | null>(null)
  return (
    <SettingsSectionCard title={t('tabs.stops')}>
      {stops.isLoading ? (
        <Skeleton className="h-24 w-full" />
      ) : !stops.data ? (
        <ApiErrorState error={stops.error} onRetry={() => void stops.refetch()} />
      ) : stops.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t('stops.empty')}</p>
      ) : (
        <ul className="divide-y divide-border">
          {stops.data.items.map((stop) => (
            <li key={stop.id} className="flex flex-wrap items-start justify-between gap-3 py-3">
              <div className="min-w-0 space-y-1 text-sm">
                <p className="font-medium">
                  {t(`stops.scope.${stop.scope_type}`)} · {stop.scope_name}
                </p>
                <p className="text-xs text-muted-foreground">&ldquo;{stop.reason}&rdquo;</p>
                <ul className="text-xs text-muted-foreground">
                  <li>{t('stops.state.blocked')}</li>
                  <li>
                    {t('stops.state.runs', {
                      confirmed: stop.state.runs_cancel_confirmed,
                      total: stop.state.runs_cancel_requested,
                    })}
                  </li>
                  <li>
                    {t('stops.state.rest', {
                      schedules: stop.state.schedules_paused,
                      deployments: stop.state.deployments_disabled,
                      approvals: stop.state.approvals_canceled,
                    })}
                  </li>
                  <li>{t('stops.state.sideEffects')}</li>
                </ul>
              </div>
              <Button size="sm" variant="outline" onClick={() => setReleasing(stop)}>
                {t('stops.release')}
              </Button>
            </li>
          ))}
        </ul>
      )}
      <ReleaseStopDialog stop={releasing} onClose={() => setReleasing(null)} />
    </SettingsSectionCard>
  )
}
