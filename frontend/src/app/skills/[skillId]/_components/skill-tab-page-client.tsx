'use client'
import { InstalledInspection } from '@/components/skill/skill-intake-panel'

import { PermissionsLoadError } from '@/components/shared/permissions-load-error'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { ArrowLeftIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { buttonVariants } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { PackageSkillEditor } from '@/components/skill/skill-detail-package-editor'
import { TextSkillEditor } from '@/components/skill/skill-detail-text-editor'
import { SkillEvaluationTab } from '@/components/skill/skill-evaluation-tab'
import { isEvaluationAccessError } from '@/components/skill/skill-evaluation-messages'
import { SkillHistoryTab } from '@/components/skill/skill-history-tab'
import { ApiError, isSkillHeldError } from '@/lib/api/client'
import { useResourceAccess } from '@/lib/authz/use-resource-access'
import { useSettledError } from '@/lib/hooks/use-settled-error'
import { useIntakeOptions, useInspection } from '@/lib/hooks/use-skill-intakes'
import { useSkill } from '@/lib/hooks/use-skills'
import { cn } from '@/lib/utils'
import type { Skill } from '@/lib/types/skill'

import type { SkillScopedStudioTab } from '../../_lib/skill-studio-tabs'
import { renderSkillReadOnlyTabShell } from './skill-read-only-tab-shell'
import { renderSkillStudioTabShell } from './skill-studio-tab-shell'
import { SkillRevisionSourceViewer } from './skill-revision-source-viewer'
import { SkillSettingsSections } from './skill-settings-sections'

export function SkillTabPageClient({
  skillId,
  tab,
  revisionId = null,
}: {
  readonly skillId: string
  readonly tab: SkillScopedStudioTab
  readonly revisionId?: string | null
}) {
  const t = useTranslations('skill.studio')
  const query = useSkill(skillId)
  const { data: skill, isLoading } = query
  const error = useSettledError(query)
  const { data: inspection } = useIntakeOptions()
  const backLink = (
    <Link href="/skills" className={cn(buttonVariants({ variant: 'outline' }))}>
      <ArrowLeftIcon className="size-4" />
      {t('backToList')}
    </Link>
  )

  if (isLoading && !error) {
    return (
      <div className="moldy-app-surface flex min-h-0 flex-1 overflow-hidden p-3">
        <div className="moldy-panel flex-1 space-y-4 p-6">
          <Skeleton className="h-8 w-64" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      </div>
    )
  }

  if (isSkillHeldError(error)) {
    const waits = !inspection || inspection.mode === 'enforce'
    return (
      <div className="moldy-app-surface flex min-h-0 flex-1 items-center justify-center p-3">
        <div className="moldy-panel max-w-md space-y-3 p-6 text-center">
          <div role="status" className="space-y-3">
            <h1 className="text-heading">{t(waits ? 'skillHeldTitle' : 'skillClosedTitle')}</h1>
            <p className="text-sm text-muted-foreground">
              {t(waits ? 'skillHeldHint' : 'skillClosedHint')}
            </p>
          </div>
          {backLink}
        </div>
      </div>
    )
  }

  if (error instanceof ApiError) {
    return (
      <div className="moldy-app-surface flex min-h-0 flex-1 items-center justify-center p-3">
        <ApiErrorState error={error} resource={{ type: 'skill', id: skillId }}>
          {backLink}
        </ApiErrorState>
      </div>
    )
  }

  if (error || !skill) {
    return (
      <div className="moldy-app-surface flex min-h-0 flex-1 items-center justify-center p-3">
        <div className="moldy-panel max-w-md space-y-3 p-6 text-center">
          <h1 className="text-heading">{t('skillUnavailableTitle')}</h1>
          <p className="text-sm text-muted-foreground">{t('skillUnavailableHint')}</p>
          {backLink}
        </div>
      </div>
    )
  }

  return (
    <div className="moldy-app-surface flex min-h-0 flex-1 overflow-hidden p-3">
      <div className="moldy-panel flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <h1 className="sr-only">{skill.name}</h1>
        <InstalledInspection skillId={skill.id} isOwner={skill.is_owner !== false} />
        <SkillTabBody skill={skill} tab={tab} revisionId={revisionId} />
      </div>
    </div>
  )
}

function SkillTabBody({
  skill,
  tab,
  revisionId,
}: {
  readonly skill: Skill
  readonly tab: SkillScopedStudioTab
  readonly revisionId: string | null
}) {
  const router = useRouter()
  const intake = useIntakeOptions()
  const inspection = useInspection(skill.id)
  const t = useTranslations('skill.intake')
  const access = useResourceAccess('skill', [skill])
  const missingEvaluationAccess =
    tab === 'evaluation' && access.answered && !access.permissionsOf(skill.id)
  const canEdit = !missingEvaluationAccess && access.can(skill, 'can_edit')
  const isOwner = skill.is_owner !== false
  const shell = canEdit ? renderSkillStudioTabShell : renderSkillReadOnlyTabShell
  const keepEvaluationDraft =
    !!access.error &&
    tab === 'evaluation' &&
    canEdit &&
    !!access.permissionsOf(skill.id) &&
    !isEvaluationAccessError(access.error)
  if (access.error && !keepEvaluationDraft) {
    return (
      <div className="flex flex-1 items-center justify-center p-6">
        <PermissionsLoadError error={access.error} onRetry={() => void access.refetch()} />
      </div>
    )
  }

  if (tab === 'evaluation') {
    if (intake.isLoading || (intake.enforced && inspection.isLoading))
      return <Skeleton className="m-4 h-24" />
    if (
      (intake.isError && (!intake.data || isEvaluationAccessError(intake.error))) ||
      (intake.enforced && !['active', 'grace'].includes(inspection.data?.hold_state ?? ''))
    ) {
      return shell({
        body: (
          <p role="status" className="p-4 text-body">
            {t('evaluationHeld')}
          </p>
        ),
        footer: null,
      })
    }
    return shell({
      body: (
        <SkillEvaluationTab
          accessPending={!access.answered}
          canEdit={canEdit}
          onRetryAccess={async () => {
            const { data } = await access.refetch({ throwOnError: true })
            return data?.get(skill.id)?.includes('can_edit') === true
          }}
          slug={skill.slug}
          evaluationMode={
            isOwner &&
            canEdit &&
            intake.enforced &&
            !access.error &&
            !intake.isError &&
            !inspection.isError &&
            intake.data?.evaluation_enabled &&
            !intake.data.stopped
              ? 'quoted'
              : 'disabled'
          }
          skillId={skill.id}
          skillContentHash={skill.content_hash}
          needsCredentialSetup={isOwner && skill.health?.state === 'needs_credentials'}
          onOpenCredentials={() => router.push(`/skills/${skill.id}/settings`)}
        />
      ),
      footer: null,
    })
  }
  if (tab === 'versions') {
    return <SkillHistoryTab skillId={skill.id}>{shell}</SkillHistoryTab>
  }
  if (tab === 'settings') {
    return renderSkillStudioTabShell({
      body: (
        <SkillSettingsSections
          skill={skill}
          canEdit={canEdit}
          canShare={access.can(skill, 'can_share')}
          canDelete={access.can(skill, 'can_delete')}
        />
      ),
      footer: null,
    })
  }
  if (revisionId) {
    return <SkillRevisionSourceViewer key={revisionId} skillId={skill.id} revisionId={revisionId} />
  }
  if (skill.kind === 'text') {
    return <TextSkillEditor skillId={skill.id}>{shell}</TextSkillEditor>
  }
  return (
    <PackageSkillEditor skillId={skill.id} readOnly={!canEdit}>
      {shell}
    </PackageSkillEditor>
  )
}
