'use client'

import { useId, useState, type ReactNode } from 'react'
import { BrainIcon, InfoIcon, Loader2Icon, SaveIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select'
import { ApiError } from '@/lib/api/client'
import { useAgentMemorySettings, useUpdateAgentMemorySettings } from '@/lib/hooks/use-memory'
import type {
  AgentMemoryPolicyOverride,
  AgentMemoryScopesOverride,
  AgentMemorySettings,
  AgentMemorySettingsUpdate,
  AgentTriggerMemoryPolicyOverride,
  CompanyRecordsCeiling,
} from '@/lib/types'
import { cn } from '@/lib/utils'

const EDITABLE_KEYS = [
  'memory_policy_override',
  'memory_scopes_override',
  'trigger_memory_policy_override',
] as const

/**
 * Whether the company lets this agent store new memories as `override` (D3-b): `inherit`
 * and `off` only follow or narrow, `ask` needs the company to reach at least "approve",
 * `auto` needs it to reach "auto".
 */
function overrideAllowed(
  override: AgentMemoryPolicyOverride,
  ceiling: CompanyRecordsCeiling,
): boolean {
  if (override === 'auto') return ceiling === 'auto'
  if (override === 'ask') return ceiling !== 'off'
  return true
}

interface AgentMemorySettingsSectionProps {
  agentId: string
}

export function AgentMemorySettingsSection({ agentId }: AgentMemorySettingsSectionProps) {
  const t = useTranslations('agent.settings.memory')
  const { data, isLoading } = useAgentMemorySettings(agentId)

  if (isLoading || !data) {
    return (
      <section className="rounded-lg border px-4 py-3">
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2Icon className="size-4 animate-spin" aria-hidden />
          {t('loading')}
        </div>
      </section>
    )
  }

  return <AgentMemorySettingsForm key={JSON.stringify(data)} agentId={agentId} settings={data} />
}

function AgentMemorySettingsForm({
  agentId,
  settings,
}: {
  agentId: string
  settings: AgentMemorySettings
}) {
  const t = useTranslations('agent.settings.memory')
  const update = useUpdateAgentMemorySettings(agentId)
  const [draft, setDraft] = useState<AgentMemorySettings>(settings)
  const dirty = JSON.stringify(draft) !== JSON.stringify(settings)
  // A server or mock without the field predates D3-b, which allowed every override.
  const ceiling: CompanyRecordsCeiling = settings.company_records_ceiling ?? 'auto'
  const writeNoteId = useId()
  const writeOptions = (['inherit', 'off', 'ask', 'auto'] as const).map((value) => ({
    value,
    label: t(`writePolicyOptions.${value}`),
    disabled: !overrideAllowed(value, ceiling),
  }))
  // Only a stored value can be out of range: the chooser never offers a wider one.
  const writeNote = !overrideAllowed(draft.memory_policy_override, ceiling)
    ? 'notApplied'
    : writeOptions.some((option) => option.disabled)
      ? 'blocked'
      : null

  async function handleSave() {
    // Send only what changed: an untouched stored override the company has since narrowed
    // would otherwise be refused along with the change the person did make.
    const changes: AgentMemorySettingsUpdate = {}
    for (const key of EDITABLE_KEYS) {
      if (draft[key] !== settings[key]) Object.assign(changes, { [key]: draft[key] })
    }
    try {
      await update.mutateAsync(changes)
      toast.success(t('toast.saved'))
    } catch (error) {
      if (error instanceof ApiError && error.code === 'AGENT_MEMORY_OVERRIDE_EXCEEDS_COMPANY') {
        toast.error(t('companyCeiling.exceeds'))
        return
      }
      toast.error(error instanceof Error ? error.message : t('toast.saveFailed'))
    }
  }

  return (
    <section className="rounded-lg border px-4 py-3" data-testid="agent-memory-settings">
      <div className="mb-3 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-sm font-medium">
            <BrainIcon className="size-4 text-muted-foreground" aria-hidden />
            {t('title')}
          </div>
          <div className="mt-0.5 text-xs leading-5 text-muted-foreground">{t('description')}</div>
        </div>
      </div>

      <div className="space-y-3">
        <PanelSelect
          label={t('writePolicy')}
          testId="agent-memory-write-policy"
          value={draft.memory_policy_override}
          options={writeOptions}
          note={
            writeNote ? (
              <span
                id={writeNoteId}
                data-testid="agent-memory-write-policy-ceiling-note"
                className={cn(
                  'flex items-start gap-1 text-xs leading-5 text-muted-foreground',
                  writeNote === 'notApplied' && 'text-status-warn',
                )}
              >
                <InfoIcon className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                <span>{t(`companyCeiling.${writeNote}`)}</span>
              </span>
            ) : null
          }
          noteId={writeNote ? writeNoteId : undefined}
          onChange={(value) =>
            setDraft((prev) => ({
              ...prev,
              memory_policy_override: value as AgentMemoryPolicyOverride,
            }))
          }
        />
        <PanelSelect
          label={t('scopePolicy')}
          testId="agent-memory-scope-policy"
          value={draft.memory_scopes_override}
          options={(['inherit', 'agent_only', 'user_and_agent'] as const).map((value) => ({
            value,
            label: t(`scopeOptions.${value}`),
          }))}
          onChange={(value) =>
            setDraft((prev) => ({
              ...prev,
              memory_scopes_override: value as AgentMemoryScopesOverride,
            }))
          }
        />
        <PanelSelect
          label={t('triggerPolicy')}
          testId="agent-memory-trigger-policy"
          value={draft.trigger_memory_policy_override}
          options={(['inherit', 'off', 'auto'] as const).map((value) => ({
            value,
            label: t(`triggerOptions.${value}`),
          }))}
          onChange={(value) =>
            setDraft((prev) => ({
              ...prev,
              trigger_memory_policy_override: value as AgentTriggerMemoryPolicyOverride,
            }))
          }
        />
      </div>

      <div className="mt-3 flex justify-end">
        <Button
          type="button"
          size="sm"
          onClick={handleSave}
          disabled={!dirty || update.isPending}
          data-testid="agent-memory-settings-save"
        >
          {update.isPending ? (
            <Loader2Icon className="size-4 animate-spin" aria-hidden />
          ) : (
            <SaveIcon className="size-4" aria-hidden />
          )}
          {t('save')}
        </Button>
      </div>
    </section>
  )
}

function PanelSelect({
  label,
  testId,
  value,
  options,
  note,
  noteId,
  onChange,
}: {
  label: string
  testId: string
  value: string
  options: Array<{ value: string; label: string; disabled?: boolean }>
  /** Why some options cannot be chosen, shown under the control. */
  note?: ReactNode
  noteId?: string
  onChange: (value: string) => void
}) {
  const selected = options.find((option) => option.value === value)
  return (
    <div className="space-y-1.5">
      <div className="text-xs font-medium text-muted-foreground">{label}</div>
      <Select value={value} onValueChange={(next) => next && onChange(next)}>
        <SelectTrigger
          className="w-full"
          aria-describedby={noteId}
          data-testid={`${testId}-trigger`}
        >
          <span className="truncate">{selected?.label ?? value}</span>
        </SelectTrigger>
        <SelectContent>
          {options.map((option) => (
            <SelectItem
              key={option.value}
              value={option.value}
              disabled={option.disabled}
              data-testid={`${testId}-option-${option.value}`}
            >
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {note}
    </div>
  )
}
