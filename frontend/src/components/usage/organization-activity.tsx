'use client'

import { useState, type ReactNode } from 'react'
import { useLocale, useTranslations } from 'next-intl'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { orgAccess } from '@/features/organizations/lib/access'
import { useSession } from '@/lib/auth/session'
import { useActiveOrganization, useTenantOverview } from '@/lib/hooks/use-organizations'
import {
  useOrganizationActivity,
  useOrganizationAttempts,
} from '@/lib/hooks/use-organization-activity'
import type {
  ActivityGrouping,
  ActivityRange,
  ActivityScope,
} from '@/lib/types/organization-activity'
import { formatDisplayNumber } from '@/lib/utils/display-format'
import { formatCostUsd, formatRequests } from './format'

const groups = ['purpose', 'model', 'day'] as const
const sections = ['calls', 'attempts', 'tools', 'approvals'] as const
const errors = [
  'connect',
  'server',
  'timeout',
  'rate_limit',
  'quota',
  'auth',
  'model_gone',
  'context',
  'bad_request',
  'refusal',
  'partial',
  'budget',
  'denied',
  'gateway',
  'cancelled',
]
const ms = (value: number | null) => (value === null ? '—' : `${formatRequests(value)} ms`)

type QueryState = { isError: boolean; isPending: boolean; refetch: () => Promise<unknown> }

function ActivityTable({
  query,
  headers,
  rows,
}: {
  query: QueryState
  headers: string[]
  rows: ReactNode[][]
}) {
  const t = useTranslations('usage.activity')
  if (query.isError) {
    return (
      <div role="alert" className="flex items-center gap-3 py-4 text-sm">
        {t('error')}
        <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
          {t('retry')}
        </Button>
      </div>
    )
  }
  if (query.isPending) return <Skeleton className="h-24 w-full" />
  if (!rows.length)
    return <p className="py-6 text-center text-sm text-muted-foreground">{t('empty')}</p>
  return (
    <Table>
      <TableHeader>
        <TableRow>
          {headers.map((label) => (
            <TableHead key={label} className="text-right first:text-left">
              {label}
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((cells, index) => (
          <TableRow key={index}>
            {cells.map((cell, col) => (
              <TableCell
                key={headers[col]}
                className="text-right tabular-nums first:text-left first:font-medium"
              >
                {cell}
              </TableCell>
            ))}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

function Calls({ scope }: { scope: ActivityScope }) {
  const t = useTranslations('usage.activity')
  const [group, setGroup] = useState<ActivityGrouping>('purpose')
  const query = useOrganizationActivity(scope, 'calls', group)
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div role="group" aria-label={t('group')} className="flex gap-1">
          {groups.map((name) => (
            <Button
              key={name}
              size="sm"
              variant={name === group ? 'secondary' : 'ghost'}
              aria-pressed={name === group}
              onClick={() => setGroup(name)}
            >
              {t(`groupBy.${name}`)}
            </Button>
          ))}
        </div>
        {query.data && !query.isError && (
          <div className="flex items-baseline gap-2">
            <span className="text-sm text-muted-foreground">{t('total')}</span>
            <strong className="text-lg tabular-nums">
              {formatCostUsd(query.data.total_cost_usd)}
            </strong>
          </div>
        )}
      </div>
      <ActivityTable
        query={query}
        headers={[
          t(`column.${group}`),
          t('column.calls'),
          t('column.sends'),
          t('column.failed'),
          t('column.cost'),
          t('column.unknownCost'),
          t('column.cached'),
          t('column.median'),
          t('column.p95'),
        ]}
        rows={(query.data?.items ?? []).map((row) => [
          group === 'purpose' && t.has(`purpose.${row.key}`)
            ? t(`purpose.${row.key}`)
            : row.key === 'unlisted'
              ? t('unlisted')
              : row.key,
          formatRequests(row.calls),
          formatRequests(row.sends),
          formatRequests(row.failed),
          row.unknown_cost_calls > 0 && row.unknown_cost_calls >= row.calls && row.cost_usd === 0
            ? t('unknown')
            : formatCostUsd(row.cost_usd),
          formatRequests(row.unknown_cost_calls),
          formatRequests(row.cache_read_tokens),
          ms(row.p50_ms),
          ms(row.p95_ms),
        ])}
      />
      <p className="text-xs leading-5 text-muted-foreground">{t('note')}</p>
    </div>
  )
}

function Attempts({ scope }: { scope: ActivityScope }) {
  const t = useTranslations('usage.activity')
  const [filter, setFilter] = useState('')
  const query = useOrganizationAttempts(scope, filter)
  const label = (kind: string, value: string | null) => {
    if (!value) return '—'
    const key = `${kind}.${value}`
    return t.has(key) ? t(key) : value
  }
  return (
    <div className="space-y-4">
      <Select
        value={filter || 'all'}
        onValueChange={(value) => setFilter(value && value !== 'all' ? value : '')}
      >
        <SelectTrigger className="w-48" aria-label={t('column.error')}>
          <SelectValue>{filter ? label('errors', filter) : t('allErrors')}</SelectValue>
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="all">{t('allErrors')}</SelectItem>
          {errors.map((kind) => (
            <SelectItem key={kind} value={kind}>
              {label('errors', kind)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <ActivityTable
        query={query}
        headers={[
          t('column.purpose'),
          t('column.model'),
          t('column.transport'),
          t('column.status'),
          t('column.error'),
          t('column.http'),
          t('column.request'),
          t('column.firstToken'),
          t('column.source'),
          t('column.run'),
        ]}
        rows={(query.data?.pages ?? []).flatMap((page) =>
          page.items.map((row) => [
            label('purpose', row.purpose),
            row.model ?? '—',
            label('transport', row.transport),
            label('status', row.status),
            label('errors', row.error_kind),
            row.http_status ?? '—',
            <span
              key="request"
              className="inline-block max-w-56 break-all whitespace-normal font-mono text-xs"
            >
              {row.provider_request_id ?? '—'}
            </span>,
            ms(row.first_token_ms),
            label('source', row.cost_source),
            <span key="run" className="font-mono text-xs">
              {row.run_id ?? '—'}
            </span>,
          ]),
        )}
      />
      {query.hasNextPage && !query.isError && (
        <Button
          size="sm"
          variant="outline"
          disabled={query.isFetchingNextPage}
          onClick={() => void query.fetchNextPage()}
        >
          {t('more')}
        </Button>
      )}
    </div>
  )
}

function Tools({ scope }: { scope: ActivityScope }) {
  const t = useTranslations('usage.activity')
  const query = useOrganizationActivity(scope, 'tools')
  return (
    <ActivityTable
      query={query}
      headers={[
        t('column.tool'),
        t('column.calls'),
        t('column.success'),
        t('column.refused'),
        t('column.unknown'),
        t('column.median'),
      ]}
      rows={(query.data?.items ?? []).map((row) => [
        <div key="tool">
          <span>{row.name}</span>
          {row.resource_key && (
            <span className="block text-xs text-muted-foreground">{row.resource_key}</span>
          )}
        </div>,
        ...[row.calls, row.success, row.refused, row.unknown].map(formatRequests),
        ms(row.p50_ms),
      ])}
    />
  )
}

function Approvals({ scope }: { scope: ActivityScope }) {
  const t = useTranslations('usage.activity')
  const locale = useLocale()
  const query = useOrganizationActivity(scope, 'approvals')
  return (
    <ActivityTable
      query={query}
      headers={[
        t('column.tier'),
        t('column.asked'),
        t('column.approved'),
        t('column.rejected'),
        t('column.rate'),
        t('column.expired'),
        t('column.decision'),
      ]}
      rows={(query.data?.items ?? []).map((row) => [
        t('tier', { tier: row.risk_tier }),
        formatRequests(row.asked),
        formatRequests(row.approved),
        formatRequests(row.rejected),
        row.asked
          ? formatDisplayNumber(row.rejected / row.asked, {
              locale,
              style: 'percent',
              maximumFractionDigits: 1,
            })
          : '—',
        formatRequests(row.expired),
        row.p50_seconds === null
          ? '—'
          : t('seconds', { value: Math.round(row.p50_seconds * 10) / 10 }),
      ])}
    />
  )
}

export function OrganizationActivity({ range }: { range: ActivityRange }) {
  const t = useTranslations('usage.activity')
  const user = useSession()
  const { activeOrganization: org, isError } = useActiveOrganization()
  const tenant = useTenantOverview(org?.tenant_id)
  const companyAccess =
    !tenant.isError &&
    tenant.data?.id === org?.tenant_id &&
    (tenant.data?.access === 'admin' || tenant.data?.access === 'auditor')
  if (
    !org ||
    isError ||
    !user.data?.id ||
    user.isError ||
    (!orgAccess(org).canViewUsage && !companyAccess)
  )
    return null
  const scope = { orgId: org.id, userId: user.data.id, range }
  return (
    <SettingsSectionCard title={t('title', { org: org.name })} description={t('range', range)}>
      <Tabs key={org.id} defaultValue="calls">
        <TabsList className="mb-3 max-w-full overflow-x-auto">
          {sections.map((tab) => (
            <TabsTrigger key={tab} value={tab}>
              {t(`tabs.${tab}`)}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="calls">
          <Calls scope={scope} />
        </TabsContent>
        <TabsContent value="attempts">
          <Attempts scope={scope} />
        </TabsContent>
        <TabsContent value="tools">
          <Tools scope={scope} />
        </TabsContent>
        <TabsContent value="approvals">
          <Approvals scope={scope} />
        </TabsContent>
      </Tabs>
    </SettingsSectionCard>
  )
}
