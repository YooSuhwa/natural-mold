'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { CompanyFeaturesSection } from '@/features/feature-settings/components/feature-settings-section'
import { useOrgErrorMessage } from '@/features/organizations/lib/error-message'
import { useTenantPolicies, useUpdateTenantPolicies } from '@/lib/hooks/use-tenant-admin'
import { useTenantModels } from '@/lib/hooks/use-tenant-catalog'
import type {
  ModelRefusalRetry,
  ModelRefusalRetryMode,
  TenantPolicies,
  TenantPublishPolicy,
} from '@/lib/types/tenant-admin'
import { CompanyAdminGate, type CompanyScope } from './company-admin-gate'
import { CompanyExecutionFields } from './company-execution-fields'
import { CompanyPublicationRequests } from './company-publication-requests'

const PUBLISH_POLICIES: readonly TenantPublishPolicy[] = ['disabled', 'open', 'approval']
const REFUSAL_RETRY_MODES: readonly ModelRefusalRetryMode[] = [
  'off',
  'same_provider',
  'allowed_providers',
]
const MIN_RETENTION = 90
const MAX_RETENTION = 3650

/** S05 "정책" and "공개 승인": company members read, company admins edit and decide. */
export function CompanyPoliciesContent() {
  const t = useTranslations('orgAdmin.companySettings.policies')
  return (
    <CompanyAdminGate title={t('title')} description={t('description')}>
      {(scope) => <PoliciesBody scope={scope} />}
    </CompanyAdminGate>
  )
}

function PoliciesBody({ scope }: { scope: CompanyScope }) {
  const policies = useTenantPolicies(scope.tenantId)
  if (policies.isLoading) return <Skeleton className="h-32 w-full" />
  if (!policies.data) {
    return <ApiErrorState error={policies.error} onRetry={() => void policies.refetch()} />
  }
  return (
    <div className="space-y-4">
      <PolicyForm key={policies.data.updated_at} scope={scope} policies={policies.data} />
      <CompanyFeaturesSection tenantId={scope.tenantId} canEdit={scope.isAdmin} />
      {scope.isAdmin && policies.data.marketplace_tenant_publish === 'approval' ? (
        <CompanyPublicationRequests tenantId={scope.tenantId} />
      ) : null}
    </div>
  )
}

function PolicyForm({ scope, policies }: { scope: CompanyScope; policies: TenantPolicies }) {
  const t = useTranslations('orgAdmin.companySettings.policies')
  const errorMessage = useOrgErrorMessage()
  const update = useUpdateTenantPolicies(scope.tenantId)
  const [publish, setPublish] = useState(policies.marketplace_tenant_publish)
  const [retention, setRetention] = useState(String(policies.audit_retention_days))
  const [pendingDelete, setPendingDelete] = useState<{ audit: number; guardrail: number } | null>(
    null,
  )
  const [refusalRetry, setRefusalRetry] = useState<ModelRefusalRetry>(policies.model_refusal_retry)
  const [execution, setExecution] = useState(policies.execution)
  const executionDirty = JSON.stringify(execution) !== JSON.stringify(policies.execution)
  const limit = execution?.schedules_max_per_user
  const executionValid =
    !execution ||
    (execution.timezone.trim().length > 0 &&
      (limit == null || (Number.isSafeInteger(limit) && limit >= 1)))
  const days = Number(retention)
  const retentionValid = Number.isInteger(days) && days >= MIN_RETENTION && days <= MAX_RETENTION
  // The server keeps only the providers of `allowed_providers`, in sorted order.
  const retry: ModelRefusalRetry = {
    mode: refusalRetry.mode,
    providers: refusalRetry.mode === 'allowed_providers' ? [...refusalRetry.providers].sort() : [],
  }
  const retryDirty =
    retry.mode !== policies.model_refusal_retry.mode ||
    retry.providers.join(',') !== policies.model_refusal_retry.providers.join(',')
  const retryValid = retry.mode !== 'allowed_providers' || retry.providers.length > 0
  const dirty =
    publish !== policies.marketplace_tenant_publish ||
    days !== policies.audit_retention_days ||
    retryDirty ||
    executionDirty
  const readOnly = !scope.isAdmin

  function save(confirm: boolean) {
    update.mutate(
      {
        data: {
          marketplace_tenant_publish: publish,
          audit_retention_days: days,
          ...(retryDirty ? { model_refusal_retry: retry } : {}),
          ...(executionDirty ? { execution } : {}),
          confirm,
        },
        version: policies.updated_at,
      },
      {
        onSuccess: (result) => {
          if (result.preview && !confirm) {
            setPendingDelete({
              audit: result.preview.audit_events,
              guardrail: result.preview.guardrail_events ?? 0,
            })
            return
          }
          setPendingDelete(null)
          toast.success(t('saved'))
        },
        onError: (err) => toast.error(errorMessage(err)),
      },
    )
  }

  return (
    <SettingsSectionCard
      title={t('sectionTitle')}
      description={readOnly ? t('readOnly') : t('sectionDescription')}
    >
      <div className="space-y-5">
        <fieldset className="space-y-2">
          <legend className="moldy-ui-label text-foreground">{t('publish.label')}</legend>
          <p className="text-sm text-muted-foreground">{t('publish.description')}</p>
          <div className="flex flex-wrap gap-2">
            {PUBLISH_POLICIES.map((option) => (
              <Button
                key={option}
                size="sm"
                variant={publish === option ? 'default' : 'outline'}
                aria-pressed={publish === option}
                disabled={readOnly}
                onClick={() => setPublish(option)}
              >
                {t(`publish.${option}`)}
              </Button>
            ))}
          </div>
        </fieldset>
        <FormFieldShell
          id="audit-retention"
          label={t('retention.label')}
          description={t('retention.description', { min: MIN_RETENTION, max: MAX_RETENTION })}
          error={retentionValid ? null : t('retention.invalid')}
        >
          <Input
            id="audit-retention"
            type="number"
            min={MIN_RETENTION}
            max={MAX_RETENTION}
            value={retention}
            disabled={readOnly}
            onChange={(event) => setRetention(event.target.value)}
          />
        </FormFieldShell>
        <fieldset className="space-y-2">
          <legend className="moldy-ui-label text-foreground">{t('refusalRetry.label')}</legend>
          <p className="text-sm text-muted-foreground">{t('refusalRetry.description')}</p>
          <div className="flex flex-wrap gap-2">
            {REFUSAL_RETRY_MODES.map((option) => (
              <Button
                key={option}
                size="sm"
                variant={refusalRetry.mode === option ? 'default' : 'outline'}
                aria-pressed={refusalRetry.mode === option}
                disabled={readOnly}
                onClick={() => setRefusalRetry((prev) => ({ ...prev, mode: option }))}
              >
                {t(`refusalRetry.${option}`)}
              </Button>
            ))}
          </div>
          {refusalRetry.mode === 'allowed_providers' ? (
            <RefusalRetryProviders
              tenantId={scope.tenantId}
              selected={refusalRetry.providers}
              readOnly={readOnly}
              onChange={(providers) => setRefusalRetry((prev) => ({ ...prev, providers }))}
            />
          ) : null}
        </fieldset>
        {execution && (
          <CompanyExecutionFields value={execution} onChange={setExecution} readOnly={readOnly} />
        )}
        {readOnly ? null : (
          <Button
            disabled={
              !dirty || !retentionValid || !retryValid || !executionValid || update.isPending
            }
            onClick={() => save(false)}
          >
            {t('save')}
          </Button>
        )}
      </div>
      <DeleteConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => (open ? undefined : setPendingDelete(null))}
        title={t('confirmTitle')}
        description={t('confirmDescription', {
          count: pendingDelete?.audit ?? 0,
          guardrail: pendingDelete?.guardrail ?? 0,
        })}
        confirmLabel={t('confirm')}
        isPending={update.isPending}
        onConfirm={() => save(true)}
      />
    </SettingsSectionCard>
  )
}

/** The providers of the company's models; a refused request may only go to one of these. */
function RefusalRetryProviders({
  tenantId,
  selected,
  readOnly,
  onChange,
}: {
  tenantId: string
  selected: string[]
  readOnly: boolean
  onChange: (providers: string[]) => void
}) {
  const t = useTranslations('orgAdmin.companySettings.policies')
  const models = useTenantModels(tenantId)
  const providers = Array.from(
    new Set([...(models.data?.items ?? []).map((model) => model.provider), ...selected]),
  ).sort()

  if (providers.length === 0) {
    return <p className="text-sm text-muted-foreground">{t('refusalRetry.providersEmpty')}</p>
  }
  return (
    <div className="space-y-2">
      <p className="text-sm text-muted-foreground">{t('refusalRetry.providersLabel')}</p>
      <div className="flex flex-wrap gap-x-4 gap-y-2">
        {providers.map((provider) => (
          <label key={provider} className="flex items-center gap-2 text-sm text-foreground">
            <Checkbox
              aria-label={provider}
              checked={selected.includes(provider)}
              data-testid={`refusal-retry-provider-${provider}`}
              disabled={readOnly}
              onCheckedChange={(checked) =>
                onChange(
                  checked ? [...selected, provider] : selected.filter((name) => name !== provider),
                )
              }
            />
            {provider}
          </label>
        ))}
      </div>
    </div>
  )
}
