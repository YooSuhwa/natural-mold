'use client'

import { useCanPublishMarketplace } from '@/components/marketplace/use-marketplace-publish'
import { useState, type ReactNode } from 'react'
import { useRouter } from 'next/navigation'
import { Download, Trash2, UploadCloud } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { useApiErrorMessage } from '@/components/shared/api-error-state'
import { PublicationBadge } from '@/components/marketplace/badges/publication-badge'
import { Button } from '@/components/ui/button'
import { PublishWizard } from '@/components/marketplace/publish-wizard'
import { SkillCredentialBindingsPanel } from '@/components/skill/skill-credential-bindings-panel'
import { SkillRequirementsPanel } from './skill-requirements-panel'
import { SkillMetadataTab } from '@/components/skill/skill-metadata-tab'
import type { SkillDetailTabSlots } from '@/components/skill/skill-detail-tab-shell'
import { ApprovalDefaultControl } from '@/features/tool-approval/components/approval-default-control'
import {
  getSkillExportUrl,
  useDeleteSkill,
  useSetSkillApprovalDefault,
} from '@/lib/hooks/use-skills'
import type { ToolApprovalToolV1 } from '@/lib/types/runtime-policy'
import type { Skill } from '@/lib/types/skill'

export function SkillSettingsSections({
  skill,
  canEdit = true,
  canShare = true,
  canDelete = true,
}: {
  readonly skill: Skill
  readonly canEdit?: boolean
  readonly canShare?: boolean
  readonly canDelete?: boolean
}) {
  const t = useTranslations('skill.studio.settings')
  const dialog = useTranslations('skill.detailDialog')
  const actions = useTranslations('skill.actions')
  const common = useTranslations('common')
  const router = useRouter()
  const removeSkill = useDeleteSkill()
  const approvalDefault = useSetSkillApprovalDefault()
  const ta = useTranslations('toolApproval.default')
  const errorMessage = useApiErrorMessage()
  const canPublish = useCanPublishMarketplace()
  const isOwner = skill.is_owner !== false
  const [publishOpen, setPublishOpen] = useState(false)
  const [confirmingDelete, setConfirmingDelete] = useState(false)

  async function handleDelete() {
    try {
      await removeSkill.mutateAsync(skill.id)
      toast.success(dialog('deleted'))
      router.push('/skills')
    } catch (error) {
      toast.error(
        errorMessage(error, error instanceof Error ? error.message : dialog('deleteFailed')),
      )
    }
  }

  async function handleApprovalDefault(value: ToolApprovalToolV1 | null) {
    try {
      await approvalDefault.mutateAsync({ id: skill.id, value })
    } catch (error) {
      toast.error(errorMessage(error, ta('saveFailed')))
    }
  }

  return (
    <div className="mx-auto w-full max-w-3xl space-y-8">
      {canEdit ? null : (
        <p role="note" className="text-xs text-muted-foreground">
          {common('readOnly')}
        </p>
      )}
      <fieldset disabled={!canEdit} className="contents" data-testid="skill-settings-editable">
        <SettingsSection title={t('metadataTitle')}>
          <SkillMetadataTab skill={skill}>{renderSettingsSectionSlots}</SkillMetadataTab>
        </SettingsSection>

        {canEdit && (
          <SettingsSection title={t('requirements.title')}>
            <SkillRequirementsPanel id={skill.id} />
          </SettingsSection>
        )}
        <SettingsSection title={t('credentialsTitle')}>
          {isOwner ? (
            <SkillCredentialBindingsPanel
              skillId={skill.id}
              emptyFallback={
                <div className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">
                  {dialog('credentialsEmpty')}
                </div>
              }
            />
          ) : (
            <p className="text-sm text-muted-foreground">{t('credentialsOwnerOnly')}</p>
          )}
        </SettingsSection>
      </fieldset>

      {canEdit ? (
        <SettingsSection title={t('approvalTitle')}>
          <ApprovalDefaultControl
            id={`skill-${skill.id}`}
            label={ta('skillLabel')}
            noneLabel={ta('none')}
            value={skill.approval_default}
            onChange={handleApprovalDefault}
          />
        </SettingsSection>
      ) : null}

      <SettingsSection title={t('actionsTitle')}>
        <div className="flex flex-wrap items-center gap-2">
          {!canShare || !canPublish ? null : !skill.publication_summary?.state ||
            skill.publication_summary.state === 'not_published' ? (
            isOwner && (
              <Button type="button" variant="outline" onClick={() => setPublishOpen(true)}>
                <UploadCloud className="size-4" />
                {actions('publish')}
              </Button>
            )
          ) : (
            <PublicationBadge summary={skill.publication_summary} />
          )}
          {skill.kind === 'package' ? (
            <Button
              variant="outline"
              render={
                <a
                  href={getSkillExportUrl(skill.id)}
                  download
                  aria-label={dialog('exportPackage')}
                />
              }
            >
              <Download className="size-4" />
              {dialog('exportPackage')}
            </Button>
          ) : null}
          {canDelete ? (
            <Button
              type="button"
              variant="ghost"
              className="ml-auto text-status-danger-text hover:bg-status-danger-bg hover:text-status-danger-text"
              onClick={() => setConfirmingDelete(true)}
            >
              <Trash2 className="size-4" />
              {dialog('deleteSkill')}
            </Button>
          ) : null}
        </div>
        <p className="text-xs text-muted-foreground">
          {t('deleteHint', { count: skill.used_by_count })}
        </p>
      </SettingsSection>

      <PublishWizard
        skill={publishOpen ? skill : null}
        open={publishOpen}
        onOpenChange={(open) => setPublishOpen(open)}
      />
      <DeleteConfirmDialog
        open={confirmingDelete}
        onOpenChange={(open) => {
          if (!open) setConfirmingDelete(false)
        }}
        title={t('deleteTitle', { name: skill.name })}
        description={t('deleteDescription', { count: skill.used_by_count })}
        confirmLabel={dialog('deleteSkill')}
        isPending={removeSkill.isPending}
        onConfirm={handleDelete}
      />
    </div>
  )
}

function SettingsSection({
  title,
  children,
}: {
  readonly title: string
  readonly children: ReactNode
}) {
  return (
    <section className="space-y-3">
      <h2 className="text-sm font-semibold">{title}</h2>
      {children}
    </section>
  )
}

function renderSettingsSectionSlots(slots: SkillDetailTabSlots): ReactNode {
  return (
    <>
      {slots.body}
      <div className="flex items-center justify-end gap-2">{slots.footer}</div>
      {slots.overlay ?? null}
    </>
  )
}
