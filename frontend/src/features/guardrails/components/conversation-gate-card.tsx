'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import {
  useConversationGateSettings,
  useUpdateConversationGateSettings,
} from '@/lib/hooks/use-guardrails'
import type { ConversationGateSettings, ConversationGateSurface } from '@/lib/types/guardrails'
import { useGuardrailErrorMessage } from '../lib/labels'

export function ConversationGateCard({
  tenantId,
  isAdmin,
}: {
  tenantId: string
  isAdmin: boolean
}) {
  const settings = useConversationGateSettings(tenantId)
  const t = useTranslations('guardrails.conversationGate')
  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      {settings.isLoading ? (
        <Skeleton className="h-24 w-full" />
      ) : settings.isSuccess ? (
        <ConversationGateForm
          key={`${tenantId}-${settings.data.updated_at}`}
          tenantId={tenantId}
          isAdmin={isAdmin}
          settings={settings.data}
        />
      ) : (
        <ApiErrorState error={settings.error} onRetry={() => void settings.refetch()} />
      )}
    </SettingsSectionCard>
  )
}

const SURFACES: ConversationGateSurface[] = [
  'web_ingress',
  'web_output',
  'other_web',
  'slack_dm',
  'slack_channel',
  'agent_api',
]

function Choice<T extends string>({
  label,
  choices,
  value,
  disabled,
  onChange,
  describe,
}: {
  label: string
  choices: readonly T[]
  value: T
  disabled: boolean
  onChange: (value: T) => void
  describe: (value: T) => string
}) {
  return (
    <fieldset disabled={disabled} className="space-y-1.5">
      <legend className="moldy-ui-label">{label}</legend>
      <div className="flex flex-wrap gap-1.5">
        {choices.map((choice) => (
          <Button
            key={choice}
            size="sm"
            variant={value === choice ? 'default' : 'outline'}
            aria-pressed={value === choice}
            onClick={() => onChange(choice)}
          >
            {describe(choice)}
          </Button>
        ))}
      </div>
    </fieldset>
  )
}

function ConversationGateForm({
  tenantId,
  isAdmin,
  settings,
}: {
  tenantId: string
  isAdmin: boolean
  settings: ConversationGateSettings
}) {
  const t = useTranslations('guardrails.conversationGate')
  const errorMessage = useGuardrailErrorMessage()
  const update = useUpdateConversationGateSettings(tenantId)
  const [draft, setDraft] = useState(settings.configured)
  const disabled = !isAdmin || update.isPending
  const pendingPublication = settings.effective.web_ingress === 'pending'
  const dirty =
    draft.web_mode !== settings.configured.web_mode ||
    draft.on_detection !== settings.configured.on_detection ||
    draft.required_detector !== settings.configured.required_detector ||
    draft.prohibit_original !== settings.configured.prohibit_original
  async function save() {
    try {
      await update.mutateAsync({ data: draft, version: settings.updated_at })
      toast.success(t('saved'))
    } catch (error) {
      toast.error(errorMessage(error))
    }
  }
  return (
    <div className="space-y-5">
      <div className="space-y-3">
        <h3 className="text-sm font-semibold">{t('configured')}</h3>
        <Choice
          label={t('webMode')}
          choices={['off', 'observe', 'enforce'] as const}
          value={draft.web_mode}
          disabled={disabled}
          describe={(mode) => t(`mode.${mode}`)}
          onChange={(web_mode) =>
            setDraft({
              ...draft,
              web_mode,
              prohibit_original: web_mode === 'enforce' && draft.prohibit_original,
            })
          }
        />
        <Choice
          label={t('onDetection')}
          choices={['redact', 'block'] as const}
          value={draft.on_detection}
          disabled={disabled}
          describe={(action) => t(`action.${action}`)}
          onChange={(on_detection) => setDraft({ ...draft, on_detection })}
        />
        <Choice
          label={t('requiredDetector')}
          choices={['common', 'kr_model'] as const}
          value={draft.required_detector}
          disabled={disabled}
          describe={(detector) => t(`detector.${detector}`)}
          onChange={(required_detector) => setDraft({ ...draft, required_detector })}
        />
        <FormFieldShell
          id="gate-prohibit-original"
          label={t('prohibitOriginal')}
          description={t('prohibitOriginalHint')}
          layout="inline"
        >
          <Switch
            id="gate-prohibit-original"
            aria-describedby="gate-prohibit-original-description"
            checked={draft.prohibit_original}
            disabled={disabled || draft.web_mode !== 'enforce'}
            onCheckedChange={(prohibit_original) => setDraft({ ...draft, prohibit_original })}
          />
        </FormFieldShell>
        {isAdmin ? (
          <Button
            disabled={(!dirty && !pendingPublication) || update.isPending}
            onClick={() => void save()}
          >
            {pendingPublication && !dirty ? t('publish') : t('save')}
          </Button>
        ) : null}
      </div>
      <div className="space-y-2">
        <h3 className="text-sm font-semibold">{t('effective')}</h3>
        <dl className="divide-y divide-border">
          {SURFACES.map((surface) => (
            <div
              key={surface}
              className="flex flex-wrap items-baseline justify-between gap-2 py-1.5 text-sm"
            >
              <dt>{t(`surface.${surface}`)}</dt>
              <dd>{t(`status.${settings.effective[surface]}`)}</dd>
            </div>
          ))}
        </dl>
        <p className="moldy-ui-caption break-all text-muted-foreground">
          {t('policyVersion', { version: settings.policy_version })}
        </p>
      </div>
    </div>
  )
}
