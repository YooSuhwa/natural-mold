'use client'

import { useCanPublishMarketplace } from '@/components/marketplace/use-marketplace-publish'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useLocale, useTranslations } from 'next-intl'
import { WrenchIcon, StarIcon, Settings2Icon, CpuIcon, Share2Icon, UsersIcon } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { useToggleFavorite } from '@/lib/hooks/use-agents'
import { useReadinessSummary } from '@/lib/hooks/use-readiness'
import { AgentAvatar } from '@/components/agent/agent-avatar'
import { ReadinessBadge } from '@/components/readiness/readiness-badge'
import { canShareResource } from '@/components/sharing/share-permissions'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import { formatRelative } from '@/lib/utils/format-relative-time'
import type { Agent, AgentSummary } from '@/lib/types'

interface AgentCardProps {
  agent: Agent | AgentSummary
  onPublish?: (agent: Agent | AgentSummary) => void
  /** Opens the resource share dialog; shown only with `can_share` (plan 13.4). */
  onShare?: (agent: Agent | AgentSummary) => void
}

const STATUS_DOT = {
  active: 'moldy-status-success moldy-status-dot',
  error: 'moldy-status-danger moldy-status-dot',
  inactive: 'moldy-status-warn moldy-status-dot',
} as const

export function AgentCard({ agent, onPublish, onShare }: AgentCardProps) {
  const router = useRouter()
  const { mutate: toggleFavorite } = useToggleFavorite()
  const t = useTranslations('agent.card')
  const locale = useLocale()
  const { data: readiness } = useReadinessSummary(agent.id) // S21 badge, batched (S20)

  const dot =
    agent.status === 'active'
      ? STATUS_DOT.active
      : agent.status === 'error'
        ? STATUS_DOT.error
        : STATUS_DOT.inactive

  const statusLabel =
    agent.status === 'active'
      ? t('status.active')
      : agent.status === 'error'
        ? t('status.error')
        : t('status.inactive')

  const stopProp = (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
  }

  const modelName =
    'model_display_name' in agent ? agent.model_display_name : agent.model?.display_name
  const fallbackCount =
    'fallback_count' in agent ? agent.fallback_count : (agent.model_fallback_ids?.length ?? 0)
  const toolCount = 'tool_count' in agent ? agent.tool_count : agent.tools.length
  // Shadow/enforce bodies carry `my_permissions`; legacy lists hold own agents only.
  const permissions = agent.my_permissions
  const canPublish = useCanPublishMarketplace()
  const canShare =
    !!onShare && canShareResource({ myPermissions: permissions, currentUserId: null })
  const canViewConfig = !permissions || permissions.includes('can_view_config')
  // Only owners and administrators govern; anyone else reached it through a share.
  const sharedWithMe = !!permissions && !permissions.includes('can_govern')

  return (
    <Link href={`/agents/${agent.id}`} className="moldy-card-link group">
      <Card className={cn('moldy-card-hover h-full gap-3 py-5')}>
        <CardHeader className="gap-2 px-5">
          <div className="flex items-start gap-3">
            <AgentAvatar imageUrl={agent.image_url} name={agent.name} size="md" />
            <div className="min-w-0 flex-1">
              <CardTitle className="truncate moldy-ui-card-title font-semibold transition-colors group-hover:text-primary-strong-text">
                {agent.name}
              </CardTitle>
              <div className="mt-1 flex items-center gap-1.5 text-xs text-muted-foreground">
                <span className={cn('inline-block size-1.5 rounded-full ring-2', dot)} />
                {statusLabel}
              </div>
            </div>
            <button
              type="button"
              onClick={(e) => {
                stopProp(e)
                toggleFavorite(agent.id)
              }}
              className="-mr-1 rounded-md p-1 transition-colors hover:bg-accent"
              aria-label={agent.is_favorite ? t('favoriteRemove') : t('favoriteAdd')}
            >
              <StarIcon
                className={cn(
                  'size-4 transition-colors',
                  agent.is_favorite
                    ? 'moldy-status-warn moldy-status-fill text-status-warn'
                    : 'text-muted-foreground hover:text-status-warn',
                )}
              />
            </button>
          </div>
          <CardDescription className="line-clamp-2 min-h-10 moldy-ui-body-sm leading-relaxed">
            {agent.description || t('noDescription')}
          </CardDescription>
        </CardHeader>

        <CardContent className="px-5">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="inline-flex items-center gap-1 rounded-md bg-muted px-2 py-0.5 font-medium">
              <CpuIcon className="size-3" />
              {modelName ?? (
                <span className="moldy-status-warn moldy-status-text">{t('noModel')}</span>
              )}
            </span>
            {fallbackCount > 0 && (
              <span
                className="moldy-status-surface moldy-status-warn inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-medium"
                title={t('fallbackTitle', { count: fallbackCount })}
                data-testid="agent-card-fallback-badge"
              >
                +{fallbackCount} fallback
              </span>
            )}
            <ReadinessBadge summary={readiness ?? null} />
            {sharedWithMe ? (
              <Badge variant="outline" className="gap-1">
                <UsersIcon className="size-3" aria-hidden="true" />
                {t('sharedWithMe')}
              </Badge>
            ) : null}
            {toolCount > 0 && (
              <span className="inline-flex items-center gap-1 rounded-md bg-muted px-2 py-0.5 font-medium">
                <WrenchIcon className="size-3" />
                {toolCount}
              </span>
            )}
          </div>
        </CardContent>

        <div className="mx-5 mt-1 flex items-center justify-between border-t border-dashed border-border pt-3">
          <span className="text-xs text-muted-foreground">
            {agent.last_used_at
              ? t('lastUsed', { time: formatRelative(agent.last_used_at, locale) })
              : t('neverUsed')}
          </span>
          <div className="flex items-center gap-1 opacity-0 transition-opacity duration-200 group-hover:opacity-100 group-focus-within:opacity-100">
            {onPublish && canPublish ? (
              <button
                type="button"
                onClick={(e) => {
                  stopProp(e)
                  onPublish(agent)
                }}
                className="rounded-md p-1 transition-colors hover:bg-accent"
                aria-label={t('publish')}
              >
                <Share2Icon className="size-4 text-muted-foreground transition-colors hover:text-foreground" />
              </button>
            ) : null}
            {canShare ? (
              <button
                type="button"
                onClick={(e) => {
                  stopProp(e)
                  onShare?.(agent)
                }}
                className="rounded-md p-1 transition-colors hover:bg-accent"
                aria-label={t('share', { name: agent.name })}
              >
                <UsersIcon className="size-4 text-muted-foreground transition-colors hover:text-foreground" />
              </button>
            ) : null}
            {canViewConfig ? (
              <button
                type="button"
                onClick={(e) => {
                  stopProp(e)
                  router.push(`/agents/${agent.id}/settings`)
                }}
                className="rounded-md p-1 transition-colors hover:bg-accent"
                aria-label={t('settings')}
              >
                <Settings2Icon className="size-4 text-muted-foreground transition-colors hover:text-foreground" />
              </button>
            ) : null}
          </div>
        </div>
      </Card>
    </Link>
  )
}
