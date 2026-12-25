'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { CpuIcon, SettingsIcon } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { useAgentAccess } from '@/components/agent/agent-access-context'
import { ModelKeyNote } from '@/components/agent/model-key-note'
import { useModels } from '@/lib/hooks/use-models'
import { ModelDialog } from '../dialogs/model-dialog'
import type { Agent } from '@/lib/types'

interface SectionModelProps {
  modelId: string
  onModelIdChange: (v: string) => void
  onModelSaved?: (agent: Agent) => void
  temperature: number
  onTemperatureChange: (v: number) => void
  topP: number
  onTopPChange: (v: number) => void
  maxTokens: number
  onMaxTokensChange: (v: number) => void
  highReasoning: boolean
  onHighReasoningChange: (value: boolean) => void
  onReset: () => void
  fallbackIds?: string[]
  onFallbackIdsChange?: (ids: string[]) => void
}

export function SectionModel(props: SectionModelProps) {
  const t = useTranslations('agent.settings')
  const [open, setOpen] = useState(false)
  const { canEdit } = useAgentAccess()
  const { data: models } = useModels()

  const current = models?.find((m) => m.id === props.modelId)
  const summary = current?.display_name ?? t('modelPlaceholder')
  const fallbackCount = props.fallbackIds?.length ?? 0

  return (
    <>
      <div className="flex items-center justify-between rounded-lg border px-4 py-3">
        <div className="flex min-w-0 items-center gap-2">
          <CpuIcon className="size-4 text-muted-foreground" />
          <span className="shrink-0 text-sm font-medium">{t('model')}</span>
          <span className="truncate text-sm text-muted-foreground">{summary}</span>
          {fallbackCount > 0 && (
            <span
              className="moldy-status-surface moldy-status-warn rounded-md px-1.5 py-0.5 text-xs font-medium"
              data-testid="section-model-fallback-badge"
            >
              +{fallbackCount} fallback
            </span>
          )}
        </div>
        {canEdit ? (
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={() => setOpen(true)}
            aria-label={t('modelConfig')}
          >
            <SettingsIcon className="size-4" />
          </Button>
        ) : null}
      </div>
      {open ? null : (
        <ModelKeyNote models={models} modelId={props.modelId} onSaved={props.onModelSaved} />
      )}
      <ModelDialog open={open} onOpenChange={setOpen} {...props} />
    </>
  )
}
