'use client'

import { useTranslations } from 'next-intl'
import { ArrowLeftIcon, Loader2Icon, MoreHorizontalIcon, Trash2Icon } from 'lucide-react'

import { EmergencyStopButton } from '@/features/approvals/components/emergency-stop-button'
import { AgentAvatar } from '@/components/agent/agent-avatar'
import { useAgentAccess } from '@/components/agent/agent-access-context'
import { ResourceShareButton } from '@/components/sharing/resource-share-button'
import { Button } from '@/components/ui/button'
import { StatusChip } from '@/components/shared/status-chip'
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'

interface SettingsHeaderProps {
  agentId: string
  agentName: string
  status: string
  imageUrl: string | null
  myPermissions?: readonly string[] | null
  name: string
  onNameChange: (value: string) => void
  description: string
  onDescriptionChange: (value: string) => void
  onBack: () => void
  onRequestDelete: () => void
  onSave: () => void
  saving: boolean
  saveDisabled: boolean
}

export function SettingsHeader({
  agentId,
  agentName,
  status,
  imageUrl,
  myPermissions,
  name,
  onNameChange,
  description,
  onDescriptionChange,
  onBack,
  onRequestDelete,
  onSave,
  saving,
  saveDisabled,
}: SettingsHeaderProps) {
  const t = useTranslations('agent.settings')
  const tc = useTranslations('common')
  const access = useAgentAccess()
  const readOnly = !access.canEdit

  return (
    <header className="moldy-panel-header flex shrink-0 flex-wrap items-center gap-2 px-3 py-2 md:gap-3 md:px-6">
      <Button variant="ghost" size="icon-sm" onClick={onBack} aria-label={t('back')}>
        <ArrowLeftIcon className="size-4" />
      </Button>
      <h1 className="sr-only">{t('title', { name })}</h1>
      <AgentAvatar imageUrl={imageUrl} name={name} size="sm" />
      <div className="flex min-w-0 flex-1 basis-1/2 flex-col gap-0.5 lg:basis-52">
        <Input
          aria-label={t('name')}
          value={name}
          readOnly={readOnly}
          onChange={(e) => onNameChange(e.target.value)}
          className="h-8 rounded-md border-0 bg-transparent px-2 text-lg font-semibold text-ellipsis shadow-none focus:text-clip transition-colors hover:bg-muted/30 focus-visible:bg-muted/40"
          placeholder={t('namePlaceholder')}
        />
        <Input
          aria-label={t('description')}
          value={description}
          readOnly={readOnly}
          onChange={(e) => onDescriptionChange(e.target.value)}
          className="h-7 rounded-md border-0 bg-transparent px-2 text-xs text-ellipsis text-muted-foreground shadow-none focus:text-clip transition-colors hover:bg-muted/30 focus-visible:bg-muted/40"
          placeholder={t('descriptionPlaceholder')}
        />
        {readOnly ? (
          <p role="note" className="px-2 text-xs text-muted-foreground">
            {tc('readOnly')}
          </p>
        ) : null}
      </div>
      <div className="flex w-full flex-wrap items-center gap-1 lg:w-auto lg:gap-3">
        {access.canDelete ? (
          <div className="mr-auto flex items-center gap-2 lg:mr-3 lg:border-r lg:pr-5">
            <StatusChip variant={status} />
            <EmergencyStopButton scope="agent" targetId={agentId} targetName={agentName} />
          </div>
        ) : null}
        {access.canDelete ? (
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<Button variant="ghost" size="icon-sm" aria-label={t('moreActions')} />}
            >
              <MoreHorizontalIcon className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-max">
              <DropdownMenuItem variant="destructive" onClick={onRequestDelete}>
                <Trash2Icon className="size-4" />
                {t('deleteAgent')}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        ) : null}
        {access.canShare ? (
          <ResourceShareButton
            compact
            resourceType="agent"
            resourceId={agentId}
            resourceName={agentName}
            myPermissions={myPermissions}
          />
        ) : null}
        {access.canEdit ? (
          <Button onClick={onSave} disabled={saveDisabled}>
            {saving ? <Loader2Icon className="mr-1 size-4 animate-spin" /> : null}
            {t('save')}
          </Button>
        ) : null}
      </div>
    </header>
  )
}

export function SettingsLoading() {
  return (
    <div className="flex flex-1 flex-col gap-6 overflow-auto p-6">
      <Skeleton className="h-6 w-40" />
      <div className="space-y-4">
        <Skeleton className="h-8 w-full" />
        <Skeleton className="h-8 w-full" />
        <Skeleton className="h-32 w-full" />
      </div>
    </div>
  )
}
