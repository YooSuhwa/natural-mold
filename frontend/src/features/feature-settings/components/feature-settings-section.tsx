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
import type {
  FeatureRow,
  FeatureSettingsView,
  LimitRow,
  SettingValue,
} from '@/lib/types/feature-settings'
import { formatDisplayDateTime } from '@/lib/utils/display-format'

/** Feature keys the screens have copy for; an unknown key is shown by its key. */
const KNOWN = new Set([
  'chat.steer',
  'chat.past_conversations',
  'chat.goals',
  'chat.work_notifications',
  'chat.conversation_messages',
  'agents.async_subagents',
  'agents.async_subagents.user_started',
  'agents.async_subagents.max_concurrent',
  'agents.async_subagents.max_open',
  'agents.async_subagents.max_minutes',
  'agents.async_subagents.parent_auto_runs',
])
const REASONS = new Set(['operator_stop', 'company_off', 'organization_off', 'user_off'])
/** `requires:<key>`: the switch is off because the feature it depends on is off. */
const REQUIRES = 'requires:'

function useFeatureLabel() {
  const t = useTranslations('featureSettings')
  return (key: string) => (KNOWN.has(key) ? t(`features.${key}.label`) : key)
}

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

  function change(key: string, value: SettingValue | null) {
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
          {(view.limits ?? []).map((row) => (
            <LimitField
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
  const featureLabel = useFeatureLabel()
  const known = KNOWN.has(row.key)
  const label = featureLabel(row.key)
  // The switch shows what this layer itself says; a layer above that has it off is the reason.
  const blocked = row.value === false && row.blocked_by !== null && row.blocked_by !== layer
  // A missing dependency is the reason at every layer, this one included.
  const needed =
    row.value === false && row.reason?.startsWith(REQUIRES)
      ? row.reason.slice(REQUIRES.length)
      : null
  const reason = needed
    ? t('reason.requires', { feature: featureLabel(needed) })
    : !blocked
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
        checked={row.own && row.allowed_above}
        disabled={disabled || !row.allowed_above}
        onCheckedChange={(checked) => onChange(row.key, checked)}
        data-testid={`feature-${row.key}`}
      />
    </FormFieldShell>
  )
}

/** A count or a number of minutes this layer picks from a list, or leaves to the layer above. */
function LimitField({
  row,
  layer,
  disabled,
  onChange,
}: {
  row: LimitRow
  layer: Layer
  disabled: boolean
  onChange: (key: string, value: string | null) => void
}) {
  const t = useTranslations('featureSettings')
  const label = useFeatureLabel()(row.key)
  const id = `feature-limit-${row.key}`

  return (
    <FormFieldShell
      id={id}
      label={label}
      description={
        <span className="flex flex-col items-start gap-1">
          {KNOWN.has(row.key) ? <span>{t(`features.${row.key}.description`)}</span> : null}
          <span data-testid={`limit-${row.key}-applied`}>
            {t('limits.applied', { value: String(row.value) })}
          </span>
        </span>
      }
      className="rounded-lg border border-border/70 bg-background p-3"
    >
      <select
        id={id}
        className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
        disabled={disabled}
        value={row.stored ?? ''}
        onChange={(event) => onChange(row.key, event.target.value || null)}
        data-testid={`limit-${row.key}`}
      >
        <option value="">{t(`limits.inherit.${layer}`)}</option>
        {row.stored !== null && !row.choices.includes(row.stored) ? (
          <option value={row.stored} disabled>
            {row.stored}
          </option>
        ) : null}
        {row.choices.map((choice) => (
          <option key={choice} value={choice}>
            {choice}
          </option>
        ))}
      </select>
    </FormFieldShell>
  )
}

function FeatureHistory({ view }: { view: FeatureSettingsView }) {
  const t = useTranslations('featureSettings')
  const featureLabel = useFeatureLabel()
  const locale = useLocale()
  if (view.history.length === 0) return null
  const state = (value: SettingValue | null) =>
    value === null
      ? t('history.inherit')
      : typeof value === 'string'
        ? value
        : value
          ? t('history.on')
          : t('history.off')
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
              feature: featureLabel(change.key),
              before: state(change.before),
              after: state(change.after),
            })}
          </li>
        ))}
      </ul>
    </details>
  )
}
