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
import { ApiError } from '@/lib/api/errors'
import {
  useConversationGateSettings,
  useGateSummary,
  useUpdateConversationGateSettings,
} from '@/lib/hooks/use-guardrails'
import type {
  ConversationGatePreferences,
  ConversationGateSettings,
  ConversationGateSurface,
} from '@/lib/types/guardrails'
import { useGuardrailErrorMessage } from '../lib/labels'
import { ConversationGateEntities } from './conversation-gate-entities'
import { GateSummaryPanel } from './gate-summary-panel'
import { ConversationGatePreviewPanel } from './conversation-gate-preview'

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
          key={`${tenantId}-${isAdmin}`}
          tenantId={tenantId}
          isAdmin={isAdmin}
          settings={settings.data}
          reload={() => settings.refetch({ throwOnError: true })}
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
  'room_ingress',
  'room_output',
  'other_web',
  'slack_dm',
  'slack_channel',
  'agent_api',
]

function Choice<T extends string>({
  label,
  choices,
  blocked,
  value,
  disabled,
  onChange,
  describe,
}: {
  label: string
  choices: readonly T[]
  blocked?: T
  value: T
  disabled: boolean
  onChange: (value: T) => void
  describe: (value: T) => string
}) {
  return (
    <fieldset disabled={disabled} className="space-y-1.5">
      <legend className="text-xs">{label}</legend>
      <div className="flex flex-wrap gap-1.5">
        {choices.map((choice) => (
          <Button
            key={choice}
            disabled={choice === blocked}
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
  reload,
}: {
  tenantId: string
  isAdmin: boolean
  settings: ConversationGateSettings
  reload: () => Promise<unknown>
}) {
  const t = useTranslations('guardrails.conversationGate')
  const errorMessage = useGuardrailErrorMessage()
  const update = useUpdateConversationGateSettings(tenantId)
  const summary = useGateSummary(tenantId, isAdmin)
  const [edit, setEdit] = useState<{
    base: ConversationGateSettings
    draft: ConversationGatePreferences
  } | null>(null)
  const base = edit?.base ?? settings
  const draft = edit?.draft ?? settings.configured
  const pendingReview =
    summary.data?.review_required ??
    (base.configured.web_mode === 'observe' && base.configured.display_restriction === 'none')
  const blockEnforcement =
    base.configured.web_mode !== 'enforce' &&
    pendingReview &&
    (!summary.isSuccess || !summary.data.can_enforce)
  const versionConflict =
    base.updated_at !== settings.updated_at ||
    (update.error instanceof ApiError && update.error.code === 'stale_version')
  const disabled = !isAdmin || update.isPending
  const supportsOverrides = Array.isArray(settings.supported_entities)
  const observingEntity = Object.values(draft.entity_actions ?? {}).includes('observe')
  const pendingPublication = settings.effective.web_ingress === 'pending'
  function setDraft(next: ConversationGatePreferences) {
    const changed =
      next.web_mode !== base.configured.web_mode ||
      next.display_restriction !== base.configured.display_restriction ||
      next.on_detection !== base.configured.on_detection ||
      next.required_detector !== base.configured.required_detector ||
      next.output_hold !== base.configured.output_hold ||
      next.prohibit_original !== base.configured.prohibit_original ||
      base.supported_entities?.some(
        (entity) => next.entity_actions[entity] !== base.configured.entity_actions[entity],
      )
    setEdit(changed || versionConflict ? { base, draft: next } : null)
  }
  async function reloadSettings() {
    try {
      await reload()
      setEdit(null)
      update.reset()
    } catch (error) {
      toast.error(errorMessage(error))
    }
  }
  async function save() {
    try {
      await update.mutateAsync({ data: draft, version: base.updated_at })
      setEdit(null)
      toast.success(t('saved'))
    } catch (error) {
      toast.error(errorMessage(error))
    }
  }
  return (
    <div className="space-y-5">
      {isAdmin &&
        (summary.isLoading ? (
          <Skeleton className="h-20 w-full" />
        ) : summary.isSuccess ? (
          <GateSummaryPanel summary={summary.data} />
        ) : (
          <ApiErrorState error={summary.error} onRetry={() => void summary.refetch()} />
        ))}
      <div className="space-y-3">
        <h3 className="text-sm font-semibold">{t('configured')}</h3>
        <Choice
          label={t('webMode')}
          choices={['off', 'observe', 'enforce'] as const}
          value={draft.web_mode}
          blocked={blockEnforcement ? 'enforce' : undefined}
          disabled={disabled}
          describe={(mode) => t(`mode.${mode}`)}
          onChange={(web_mode) =>
            setDraft({
              ...draft,
              web_mode,
              display_restriction: web_mode === 'enforce' ? 'protected' : draft.display_restriction,
              entity_actions:
                web_mode === 'enforce' && pendingReview && !draft.prohibit_original
                  ? { PERSON: 'observe', ADDRESS: 'observe', ...draft.entity_actions }
                  : draft.entity_actions,
              prohibit_original: web_mode === 'enforce' && draft.prohibit_original,
            })
          }
        />
        {draft.web_mode === 'observe' && draft.display_restriction && (
          <Choice
            label={t('display.title')}
            choices={['none', 'protected'] as const}
            value={draft.display_restriction}
            disabled={disabled}
            describe={(restriction) => t(`display.${restriction}`)}
            onChange={(display_restriction) => setDraft({ ...draft, display_restriction })}
          />
        )}
        <Choice
          label={t('onDetection')}
          choices={['redact', 'block'] as const}
          value={draft.on_detection}
          disabled={disabled}
          describe={(action) => t(`action.${action}`)}
          onChange={(on_detection) => setDraft({ ...draft, on_detection })}
        />
        {supportsOverrides && (
          <>
            <Choice
              label={t('outputHold')}
              choices={['progressive', 'complete'] as const}
              value={draft.output_hold}
              disabled={disabled}
              describe={(hold) => t(`hold.${hold}`)}
              onChange={(output_hold) => setDraft({ ...draft, output_hold })}
            />
            <ConversationGateEntities
              supported={settings.supported_entities}
              actions={draft.entity_actions}
              prohibitOriginal={draft.prohibit_original}
              disabled={disabled}
              onChange={(entity_actions) => setDraft({ ...draft, entity_actions })}
            />
          </>
        )}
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
          description={t(observingEntity ? 'observationRetentionHint' : 'prohibitOriginalHint')}
          layout="inline"
        >
          <Switch
            id="gate-prohibit-original"
            aria-describedby="gate-prohibit-original-description"
            checked={draft.prohibit_original}
            disabled={disabled || draft.web_mode !== 'enforce' || observingEntity}
            onCheckedChange={(prohibit_original) => setDraft({ ...draft, prohibit_original })}
          />
        </FormFieldShell>
        {isAdmin && supportsOverrides ? (
          <ConversationGatePreviewPanel
            key={`${settings.policy_version}-${settings.effective.web_ingress}-${settings.effective.web_output}-${settings.required_detector_ready}`}
            tenantId={tenantId}
            draft={draft}
          />
        ) : null}
        {isAdmin ? (
          <>
            {versionConflict && (
              <div className="space-y-2">
                <p role="alert" className="text-sm text-status-warn">
                  {t('conflict')}
                </p>
                <Button variant="outline" onClick={() => void reloadSettings()}>
                  {t('reload')}
                </Button>
              </div>
            )}
            <Button
              disabled={
                (!edit && !pendingPublication) ||
                update.isPending ||
                versionConflict ||
                (draft.web_mode === 'enforce' && blockEnforcement)
              }
              onClick={() => void save()}
            >
              {pendingPublication && !edit ? t('publish') : t('save')}
            </Button>
          </>
        ) : null}
      </div>
      <div className="space-y-2">
        <h3 className="text-sm font-semibold">{t('effective')}</h3>
        <dl className="divide-y divide-border">
          {SURFACES.filter((surface) => surface in settings.effective).map((surface) => (
            <div
              key={surface}
              className="flex flex-wrap items-baseline justify-between gap-2 py-1.5 text-sm"
            >
              <dt>{t(`surface.${surface}`)}</dt>
              <dd>
                {settings.effective[surface] === 'paused' &&
                settings.required_detector_ready === false &&
                (surface === 'web_ingress' || surface === 'web_output')
                  ? t('detectorPaused')
                  : surface === 'web_output' && settings.effective[surface] === 'paused'
                    ? t('outputPaused')
                    : t(`status.${settings.effective[surface]}`)}
              </dd>
            </div>
          ))}
        </dl>
        <p className="text-xs break-all text-muted-foreground">
          {t('policyVersion', { version: settings.policy_version })}
        </p>
      </div>
    </div>
  )
}
