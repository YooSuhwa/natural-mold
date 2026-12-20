'use client'

import { InfoIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { useMySetting } from '@/lib/hooks/use-feature-settings'
import type { SettingState } from '@/lib/types/feature-settings'
import { cn } from '@/lib/utils'
import { type SettingBlock, settingBlock } from '../lib/setting-block'

export const KNOWN_FEATURES = new Set([
  'projects.rooms',
  'projects.rooms.office',
  'projects.rooms.profile_photos',
  'projects.rooms.max_assignments',
  'projects.rooms.max_concurrent_runs',
  'projects.rooms.max_runs',
  'projects.rooms.max_auto_runs',
  'projects.rooms.max_elapsed_seconds',
  'projects.rooms.max_request_cost_usd',
  'projects.rooms.max_spend_usd',
  'projects.rooms.allow_unmeasured_cost',
  'chat.execution_contract',
  'chat.moldy_main',
  'chat.steer',
  'chat.past_conversations',
  'chat.goals',
  'chat.goals.max_followups',
  'chat.goals.max_no_progress',
  'chat.goals.max_cost_usd',
  'chat.workspace',
  'chat.workspace.idle_seconds',
  'chat.workspace.retention_seconds',
  'chat.work_notifications',
  'chat.conversation_messages',
  'agents.team_parent',
  'agents.team_peer',
  'agents.async_subagents',
  'agents.async_subagents.user_started',
  'agents.async_subagents.child_instructions',
  'agents.async_subagents.max_concurrent',
  'agents.async_subagents.max_open',
  'agents.async_subagents.max_minutes',
  'agents.async_subagents.parent_auto_runs',
])

export function useFeatureLabel() {
  const t = useTranslations('featureSettings')
  return (key: string) => (KNOWN_FEATURES.has(key) ? t(`features.${key}.label`) : key)
}

export function useMySettingBlock(key: string, screen: 'user' | 'agent'): SettingBlock | null {
  const setting = useMySetting(key)
  return setting ? settingBlock(setting, screen) : null
}

function useSettingBlockText() {
  const t = useTranslations('featureSettings')
  const nav = useTranslations('appSettings.nav')
  const featureLabel = useFeatureLabel()
  return (block: SettingBlock): string => {
    switch (block.kind) {
      case 'operator':
        return t('unavailable.operator', { feature: featureLabel(block.feature) })
      case 'here':
        return t('unavailable.here', { feature: featureLabel(block.feature) })
      case 'here_admin':
        return t(`unavailable.hereAdmin.${block.layer}`, { feature: featureLabel(block.feature) })
      case 'above':
        return t(`unavailable.above.${block.layer}`, {
          feature: featureLabel(block.feature),
          screen: nav(block.layer === 'company' ? 'companyPolicies' : 'organizationSettings'),
          section: t('title'),
        })
      case 'requires':
        return t('unavailable.requires', { feature: featureLabel(block.feature) })
      case 'read_only':
        return t(`unavailable.readOnly.${block.layer}`)
      case 'other':
        return t('unavailable.other')
    }
  }
}

export function SettingBlockNote({
  id,
  block,
  className,
  testId,
}: {
  id: string
  block: SettingBlock
  className?: string
  testId?: string
}) {
  const text = useSettingBlockText()
  return (
    <span
      id={id}
      data-testid={testId}
      className={cn('flex items-start gap-1 text-muted-foreground', className)}
    >
      <InfoIcon className="mt-0.5 size-3.5 shrink-0" aria-hidden />
      <span>{text(block)}</span>
    </span>
  )
}

export function EffectiveSwitch({
  state,
}: {
  state: SettingState & { stored?: boolean | string | null }
}) {
  const t = useTranslations('featureSettings')
  const layer = state.blocked_by ?? state.source
  return (
    <span className="block text-xs text-muted-foreground" data-testid={`effective-${state.key}`}>
      {t('status.applied', {
        value: t(state.value ? 'history.on' : 'history.off'),
        layer: t(`status.${layer}`),
      })}
      {typeof state.stored === 'boolean' && state.stored !== state.value ? (
        <span className="block">
          {t('status.saved', { value: t(state.stored ? 'history.on' : 'history.off') })}
        </span>
      ) : null}
    </span>
  )
}
