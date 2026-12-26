'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'

import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { CONNECTION_FIELDS, type AgentSettingsField } from '../_lib/agent-settings-draft'

const LABELS: Record<AgentSettingsField, string> = {
  name: 'name',
  description: 'description',
  systemPrompt: 'instruction',
  modelId: 'modelConfig',
  identityMode: 'identity.title',
  fallbackIds: 'modelConfig',
  selectedToolIds: 'toolsSkills.title',
  selectedMcpToolIds: 'toolsSkills.title',
  pinnedToolIds: 'toolsSkills.title',
  pinnedMcpToolIds: 'toolsSkills.title',
  selectedSkillIds: 'toolsSkills.title',
  selectedSubAgentIds: 'subAgents.title',
  requiredLinkIds: 'overlap.required',
  temperature: 'modelConfig',
  topP: 'modelConfig',
  maxTokens: 'modelConfig',
  highReasoning: 'modelConfig',
  selectedMiddlewareTypes: 'middlewares',
  openerQuestions: 'openerTitle',
  runtimePolicy: 'runtimePolicy.title',
  storedMiddlewareConfigs: 'middlewares',
  storedModelParams: 'modelConfig',
}

interface OverlapConfirmDialogProps {
  agentId: string
  overlaps: readonly AgentSettingsField[]
  unsure: readonly AgentSettingsField[]
  shared: boolean
  open: boolean
  onOpenChange: (open: boolean) => void
  onConfirm: () => void
}

export function OverlapConfirmDialog({
  agentId,
  shared,
  open,
  onOpenChange,
  onConfirm,
  ...now
}: OverlapConfirmDialogProps) {
  const t = useTranslations('agent.settings')
  const [asked, setAsked] = useState(now)
  if (open && (asked.overlaps !== now.overlaps || asked.unsure !== now.unsure)) setAsked(now)
  const { overlaps, unsure } = asked
  const onlyUnsure = overlaps.length === 0 && unsure.length > 0
  const labels = new Set((onlyUnsure ? unsure : overlaps).map((field) => t(LABELS[field])))
  const connections = [...overlaps, ...unsure].some((field) => CONNECTION_FIELDS.includes(field))
  return (
    <DeleteConfirmDialog
      destructive={false}
      open={open}
      onOpenChange={onOpenChange}
      title={t(onlyUnsure ? 'overlap.unsureTitle' : 'overlap.title')}
      description={
        <>
          {t(onlyUnsure ? 'overlap.unsureDescription' : 'overlap.description', {
            fields: [...labels].join(', '),
          })}
          {shared && connections ? `\n${t('overlap.hiddenConnections')}` : null}
          {'\n'}
          <a
            className="inline-flex min-h-11 items-center"
            href={`/agents/${agentId}/settings`}
            target="_blank"
            rel="noopener noreferrer"
          >
            {t('overlap.viewSaved')}
          </a>
        </>
      }
      confirmLabel={t('overlap.confirm')}
      onConfirm={onConfirm}
    />
  )
}
