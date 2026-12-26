'use client'
import resourceStyle from '@/components/shared/resource-card.module.css'

import { useCanPublishMarketplace } from '@/components/marketplace/use-marketplace-publish'
import { Activity, ChevronRight, Server } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { StatusChip } from '@/components/shared/status-chip'
import { RegistrationBadge } from '@/features/registration/components/registration-badge'
import { ResourceShareButton, SharedWithMeBadge } from '@/components/sharing/resource-share-button'
import { Button } from '@/components/ui/button'
import {
  ResourceBadge,
  ResourceCardDescription,
  ResourceCardMeta,
  ResourceCardSubtext,
  ResourceCardTitle,
  ResourceListCard,
} from '@/components/shared/resource-layout'
import { getResourceTone, resourceStatusChipClassName } from '@/lib/resource-tones'
import type { HealthSummaryEntry } from '@/lib/types/health'
import type { McpServer } from '@/lib/types/mcp'
import { cn } from '@/lib/utils'

type McpServerCardProps = {
  readonly server: McpServer
  readonly healthEntry: HealthSummaryEntry | undefined
  readonly toolCountLabel: string
  readonly endpointLabel: string
  readonly lastResponseLabel: string
  readonly checkedAtLabel: string | null
  readonly checkNowLabel: string
  readonly checkNowAriaLabel: string
  readonly manageLabel: string
  readonly publishLabel: string
  readonly onOpen: (id: string) => void
  readonly onPublish: (server: McpServer) => void
  readonly onCheckNow: (id: string) => void
  readonly checking: boolean
  readonly canEdit: boolean
  readonly canShare: boolean
  readonly myPermissions?: readonly string[]
}

export function McpServerCard({
  server,
  healthEntry,
  toolCountLabel,
  endpointLabel,
  lastResponseLabel,
  checkedAtLabel,
  checkNowLabel,
  checkNowAriaLabel,
  manageLabel,
  publishLabel,
  onOpen,
  onPublish,
  onCheckNow,
  checking,
  canEdit,
  canShare,
  myPermissions,
}: McpServerCardProps) {
  const canPublish = useCanPublishMarketplace()
  const t = useTranslations('mcp.detail')
  const supported = server.transport !== 'stdio'
  const tone = getResourceTone(server.transport)
  const recencyLabel = checkedAtLabel || lastResponseLabel

  return (
    <ResourceListCard
      as="article"
      tone={tone}
      density="rich"
      aria-label={`${server.name} ${toolCountLabel}`}
    >
      <ResourceListCard.Header>
        <span className={cn(resourceStyle.icon, tone.icon)}>
          <Server className="size-4.5" />
        </span>
        <ResourceBadge tone={tone}>{server.transport}</ResourceBadge>
      </ResourceListCard.Header>

      <ResourceCardTitle>{server.name}</ResourceCardTitle>
      <ResourceCardDescription>
        {supported ? (server.description ?? endpointLabel) : t('unsupportedStdio')}
      </ResourceCardDescription>
      {supported ? <ResourceCardSubtext tone="mono">{endpointLabel}</ResourceCardSubtext> : null}

      <ResourceListCard.StatusRow>
        {supported ? (
          <StatusChip
            variant={
              server.status === 'timeout' ? 'timeout' : (healthEntry?.status ?? server.status)
            }
            className={resourceStatusChipClassName}
          />
        ) : null}
        <RegistrationBadge state={server.registration_state} />
      </ResourceListCard.StatusRow>

      <ResourceListCard.MetaRow>
        <ResourceCardMeta>{toolCountLabel}</ResourceCardMeta>
        {recencyLabel ? <ResourceCardMeta>{recencyLabel}</ResourceCardMeta> : null}
        <SharedWithMeBadge ownerId={server.user_id} />
      </ResourceListCard.MetaRow>

      <ResourceListCard.Footer className="justify-between">
        <div className="flex min-w-0 items-center gap-1">
          {canEdit && supported ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-label={checkNowAriaLabel}
              data-testid={`check-now-${server.id}`}
              className="h-7 px-2 text-xs"
              onClick={() => onCheckNow(server.id)}
              disabled={checking}
            >
              <Activity className="size-3.5" />
              {checkNowLabel}
            </Button>
          ) : null}
          {canShare && supported && canPublish ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 px-2 text-xs"
              onClick={() => onPublish(server)}
            >
              {publishLabel}
            </Button>
          ) : null}
          <ResourceShareButton
            resourceType="mcp_server"
            resourceId={server.id}
            resourceName={server.name}
            ownerId={server.user_id}
            myPermissions={myPermissions}
            sharedAccount={!!server.credential_id}
          />
        </div>
        <Button type="button" variant="outline" size="sm" onClick={() => onOpen(server.id)}>
          {manageLabel}
          <ChevronRight className="size-3.5" />
        </Button>
      </ResourceListCard.Footer>
    </ResourceListCard>
  )
}
