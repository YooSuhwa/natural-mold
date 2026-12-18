'use client'

import { ExecutionTimezoneSection } from '@/features/feature-settings/components/execution-timezone-section'
import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { DialogShell } from '@/components/shared/dialog-shell'
import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { OrganizationFeaturesSection } from '@/features/feature-settings/components/feature-settings-section'
import {
  useArchiveTenantOrganization,
  useOrganizationInfo,
  useRestoreTenantOrganization,
} from '@/lib/hooks/use-organizations'
import type { OrganizationSummary, OrganizationView } from '@/lib/types/organization'
import { orgAccess } from '../lib/access'
import { useOrgErrorMessage } from '../lib/error-message'
import { OrgLimitsSection } from './org-limits-section'
import { OrgPageFrame } from './org-page-frame'
import { DesignScope } from '@/components/ui/design-scope'
import { useOrgSectionSave } from './use-org-section-save'
import { OrgPolicySection } from './org-policy-section'
import { OrgMemoryRecallSection } from './org-memory-recall-section'
import { OrgWebSection } from './org-web-section'
import { OrgResearchSearchSection } from './org-research-search-section'
import { OrgRetentionSection } from './org-retention-section'

export function OrganizationSettingsContent() {
  const t = useTranslations('orgAdmin.settings')
  return (
    <DesignScope value="organization">
      <div className="mx-auto w-full" data-moldy-pilot="organization">
        <OrgPageFrame title={t('title')} description={t('description')}>
          {(organization) => <OrganizationSettingsBody organization={organization} />}
        </OrgPageFrame>
      </div>
    </DesignScope>
  )
}

function OrganizationSettingsBody({ organization }: { organization: OrganizationSummary }) {
  const t = useTranslations('orgAdmin.settings')
  const info = useOrganizationInfo(organization.id)

  if (info.isLoading) return <Skeleton className="h-40 w-full" />
  if (!info.data) {
    return <ApiErrorState error={info.error} onRetry={() => void info.refetch()} />
  }
  const view = info.data
  const access = orgAccess(organization, view.permissions)

  return (
    <div className="space-y-6">
      <RenameSection view={view} canEdit={access.canManagePolicy} />
      <OrgPolicySection view={view} canEdit={access.canManagePolicy} />
      <OrganizationFeaturesSection orgId={view.id} canEdit={access.canManagePolicy} />
      {access.canManagePolicy && <OrgResearchSearchSection orgId={view.id} />}
      {access.canManagePolicy && <OrgWebSection orgId={view.id} />}
      {access.canManagePolicy && <ExecutionTimezoneSection orgId={view.id} />}
      <OrgMemoryRecallSection orgId={view.id} canEdit={access.canManagePolicy} />
      <OrgRetentionSection orgId={view.id} canEdit={access.canManagePolicy} />
      {access.canViewUsage ? (
        <OrgLimitsSection orgId={view.id} canEdit={access.canManagePolicy} />
      ) : null}
      {access.canManagePolicy && !view.is_default ? (
        <SettingsSectionCard title={t('lifecycle.title')} description={t('lifecycle.description')}>
          {view.status === 'archived' ? (
            <RestoreAction view={view} />
          ) : (
            <ArchiveAction view={view} />
          )}
        </SettingsSectionCard>
      ) : null}
    </div>
  )
}

function RenameSection({ view, canEdit }: { view: OrganizationView; canEdit: boolean }) {
  const t = useTranslations('orgAdmin.settings')
  const [draft, setDraft] = useState<{ base: string; value: string } | null>(null)
  const name = canEdit ? (draft?.value ?? view.name) : view.name
  const trimmed = name.trim()
  const dirty = trimmed !== view.name
  const changed = !!draft && view.name !== draft.base
  const save = useOrgSectionSave(view, canEdit, dirty, () => setDraft(null), t('rename.saved'))
  function submit() {
    if (!trimmed || trimmed.length > 200) return
    save.submit(
      { name: trimmed },
      t('review.diff', { field: t('rename.label'), before: view.name, after: trimmed }),
      changed,
    )
  }
  return (
    <SettingsSectionCard title={t('rename.title')} description={t('rename.description')}>
      <div className="space-y-3">
        <FormFieldShell id="org-name" label={t('rename.label')} error={save.error}>
          <Input
            id="org-name"
            value={name}
            maxLength={200}
            disabled={!canEdit || save.busy}
            aria-describedby={save.error ? 'org-name-error' : undefined}
            onChange={(event) =>
              setDraft(
                event.target.value === view.name
                  ? null
                  : { base: draft?.base ?? view.name, value: event.target.value },
              )
            }
          />
        </FormFieldShell>
        {(changed || save.stale) && dirty && (
          <p role="status">
            {t('review.diff', { field: t('rename.label'), before: view.name, after: trimmed })}
          </p>
        )}
        {save.review}
        <p className="text-xs text-muted-foreground">{t('rename.slug', { slug: view.slug })}</p>
        {canEdit ? (
          <Button
            onClick={submit}
            variant="outline"
            disabled={save.busy || !trimmed || trimmed.length > 200 || !dirty}
          >
            {t('rename.submit')}
          </Button>
        ) : (
          <p className="text-xs text-muted-foreground">{t('readOnly')}</p>
        )}
      </div>
    </SettingsSectionCard>
  )
}

function ArchiveAction({ view }: { view: OrganizationView }) {
  const t = useTranslations('orgAdmin.settings.archive')
  const tCommon = useTranslations('orgAdmin.common')
  const errorMessage = useOrgErrorMessage()
  const archive = useArchiveTenantOrganization(view.tenant_id)
  const [open, setOpen] = useState(false)
  const [confirmName, setConfirmName] = useState('')
  const [error, setError] = useState<string | null>(null)

  function close(nextOpen: boolean) {
    setOpen(nextOpen)
    if (!nextOpen) {
      setConfirmName('')
      setError(null)
    }
  }

  function confirm() {
    setError(null)
    archive.mutate(
      { orgId: view.id, data: { confirm_name: confirmName }, updatedAt: view.updated_at },
      {
        onSuccess: () => {
          toast.success(t('done'))
          close(false)
        },
        onError: (err) => setError(errorMessage(err)),
      },
    )
  }

  return (
    <div className="space-y-2">
      <p className="text-sm text-muted-foreground">{t('description')}</p>
      <Button variant="destructive" onClick={() => setOpen(true)}>
        {t('open')}
      </Button>
      <DialogShell open={open} onOpenChange={close} size="sm" height="auto">
        <DialogShell.Header title={t('title')} description={t('confirmDescription')} />
        <DialogShell.Body>
          <FormFieldShell
            id="org-archive-confirm"
            label={t('confirmLabel', { name: view.name })}
            error={error}
          >
            <Input
              id="org-archive-confirm"
              value={confirmName}
              autoComplete="off"
              onChange={(event) => setConfirmName(event.target.value)}
            />
          </FormFieldShell>
        </DialogShell.Body>
        <DialogShell.Footer>
          <Button variant="outline" onClick={() => close(false)}>
            {tCommon('cancel')}
          </Button>
          <Button
            variant="destructive"
            disabled={archive.isPending || confirmName !== view.name}
            onClick={confirm}
          >
            {t('submit')}
          </Button>
        </DialogShell.Footer>
      </DialogShell>
    </div>
  )
}

function RestoreAction({ view }: { view: OrganizationView }) {
  const t = useTranslations('orgAdmin.settings.restore')
  const errorMessage = useOrgErrorMessage()
  const restore = useRestoreTenantOrganization(view.tenant_id)
  const [error, setError] = useState<string | null>(null)
  return (
    <div className="space-y-2">
      <p className="text-sm text-muted-foreground">{t('description')}</p>
      {error ? <p className="text-sm text-status-danger">{error}</p> : null}
      <Button
        disabled={restore.isPending}
        onClick={() =>
          restore.mutate(
            { orgId: view.id, updatedAt: view.updated_at },
            {
              onSuccess: () => toast.success(t('done')),
              onError: (err) => setError(errorMessage(err)),
            },
          )
        }
      >
        {t('submit')}
      </Button>
    </div>
  )
}
