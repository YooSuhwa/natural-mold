'use client'

import { useMemo, useState, useEffect } from 'react'
import { useRouter } from 'next/navigation'
import type { RowSelectionState } from '@tanstack/react-table'
import { Trash2 } from 'lucide-react'
import { useTranslations, useLocale } from 'next-intl'
import { toast } from 'sonner'

import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { ResourceShareDialog } from '@/components/sharing/resource-share-dialog'
import { Button } from '@/components/ui/button'
import { DataTable } from '@/components/ui/data-table'
import { useAgents } from '@/lib/hooks/use-agents'
import { isSkillNotFoundError, useDeleteSkill } from '@/lib/hooks/use-skills'
import type { Skill } from '@/lib/types/skill'

import { buildSkillColumns } from './skill-list-columns'
import {
  SkillRowActions,
  SkillRowActionsContext,
  type SkillPermissionCheck,
} from './skill-row-actions'

const NAME_LIST_CAP = 8

function formatNameList(names: readonly string[], more: (count: number) => string): string {
  if (names.length <= NAME_LIST_CAP) return names.join(', ')
  return `${names.slice(0, NAME_LIST_CAP).join(', ')} ${more(names.length - NAME_LIST_CAP)}`
}

function getSkillName(skill: Skill) {
  return skill.name
}
export function SkillListTable({
  initialPage,
  focusId,
  remember,
  skills,
  isLoading,
  emptyTitle,
  can,
  onImprove,
  improvePending,
  onPublish,
}: {
  initialPage: number
  focusId: string | null
  remember: (id: string, page: number) => void
  readonly skills: Skill[]
  readonly isLoading: boolean
  readonly emptyTitle: string
  readonly can: SkillPermissionCheck
  readonly onImprove: (skillId: string) => void
  readonly improvePending: boolean
  readonly onPublish: (skill: Skill) => void
}) {
  const t = useTranslations('skill')
  const locale = useLocale()
  useEffect(() => {
    if (!focusId) return
    const id = requestAnimationFrame(() => document.getElementById('skill-row-' + focusId)?.focus())
    return () => cancelAnimationFrame(id)
  }, [focusId])
  const list = useTranslations('skill.studio.list')
  const router = useRouter()
  const removeSkill = useDeleteSkill()
  const [rowSelection, setRowSelection] = useState<RowSelectionState>({})
  const [selected, setSelected] = useState<Skill[]>([])
  const [pendingDeleteIds, setPendingDeleteIds] = useState<string[]>([])
  const [deleting, setDeleting] = useState(false)
  const pendingSkills = skills.filter((skill) => pendingDeleteIds.includes(skill.id))
  const [sharingId, setSharingId] = useState<string | null>(null)
  const sharingSkill = skills.find((skill) => skill.id === sharingId) ?? null
  if (pendingDeleteIds.length > 0 && pendingSkills.length === 0 && !deleting) {
    setPendingDeleteIds([])
  }

  function resetSelection() {
    setRowSelection({})
    setSelected([])
  }

  async function executeDelete() {
    if (pendingSkills.length === 0) {
      setPendingDeleteIds([])
      return
    }
    setDeleting(true)
    const failures: string[] = []
    for (const skill of pendingSkills) {
      try {
        await removeSkill.mutateAsync(skill.id)
      } catch (error) {
        if (!isSkillNotFoundError(error)) {
          failures.push(skill.name)
        }
      }
    }
    setDeleting(false)
    setPendingDeleteIds([])
    resetSelection()
    const deletedCount = pendingSkills.length - failures.length
    if (deletedCount > 0) {
      toast.success(list('deleteSuccess', { count: deletedCount }))
    }
    if (failures.length > 0) {
      toast.error(
        list('deletePartialFailure', {
          names: formatNameList(failures, (count) => list('moreNames', { count })),
        }),
      )
    }
  }

  const connectedTotal = pendingSkills.reduce((sum, skill) => sum + skill.used_by_count, 0)
  const pendingNames = formatNameList(
    pendingSkills.map((skill) => skill.name),
    (count) => list('moreNames', { count }),
  )
  const {
    data: agents,
    isLoading: agentsLoading,
    isError: agentsError,
  } = useAgents({
    enabled: pendingDeleteIds.length > 0 && connectedTotal > 0,
  })
  const pendingIdSet = new Set(pendingDeleteIds)
  const affectedAgentNames =
    connectedTotal > 0
      ? (agents ?? [])
          .filter((agent) => agent.skills?.some((brief) => pendingIdSet.has(brief.id)))
          .map((agent) => agent.name)
      : []

  const columns = useMemo(
    () => buildSkillColumns({ t, locale, actions: (skill) => <SkillRowActions skill={skill} /> }),
    [t, locale],
  )
  const handlers = useMemo(
    () => ({
      can,
      remember,
      onImprove,
      improvePending,
      onPublish,
      onDelete: (target: Skill) => setPendingDeleteIds([target.id]),
      onShare: (target: Skill) => setSharingId(target.id),
    }),
    [can, remember, onImprove, improvePending, onPublish, setSharingId],
  )

  return (
    <SkillRowActionsContext.Provider value={handlers}>
      <DataTable
        columns={columns}
        data={skills}
        loading={isLoading}
        pageSize={20}
        initialPage={initialPage}
        getRowLabel={getSkillName}
        compactRows
        enableRowSelection
        rowSelectionState={rowSelection}
        onRowSelectionStateChange={setRowSelection}
        onRowSelectionChange={setSelected}
        onRowClick={(skill) => {
          if (!can(skill, 'can_view')) return
          remember(skill.id, Math.floor(skills.indexOf(skill) / 20))
          router.push('/skills/' + skill.id + '/source')
        }}
        emptyTitle={emptyTitle}
        toolbar={
          selected.length > 0 ? (
            <div className="flex items-center gap-2" data-testid="skill-bulk-bar">
              <span className="text-xs text-muted-foreground">
                {list('selectedCount', { count: selected.length })}
              </span>
              <Button
                type="button"
                variant="destructive"
                size="sm"
                disabled={!selected.some((skill) => can(skill, 'can_delete'))}
                onClick={() =>
                  setPendingDeleteIds(
                    selected.filter((skill) => can(skill, 'can_delete')).map((skill) => skill.id),
                  )
                }
              >
                <Trash2 className="size-3.5" />
                {list('deleteSelected')}
              </Button>
              <Button type="button" variant="ghost" size="sm" onClick={resetSelection}>
                {list('clearSelection')}
              </Button>
            </div>
          ) : null
        }
      />

      <DeleteConfirmDialog
        open={pendingSkills.length > 0}
        onOpenChange={(open) => {
          if (!open && !deleting) setPendingDeleteIds([])
        }}
        title={list('bulkDeleteTitle', { count: pendingSkills.length })}
        description={
          connectedTotal > 0
            ? [
                list('bulkDeleteDescriptionConnected', {
                  names: pendingNames,
                  connected: connectedTotal,
                }),
                agentsLoading
                  ? list('affectedAgentsLoading')
                  : agentsError
                    ? list('affectedAgentsError')
                    : affectedAgentNames.length > 0
                      ? list('affectedAgents', {
                          names: formatNameList(affectedAgentNames, (count) =>
                            list('moreNames', { count }),
                          ),
                        })
                      : null,
              ]
                .filter(Boolean)
                .join('\n')
            : list('bulkDeleteDescription', { names: pendingNames })
        }
        confirmLabel={list('deleteSelected')}
        isPending={deleting}
        onConfirm={() => void executeDelete()}
      />
      {sharingSkill ? (
        <ResourceShareDialog
          resourceType="skill"
          resourceId={sharingSkill.id}
          resourceName={sharingSkill.name}
          open
          onOpenChange={(open) => !open && setSharingId(null)}
        />
      ) : null}
    </SkillRowActionsContext.Provider>
  )
}
