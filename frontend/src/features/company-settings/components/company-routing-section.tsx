'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Skeleton } from '@/components/ui/skeleton'
import { formatCostUsd } from '@/components/usage/format'
import { useOrgErrorMessage } from '@/features/organizations/lib/error-message'
import { useTenantModelRouting } from '@/lib/hooks/use-tenant-catalog'
import type {
  ModelRoutingSummary,
  ModelRoutingView,
  RoutingSettings,
} from '@/lib/types/tenant-admin'

const selectClass = 'h-9 w-full rounded-md border border-input bg-background px-3 text-sm'
const modes = ['off', 'observe', 'on'] as const
const roles = ['light_model_id', 'heavy_model_id', 'classifier_model_id'] as const
const tiers = ['light', 'standard', 'strong'] as const
const reasons = [
  'no_text',
  'long_text',
  'same_conversation',
  'attachment',
  'hard_words',
  'short_text',
  'classifier',
  'classifier_failed',
  'classifier_unavailable',
  'classifier_blocked',
  'undecided',
] as const

export function CompanyRoutingSection({ tenantId }: { tenantId: string }) {
  const { policy, summary, save } = useTenantModelRouting(tenantId)
  if (policy.isLoading) return <Skeleton className="h-32 w-full" />
  if (!policy.data)
    return <ApiErrorState error={policy.error} onRetry={() => void policy.refetch()} />
  return (
    <RoutingForm key={policy.data.updated_at} policy={policy.data} save={save}>
      {summary.data ? (
        <Summary summary={summary.data} />
      ) : summary.isLoading ? (
        <Skeleton className="h-16 w-full" />
      ) : (
        <ApiErrorState error={summary.error} onRetry={() => void summary.refetch()} />
      )}
    </RoutingForm>
  )
}

function RoutingForm({
  policy,
  save,
  children,
}: {
  policy: ModelRoutingView
  save: ReturnType<typeof useTenantModelRouting>['save']
  children: React.ReactNode
}) {
  const t = useTranslations('orgAdmin.companySettings.routing')
  const errorMessage = useOrgErrorMessage()
  const [draft, setDraft] = useState<RoutingSettings>(() => ({
    mode: policy.mode,
    org_ids: policy.org_ids,
    light_model_id: policy.light_model_id,
    heavy_model_id: policy.heavy_model_id,
    classifier_model_id: policy.classifier_model_id,
  }))
  const { mode, org_ids: selected } = draft
  const targets = selected ?? policy.organizations.map((org) => org.id)
  const candidates = policy.models.filter(
    (model) => targets.length > 0 && targets.every((id) => model.org_ids.includes(id)),
  )
  const valid =
    mode === 'off' ||
    ((draft.light_model_id || draft.heavy_model_id) &&
      roles.every((role) => !draft[role] || candidates.some(({ id }) => id === draft[role])))
  const dirty =
    mode !== policy.mode ||
    (mode !== 'off' &&
      (roles.some((role) => policy[role] !== draft[role]) ||
        selected?.join() !== policy.org_ids?.join()))

  function submit() {
    save.mutate(
      { data: mode === 'off' ? { mode } : draft, version: policy.updated_at },
      {
        onSuccess: () => toast.success(t('saved')),
        onError: (error) => toast.error(errorMessage(error)),
      },
    )
  }

  return (
    <SettingsSectionCard
      title={t('title')}
      description={t('description')}
      actions={
        <Button size="sm" disabled={!valid || !dirty || save.isPending} onClick={submit}>
          {t('save')}
        </Button>
      }
    >
      <fieldset className="space-y-4" disabled={save.isPending}>
        <FormFieldShell id="routing-mode" label={t('mode')} description={t(`hint.${mode}`)}>
          <select
            id="routing-mode"
            className={selectClass}
            value={mode}
            onChange={(e) =>
              setDraft({ ...draft, mode: modes.find((v) => v === e.target.value) ?? mode })
            }
          >
            {modes.map((item) => (
              <option key={item} value={item}>
                {t(`modes.${item}`)}
              </option>
            ))}
          </select>
        </FormFieldShell>
        {mode !== 'off' && (
          <>
            <fieldset className="flex flex-wrap gap-3 text-sm">
              <legend className="mb-2 font-medium">{t('organizations')}</legend>
              <label className="inline-flex items-center gap-2">
                <Checkbox
                  checked={selected === null}
                  onCheckedChange={(checked) =>
                    setDraft({ ...draft, org_ids: checked ? null : [] })
                  }
                />
                {t('all')}
              </label>
              {selected &&
                policy.organizations.map(({ id, name }) => (
                  <label className="inline-flex items-center gap-2" key={id}>
                    <Checkbox
                      checked={selected.includes(id)}
                      onCheckedChange={(checked) =>
                        setDraft({
                          ...draft,
                          org_ids: checked
                            ? [...selected, id]
                            : selected.filter((org) => id !== org),
                        })
                      }
                    />
                    {name}
                  </label>
                ))}
            </fieldset>
            <div className="grid gap-3 @2xl:grid-cols-3">
              {roles.map((role) => {
                const unavailable = draft[role] && !candidates.some(({ id }) => id === draft[role])
                return (
                  <FormFieldShell key={role} id={role} label={t(`roles.${role}`)}>
                    <select
                      id={role}
                      className={selectClass}
                      value={draft[role] ?? ''}
                      onChange={(e) => setDraft({ ...draft, [role]: e.target.value || null })}
                    >
                      <option value="">
                        {role === 'classifier_model_id' ? t('noClassifier') : t('useAgent')}
                      </option>
                      {unavailable && (
                        <option disabled value={draft[role] ?? ''}>
                          {t('unavailable')}
                        </option>
                      )}
                      {candidates.map(({ id, name, provider }) => (
                        <option key={id} value={id}>
                          {name} · {provider}
                        </option>
                      ))}
                    </select>
                  </FormFieldShell>
                )
              })}
            </div>
            <p className="text-xs text-muted-foreground">
              {targets.length === 0
                ? t('chooseOrg')
                : !candidates.length
                  ? t('noModels')
                  : t('selectionHint')}
            </p>
            <p className="text-xs text-muted-foreground">{t('rollout')}</p>
          </>
        )}
      </fieldset>
      {children}
    </SettingsSectionCard>
  )
}

function Summary({ summary }: { summary: ModelRoutingSummary }) {
  const t = useTranslations('orgAdmin.companySettings.routing')
  return (
    <div className="mt-4 space-y-3 border-t pt-4">
      <h3 className="text-sm font-medium">{t('summary', { count: summary.runs })}</h3>
      {summary.runs > 0 && (
        <div className="grid gap-3 @2xl:grid-cols-3">
          {tiers.map((tier) => {
            const items = summary.by_tier.filter((item) => item.tier === tier)
            const runs = items.reduce((sum, item) => sum + item.runs, 0)
            return (
              <div className="space-y-1" key={tier}>
                <p className="text-sm font-medium tabular-nums">
                  {t(`tier.${tier}`)} · {Math.round((1000 * runs) / summary.runs) / 10}%
                </p>
                {items.map(({ reason, runs }) => {
                  const key = reasons.find((value) => reason.split(':')[0] === value) ?? 'other'
                  return (
                    <p className="text-xs text-muted-foreground" key={reason}>
                      {t(`reason.${key}`)} · {t('runs', { count: runs })}
                      {reason.endsWith(':model_unavailable') && ` (${t('unavailable')})`}
                    </p>
                  )
                })}
              </div>
            )
          })}
        </div>
      )}
      <p className="text-sm tabular-nums">
        {summary.priced_runs
          ? t(summary.saved_usd < 0 ? 'additionalCost' : 'savedCost', {
              cost: formatCostUsd(Math.abs(summary.saved_usd)),
              count: summary.priced_runs,
            })
          : t('noEstimate')}
        {' · '}
        {t('classifierCost', { cost: formatCostUsd(summary.classifier_usd) })}
      </p>
    </div>
  )
}
