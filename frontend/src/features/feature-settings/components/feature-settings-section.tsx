'use client'

import { useId } from 'react'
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
import { useOfficeInstalled } from '@/lib/hooks/use-office-installed'
import type {
  FeatureRow,
  FeatureSettingsView,
  LimitRow,
  SettingValue,
  WorkspaceReadiness,
} from '@/lib/types/feature-settings'
import { formatDisplayDateTime } from '@/lib/utils/display-format'
import { type AdminLayer, OTHER_BLOCK, settingBlock } from '../lib/setting-block'
import {
  EffectiveSwitch,
  KNOWN_FEATURES,
  SettingBlockNote,
  useFeatureLabel,
} from './setting-block-note'

type Layer = AdminLayer
const INSTALLATION_LIMITS = new Set([
  'chat.workspace.idle_seconds',
  'chat.workspace.retention_seconds',
])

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
  const readOnlyId = useId()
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
      description={
        canEdit ? (
          t(`description.${layer}`)
        ) : (
          <SettingBlockNote id={readOnlyId} block={{ kind: 'read_only', layer }} />
        )
      }
    >
      {query.isLoading ? (
        <Skeleton className="h-20 w-full" />
      ) : view ? (
        <div className="space-y-4">
          {view.features.map((row) => (
            <FeatureField
              key={row.key}
              row={row}
              workspace={row.key === 'chat.workspace' ? view.workspace : null}
              layer={layer}
              canEdit={canEdit}
              saving={save.isPending}
              readOnlyId={readOnlyId}
              onChange={change}
            />
          ))}
          {(view.limits ?? []).map((row) => (
            <LimitField
              key={row.key}
              row={row}
              layer={layer}
              canEdit={canEdit}
              saving={save.isPending}
              readOnlyId={readOnlyId}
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

interface RowAccess {
  layer: Layer
  canEdit: boolean
  saving: boolean
  readOnlyId: string
}

function OfficeAvailability() {
  const t = useTranslations('featureSettings')
  const office = useOfficeInstalled(true)
  if (office.isPending || (!office.isError && office.data)) return null
  return <span data-testid="office-unavailable">{t('status.officeUnavailable')}</span>
}

function FeatureField({
  row,
  workspace,
  layer,
  canEdit,
  saving,
  readOnlyId,
  onChange,
}: RowAccess & {
  row: FeatureRow
  workspace?: WorkspaceReadiness | null
  onChange: (key: string, value: boolean | null) => void
}) {
  const t = useTranslations('featureSettings')
  const label = useFeatureLabel()(row.key)
  const noteId = useId()
  const disabled = !canEdit || saving
  const enrolledGoal =
    layer === 'organization' &&
    row.key === 'chat.goals' &&
    row.stored === null &&
    row.value === true
  const canToggle = row.allowed_above || enrolledGoal
  const block = settingBlock(row, layer, canEdit) ?? (canToggle ? null : OTHER_BLOCK)
  const checked =
    layer === 'organization' && row.blocked_by === 'company' && row.stored !== null
      ? row.stored
      : row.own && canToggle

  return (
    <FormFieldShell
      label={label}
      description={
        <span className="flex flex-col items-start gap-1">
          {KNOWN_FEATURES.has(row.key) ? <span>{t(`features.${row.key}.description`)}</span> : null}
          <EffectiveSwitch state={row} />
          {row.key === 'projects.rooms.office' && row.value ? <OfficeAvailability /> : null}
          {block ? (
            <SettingBlockNote id={noteId} block={block} testId={`feature-${row.key}-reason`} />
          ) : null}
          {workspace ? (
            <span data-testid="feature-chat.workspace-readiness">
              {t(`workspaceReadiness.${workspace.readiness}`, {
                count: workspace.approved_packages,
              })}
            </span>
          ) : null}
          {row.stored !== null && !disabled ? (
            <Button
              size="sm"
              variant="ghost"
              className="h-auto px-0 py-0 text-xs"
              onClick={() => onChange(row.key, null)}
            >
              {t(row.key === 'chat.workspace' ? 'reset.default' : `reset.${layer}`)}
            </Button>
          ) : null}
        </span>
      }
      layout="inline"
      className="rounded-lg border border-border/70 bg-background p-3"
    >
      <Switch
        aria-label={label}
        aria-describedby={block ? noteId : canEdit ? undefined : readOnlyId}
        checked={checked}
        disabled={disabled || !canToggle}
        onCheckedChange={(checked) => onChange(row.key, checked)}
        data-testid={`feature-${row.key}`}
      />
    </FormFieldShell>
  )
}

function LimitField({
  row,
  layer,
  canEdit,
  saving,
  readOnlyId,
  onChange,
}: RowAccess & {
  row: LimitRow
  onChange: (key: string, value: string | null) => void
}) {
  const t = useTranslations('featureSettings')
  const featureLabel = useFeatureLabel()
  const label = featureLabel(row.key)
  const id = `feature-limit-${row.key}`
  const noteId = useId()
  const appliesTo = row.applies_to ?? []
  const inactive = row.active === false
  const block = inactive ? (settingBlock(row, layer, canEdit) ?? OTHER_BLOCK) : null

  return (
    <FormFieldShell
      id={id}
      label={label}
      description={
        <span className="flex flex-col items-start gap-1">
          {KNOWN_FEATURES.has(row.key) ? <span>{t(`features.${row.key}.description`)}</span> : null}
          {appliesTo.length > 0 ? (
            <span data-testid={`limit-${row.key}-applies-to`}>
              {t('limits.appliesTo', { features: appliesTo.map(featureLabel).join(', ') })}
            </span>
          ) : null}
          <span data-testid={`limit-${row.key}-applied`}>
            {t(inactive ? 'limits.notInUse' : 'limits.applied', { value: String(row.value) })}
          </span>
          {block ? (
            <SettingBlockNote id={noteId} block={block} testId={`limit-${row.key}-reason`} />
          ) : null}
        </span>
      }
      className="rounded-lg border border-border/70 bg-background p-3"
    >
      <select
        id={id}
        className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
        aria-describedby={block ? noteId : canEdit ? undefined : readOnlyId}
        disabled={!canEdit || saving || inactive}
        value={row.stored ?? ''}
        onChange={(event) => onChange(row.key, event.target.value || null)}
        data-testid={`limit-${row.key}`}
      >
        <option value="">
          {t(
            INSTALLATION_LIMITS.has(row.key)
              ? 'limits.inherit.operator'
              : `limits.inherit.${layer}`,
          )}
        </option>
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
