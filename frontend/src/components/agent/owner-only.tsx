'use client'

import type { ReactNode } from 'react'
import { LockIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { useAgentAccess } from '@/components/agent/agent-access-context'
import type { Model } from '@/lib/types/model'

export function useOwnerOnly(setting: string): boolean {
  return useAgentAccess().ownerOnly.has(setting)
}

function modelRoute(model: Model) {
  return `${model.provider} ${(model.base_url ?? '').replace(/\/+$/, '')}`
}

export function OwnerKeyModelNote({
  models,
  modelId,
}: {
  models: readonly Model[] | undefined
  modelId: string
}) {
  const t = useTranslations('agent.settings.ownerOnly')
  const { ownerKeyModelId } = useAgentAccess()
  const chosen = models?.find((model) => model.id === modelId)
  const current = models?.find((model) => model.id === ownerKeyModelId)
  if (!chosen || !current || modelRoute(chosen) === modelRoute(current)) return null
  return (
    <p role="alert" className="text-xs text-destructive">
      {t('modelKey', { provider: current.provider })}
    </p>
  )
}

export function OwnerOnlyNote() {
  const t = useTranslations('agent.settings.ownerOnly')
  return (
    <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
      <LockIcon className="size-3.5 shrink-0" aria-hidden />
      {t('note')}
    </p>
  )
}

export function OwnerOnlySection({ setting, children }: { setting: string; children: ReactNode }) {
  if (!useOwnerOnly(setting)) return children
  return (
    <fieldset disabled className="flex min-w-0 flex-col gap-2">
      <OwnerOnlyNote />
      {children}
    </fieldset>
  )
}
