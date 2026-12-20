'use client'

import { useMemo, useState } from 'react'
import Link from 'next/link'
import { ProductHelp } from '@/components/shared/product-help'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { MessageSquareIcon, SearchIcon, StarIcon, ArrowUpDownIcon } from 'lucide-react'
import { useTranslations, useLocale } from 'next-intl'
import { useAgentSummaries } from '@/lib/hooks/use-agents'
import { useSession } from '@/lib/auth/session'
import { displayUserName } from '@/components/auth/UserAvatar'
import { Button, buttonVariants } from '@/components/ui/button'
import { DesignScope } from '@/components/ui/design-scope'
import { SearchInput } from '@/components/shared/search-input'
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
} from '@/components/ui/dropdown-menu'
import { AgentCard } from '@/components/agent/agent-card'
import { AgentCardSkeleton } from '@/components/agent/agent-card-skeleton'
import { PublishWizard } from '@/components/marketplace/publish-wizard'
import { ResourceShareDialog } from '@/components/sharing/resource-share-dialog'
import { EmptyState } from '@/components/shared/empty-state'
import { cn } from '@/lib/utils'
import type { AgentSummary } from '@/lib/types'

type SortKey = 'latest' | 'name' | 'favorite'

type GreetingKey =
  | 'greetingMorning'
  | 'greetingAfternoon'
  | 'greetingEvening'
  | 'greetingNight'
  | 'greetingLate'

function pickGreetingKey(date: Date = new Date()): GreetingKey {
  const h = date.getHours()
  if (h < 5) return 'greetingNight'
  if (h < 12) return 'greetingMorning'
  if (h < 18) return 'greetingAfternoon'
  if (h < 22) return 'greetingEvening'
  return 'greetingLate'
}

export default function DashboardPage() {
  return (
    <DesignScope value="agents">
      <AgentList />
    </DesignScope>
  )
}

function AgentList() {
  const t = useTranslations('dashboard')
  const locale = useLocale()
  const { data: agents, isLoading: agentsLoading, isError, error, refetch } = useAgentSummaries()
  const { data: user } = useSession()
  const [search, setSearch] = useState('')
  const [sortBy, setSortBy] = useState<SortKey>('latest')
  const [showFavoritesOnly, setShowFavoritesOnly] = useState(false)
  const [publishAgent, setPublishAgent] = useState<AgentSummary | null>(null)
  const [shareAgent, setShareAgent] = useState<{ id: string; name: string } | null>(null)
  const [shareOpen, setShareOpen] = useState(false)

  const greetingKey = pickGreetingKey()
  const userName = displayUserName(user) || t('userFallback')
  const agentCount = agents?.length ?? 0

  const SORT_LABELS: Record<SortKey, string> = {
    latest: t('sort.latest'),
    name: t('sort.name'),
    favorite: t('sort.favorite'),
  }

  const filteredAgents = useMemo(() => {
    if (!agents) return []
    let result: AgentSummary[] = agents

    if (search.trim()) {
      const q = search.trim().toLowerCase()
      result = result.filter(
        (a) =>
          a.name.toLowerCase().includes(q) ||
          (a.description && a.description.toLowerCase().includes(q)),
      )
    }

    if (showFavoritesOnly) {
      result = result.filter((a) => a.is_favorite)
    }

    result = [...result].sort((a, b) => {
      if (sortBy === 'name') return a.name.localeCompare(b.name, locale)
      if (sortBy === 'favorite') {
        if (a.is_favorite !== b.is_favorite) return a.is_favorite ? -1 : 1
      }
      const aTime = new Date(a.last_used_at ?? a.updated_at).getTime()
      const bTime = new Date(b.last_used_at ?? b.updated_at).getTime()
      return bTime - aTime
    })

    return result
  }, [agents, search, sortBy, showFavoritesOnly, locale])

  return (
    <div
      tabIndex={0}
      role="region"
      data-moldy-pilot="agents"
      data-agents-ready={!agentsLoading && !isError ? true : undefined}
      aria-label={t('myAgents')}
      className="mx-auto flex min-h-0 w-full max-w-7xl flex-1 flex-col gap-6 overflow-y-auto px-4 py-5 sm:p-7"
    >
      <section className="flex shrink-0 flex-wrap items-center justify-between gap-5 border-b pb-6">
        <div className="min-w-0 space-y-1.5">
          <p className="text-sm text-muted-foreground">{t(greetingKey)},</p>
          <h1 className="break-words text-heading">{t('greetingName', { name: userName })}</h1>
          {agentCount > 0 && !isError && (
            <p className="text-sm text-muted-foreground">
              {t('subtitleWithCount', { count: agentCount })}
            </p>
          )}
        </div>
        <div className="flex flex-col items-start gap-2 sm:items-end">
          <Link href="/agents/new" data-slot="button" className={buttonVariants()}>
            <MessageSquareIcon aria-hidden />
            {t('quickAction.conversational.label')}
          </Link>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
            <Link
              href="/agents/new/manual"
              className="inline-flex min-h-6 min-w-6 items-center py-1 hover:underline pointer-coarse:min-h-11 pointer-coarse:min-w-11"
            >
              {t('quickAction.manual.label')}
            </Link>
            <Link
              href="/agents/new/template"
              className="inline-flex min-h-6 min-w-6 items-center py-1 hover:underline pointer-coarse:min-h-11 pointer-coarse:min-w-11"
            >
              {t('quickAction.template.label')}
            </Link>
            <ProductHelp />
          </div>
        </div>
      </section>
      <div className="flex shrink-0 flex-col gap-6 px-1 pb-16">
        {isError ? (
          <ApiErrorState error={error} onRetry={() => void refetch()} />
        ) : agentsLoading ? (
          <div>
            <h2 className="mb-4 text-lg font-semibold">{t('myAgents')}</h2>
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {Array.from({ length: 3 }).map((_, i) => (
                <AgentCardSkeleton key={i} />
              ))}
            </div>
          </div>
        ) : agents && agents.length > 0 ? (
          <div>
            <div className="mb-4 flex flex-wrap items-center gap-3">
              <h2 className="text-lg font-semibold">
                {t('myAgents')}
                <span className="ml-2 text-sm font-medium text-muted-foreground">
                  {filteredAgents.length}
                </span>
              </h2>
              <div className="ml-auto flex max-w-full flex-wrap items-center gap-2">
                <SearchInput
                  placeholder={t('searchPlaceholder')}
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  containerClassName="min-w-0 basis-full sm:basis-auto"
                  aria-label={t('searchPlaceholder')}
                  className="h-9 w-full text-sm sm:w-48"
                />

                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setShowFavoritesOnly(!showFavoritesOnly)}
                  aria-pressed={showFavoritesOnly}
                  aria-label={t('favoritesOnly')}
                  className={cn(
                    'h-9',
                    showFavoritesOnly && 'moldy-status-surface moldy-status-warn hover:opacity-90',
                  )}
                >
                  <StarIcon className={cn('size-4', showFavoritesOnly && 'fill-current')} />
                </Button>

                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-9 gap-1.5"
                        data-testid="dashboard-sort-trigger"
                      />
                    }
                  >
                    <ArrowUpDownIcon className="size-3.5" />
                    <span className="text-xs">{SORT_LABELS[sortBy]}</span>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem onClick={() => setSortBy('latest')}>
                      {t('sort.latest')}
                      {sortBy === 'latest' && <span className="ml-auto text-xs">✓</span>}
                    </DropdownMenuItem>
                    <DropdownMenuItem onClick={() => setSortBy('name')}>
                      {t('sort.name')}
                      {sortBy === 'name' && <span className="ml-auto text-xs">✓</span>}
                    </DropdownMenuItem>
                    <DropdownMenuItem onClick={() => setSortBy('favorite')}>
                      {t('sort.favoriteFirst')}
                      {sortBy === 'favorite' && <span className="ml-auto text-xs">✓</span>}
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            </div>

            {filteredAgents.length > 0 ? (
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {filteredAgents.map((agent) => (
                  <AgentCard
                    key={agent.id}
                    agent={agent}
                    onPublish={(selected) => setPublishAgent(selected as AgentSummary)}
                    onShare={({ id, name }) => {
                      setShareAgent({ id, name })
                      setShareOpen(true)
                    }}
                  />
                ))}
              </div>
            ) : (
              <EmptyState
                className="p-8"
                icon={<SearchIcon className="size-6 text-muted-foreground" />}
                title={t('noSearchResults')}
              />
            )}
          </div>
        ) : (
          <EmptyState
            className="border-solid bg-card p-8"
            kind="first-use"
            iconId="agent"
            title={t('empty.title')}
            description={t('empty.description')}
          />
        )}
      </div>
      <PublishWizard
        resource={
          publishAgent
            ? {
                id: publishAgent.id,
                resourceType: 'agent',
                name: publishAgent.name,
                description: publishAgent.description,
                iconId: 'agent',
                detailLabel: publishAgent.name,
                detailSubhead: publishAgent.model_display_name,
              }
            : null
        }
        open={!!publishAgent}
        onOpenChange={(open) => !open && setPublishAgent(null)}
      />
      {shareAgent ? (
        <ResourceShareDialog
          open={shareOpen}
          onOpenChange={setShareOpen}
          resourceType="agent"
          resourceId={shareAgent.id}
          resourceName={shareAgent.name}
        />
      ) : null}
    </div>
  )
}
