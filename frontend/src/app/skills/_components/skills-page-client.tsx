'use client'
import { SkillIntakes } from '@/components/skill/skill-intake-panel'

import { PermissionsLoadError } from '@/components/shared/permissions-load-error'
import { useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import { BookOpen, Plus } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/shared/empty-state'
import { SearchFilterBar } from '@/components/shared/search-filter-bar'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { useSkillListState } from './use-skill-list-state'
import { ResourcePage, ResourcePanel } from '@/components/shared/resource-layout'
import { useBuilderSessionLauncher } from '@/lib/hooks/use-skill-builder'
import { useSession } from '@/lib/auth/session'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { useSkills } from '@/lib/hooks/use-skills'
import { useCapability } from '@/lib/hooks/use-resource-permissions'
import { useResourceAccess } from '@/lib/authz/use-resource-access'
import {
  ALL_SKILL_FILTER,
  filterSkillList,
  SKILL_STATE_FILTERS,
  type SkillKindFilter,
  type SkillStateFilter,
} from '@/lib/skill-state-filters'
import type { Skill } from '@/lib/types/skill'
import { SkillListTable } from './skill-list-table'
import { SkillPageDialogs } from './skill-page-dialogs'
import { SkillStateFilterChips } from './skill-state-filter-chips'

type CreateTab = 'chat' | 'text' | 'package'
type SkillTab = SkillKindFilter

const SKILL_TABS: readonly SkillTab[] = [ALL_SKILL_FILTER, 'text', 'package']

export function SkillsPageClient() {
  const session = useSession()
  const organization = useActiveOrganization()
  const userId = session.isSuccess ? (session.data?.id ?? null) : null
  const organizationId = organization.isSuccess
    ? (organization.activeOrganization?.id ?? null)
    : null
  const scopeError = session.isError ? session : organization.isError ? organization : null
  return (
    <SkillList
      key={userId && organizationId ? JSON.stringify([userId, organizationId]) : null}
      userId={userId}
      organizationId={organizationId}
      scopeError={scopeError}
    />
  )
}

function SkillList({
  userId,
  organizationId,
  scopeError,
}: {
  userId: string | null
  organizationId: string | null
  scopeError: { error: unknown; refetch: () => Promise<unknown> } | null
}) {
  const t = useTranslations('skill')
  const router = useRouter()
  const launcher = useBuilderSessionLauncher()
  const [createOpen, setCreateOpen] = useState(false)
  const [createTab, setCreateTab] = useState<CreateTab>('chat')
  const { view, update, input, setInput, setComposing, remember, reset } = useSkillListState(
    userId,
    organizationId,
  )
  const { kind: activeTab, state: stateFilter } = view
  const normalizedSearch = view.search.trim().toLowerCase()
  const { data: skills, isLoading, isError, error, refetch, isFetching } = useSkills()
  const [publishSkill, setPublishSkill] = useState<Skill | null>(null)

  function openCreate(tab: CreateTab) {
    setCreateTab(tab)
    setCreateOpen(true)
  }

  function openDetail(id: string) {
    router.push(`/skills/${id}/source`)
  }

  function openBuilderCreate(request: string) {
    void launcher.startCreate(request)
  }

  function openBuilderImprove(skillId: string) {
    void launcher.startImprove(skillId)
  }

  const data = useMemo(() => skills ?? [], [skills])
  const access = useResourceAccess('skill', data)
  const permissions = scopeError ?? access
  const scopeReady = !!userId && !!organizationId
  const canCreate = useCapability('cap_create_skill') && scopeReady

  const filteredSkills = useMemo(() => {
    return [
      ...filterSkillList(data, {
        kind: activeTab,
        state: stateFilter,
        query: normalizedSearch,
      }),
    ]
  }, [activeTab, data, normalizedSearch, stateFilter])

  function countSkills(tab: SkillTab): number {
    return filterSkillList(data, {
      kind: tab,
      state: stateFilter,
      query: normalizedSearch,
    }).length
  }

  function countStateSkills(state: SkillStateFilter): number {
    return filterSkillList(data, {
      kind: activeTab,
      state,
      query: normalizedSearch,
    }).length
  }

  const tabs = SKILL_TABS.map((value) => ({
    value,
    label: value === ALL_SKILL_FILTER ? t('typeFilter.all') : t(`typeFilter.${value}`),
    countLabel: t('count', { count: countSkills(value) }),
  }))

  const stateFilters = SKILL_STATE_FILTERS.map((value) => ({
    value,
    label: t(`stateFilter.${value}`),
    countLabel: t('count', { count: countStateSkills(value) }),
  }))

  const filtered = activeTab !== 'all' || stateFilter !== 'all' || !!normalizedSearch
  const isInitialEmpty =
    !isError && !isLoading && !!skills && !data.length && !filtered && !input.trim()

  if (createOpen && !canCreate) setCreateOpen(false)

  return (
    <ResourcePage
      pilot="skills"
      contentClassName="px-4 md:px-6"
      title={t('title')}
      description={t('description')}
      action={
        canCreate ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" onClick={() => openCreate('package')}>
              {t('studio.list.uploadPackage')}
            </Button>
            {!isInitialEmpty && (
              <Button data-primary-action="" onClick={() => openCreate('chat')}>
                <Plus className="size-4" />
                {t('new')}
              </Button>
            )}
          </div>
        ) : undefined
      }
    >
      <PermissionsLoadError error={permissions.error} onRetry={() => void permissions.refetch()} />
      {scopeReady && <SkillIntakes />}
      <ResourcePanel>
        {isInitialEmpty ? (
          <ResourcePanel.Body>
            <EmptyState
              icon={<BookOpen className="size-6" />}
              kind="first-use"
              title={t('empty.title')}
              description={t('empty.description')}
              className="bg-card/50"
              action={
                canCreate ? (
                  <Button data-primary-action="" onClick={() => openCreate('chat')}>
                    <Plus className="size-4" />
                    {t('firstSkill')}
                  </Button>
                ) : undefined
              }
            />
          </ResourcePanel.Body>
        ) : (
          <>
            <ResourcePanel.Toolbar>
              <SearchFilterBar
                value={input}
                onValueChange={setInput}
                onComposing={setComposing}
                searchLabel={t('searchPlaceholder')}
                placeholder={t('searchPlaceholder')}
                resetLabel={t('clearFilters')}
                onReset={filtered || input ? reset : undefined}
                actions={
                  <div
                    role="group"
                    aria-label={t('viewMode.label')}
                    className="flex flex-wrap gap-1.5"
                  >
                    {tabs.map((tab) => (
                      <Button
                        key={tab.value}
                        size="sm"
                        variant={tab.value === activeTab ? 'soft' : 'outline'}
                        aria-pressed={tab.value === activeTab}
                        onClick={() => update({ kind: tab.value })}
                      >
                        {tab.label} {tab.countLabel}
                      </Button>
                    ))}
                  </div>
                }
              />
              <SkillStateFilterChips
                ariaLabel={t('stateFilter.label')}
                value={stateFilter}
                filters={stateFilters}
                onValueChange={(state) => update({ state })}
              />
              {!isError && !isLoading && (
                <p className="text-sm text-muted-foreground" role="status">
                  {t('resultCount', { count: filteredSkills.length })}
                </p>
              )}
            </ResourcePanel.Toolbar>

            <ResourcePanel.Body className="bg-background/30">
              {isError ? (
                <ApiErrorState
                  error={error}
                  onRetry={isFetching ? undefined : () => void refetch()}
                />
              ) : isLoading ? (
                <p role="status">{t('loadingList')}</p>
              ) : !filteredSkills.length ? (
                <EmptyState
                  kind="no-results"
                  title={t('empty.filtered')}
                  description={t('changeFilters')}
                />
              ) : (
                <SkillListTable
                  key={JSON.stringify([activeTab, stateFilter, normalizedSearch])}
                  initialPage={view.page}
                  focusId={view.focusId}
                  remember={remember}
                  skills={filteredSkills}
                  isLoading={isLoading}
                  emptyTitle={t('empty.filtered')}
                  can={access.can}
                  onImprove={openBuilderImprove}
                  improvePending={launcher.pending}
                  onPublish={setPublishSkill}
                />
              )}
            </ResourcePanel.Body>
          </>
        )}
      </ResourcePanel>

      <SkillPageDialogs
        createOpen={createOpen}
        createTab={createTab}
        publishSkill={publishSkill}
        onCreateOpenChange={setCreateOpen}
        onCreated={(id) => openDetail(id)}
        onStartChat={openBuilderCreate}
        onPublishOpenChange={(open) => !open && setPublishSkill(null)}
      />
    </ResourcePage>
  )
}
