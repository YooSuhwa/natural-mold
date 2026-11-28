'use client'

import { useLocale, useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import { useOrgErrorMessage } from '@/features/organizations/lib/error-message'
import {
  type FeatureWrite,
  useCompanyFeatures,
  useOrganizationFeatures,
  useSaveCompanyFeature,
  useSaveOrganizationFeature,
} from '@/lib/hooks/use-feature-settings'
import type { FeatureRow, FeatureSettingsView } from '@/lib/types/feature-settings'
import { formatDisplayDateTime } from '@/lib/utils/display-format'

/** Feature keys the screens have copy for; an unknown key is shown by its key. */
const KNOWN = new Set(['chat.steer'])
const REASONS = new Set(['operator_stop', 'company_off', 'organization_off', 'user_off'])

type Layer = 'company' | 'organization'

interface FeatureQuery {
  data: FeatureSettingsView | undefined
  error: unknown
  isLoading: boolean
  refetch: () => unknown
}

interface FeatureSave {
  isPending: boolean
  mutate: (
    write: FeatureWrite,
    options: { onSuccess: () => void; onError: (error: unknown) => void },
  ) => void
}

/** "기능": which registered features the company allows. */
export function CompanyFeaturesSection({
  tenantId,
  canEdit,
}: {
  tenantId: string
  canEdit: boolean
}) {
  const query = useCompanyFeatures(tenantId)
  const save = useSaveCompanyFeature(tenantId)
  return <FeatureSection layer="company" query={query} save={save} canEdit={canEdit} />
}

/** "기능": which of the company's allowed features this organization uses. */
export function OrganizationFeaturesSection({
  orgId,
  canEdit,
}: {
  orgId: string
  canEdit: boolean
}) {
  const query = useOrganizationFeatures(orgId)
  const save = useSaveOrganizationFeature(orgId)
  return <FeatureSection layer="organization" query={query} save={save} canEdit={canEdit} />
}

function FeatureSection({
  layer,
  query,
  save,
  canEdit,
}: {
  layer: Layer
  query: FeatureQuery
  save: FeatureSave
  canEdit: boolean
}) {
  const t = useTranslations('featureSettings')
  const errorMessage = useOrgErrorMessage()
  const view = query.data

  function change(key: string, value: boolean | null) {
    if (!view) return
    save.mutate(
      { key, value, version: view.updated_at },
      {
        onSuccess: () => toast.success(t('saved')),
        onError: (error) => toast.error(errorMessage(error)),
      },
    )
  }

  return (
    <SettingsSectionCard
      title={t('title')}
      description={canEdit ? t(`description.${layer}`) : t('readOnly')}
    >
      {query.isLoading ? (
        <Skeleton className="h-20 w-full" />
      ) : view ? (
        <div className="space-y-4">
          {view.features.map((row) => (
            <FeatureField
              key={row.key}
              row={row}
              layer={layer}
              disabled={!canEdit || save.isPending}
              onChange={change}
            />
          ))}
          <FeatureHistory view={view} />
        </div>
      ) : (
        <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
      )}
    </SettingsSectionCard>
  )
}

function FeatureField({
  row,
  layer,
  disabled,
  onChange,
}: {
  row: FeatureRow
  layer: Layer
  disabled: boolean
  onChange: (key: string, value: boolean | null) => void
}) {
  const t = useTranslations('featureSettings')
  const known = KNOWN.has(row.key)
  const label = known ? t(`features.${row.key}.label`) : row.key
  // What this layer itself says; a layer above that turned it off is the reason shown.
  const own = row.stored ?? (row.blocked_by === layer ? false : row.allowed_above)
  const blocked = row.value === false && row.blocked_by !== null && row.blocked_by !== layer
  const reason = !blocked
    ? null
    : row.reason && REASONS.has(row.reason)
      ? t(`reason.${row.reason}`)
      : t('reason.other')

  return (
    <FormFieldShell
      label={label}
      description={
        <span className="flex flex-col items-start gap-1">
          {known ? <span>{t(`features.${row.key}.description`)}</span> : null}
          {reason ? <span data-testid={`feature-${row.key}-reason`}>{reason}</span> : null}
          {row.stored !== null && !disabled ? (
            <Button
              size="sm"
              variant="ghost"
              className="h-auto px-0 py-0 text-xs"
              onClick={() => onChange(row.key, null)}
            >
              {t(`reset.${layer}`)}
            </Button>
          ) : null}
        </span>
      }
      layout="inline"
      className="rounded-lg border border-border/70 bg-background p-3"
    >
      <Switch
        aria-label={label}
        checked={own && row.allowed_above}
        disabled={disabled || !row.allowed_above}
        onCheckedChange={(checked) => onChange(row.key, checked)}
        data-testid={`feature-${row.key}`}
      />
    </FormFieldShell>
  )
}

function FeatureHistory({ view }: { view: FeatureSettingsView }) {
  const t = useTranslations('featureSettings')
  const locale = useLocale()
  if (view.history.length === 0) return null
  const state = (value: boolean | null) =>
    value === null ? t('history.inherit') : value ? t('history.on') : t('history.off')
  return (
    <details className="text-sm text-muted-foreground">
      <summary className="cursor-pointer">{t('history.title')}</summary>
      <ul className="mt-2 space-y-1">
        {view.history.map((change) => (
          <li key={`${change.at}-${change.key}`}>
            {t('history.entry', {
              at: formatDisplayDateTime(change.at, {
                locale,
                format: { dateStyle: 'medium', timeStyle: 'short' },
              }),
              actor: change.actor_email ?? t('history.unknownActor'),
              feature: KNOWN.has(change.key) ? t(`features.${change.key}.label`) : change.key,
              before: state(change.before),
              after: state(change.after),
            })}
          </li>
        ))}
      </ul>
    </details>
  )
}
