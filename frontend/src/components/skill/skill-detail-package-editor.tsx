'use client'

import { useConfirmDialog } from '@/components/shared/confirm-dialog'
import { useCallback, useMemo, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Skeleton } from '@/components/ui/skeleton'
import {
  useDeleteSkillFile,
  useSetSkillFile,
  useSkill,
  useSkillFiles,
} from '@/lib/hooks/use-skills'
import { useSettledError } from '@/lib/hooks/use-settled-error'
import { isSkillHeldError } from '@/lib/api/client'

import { FileEditorPane } from './skill-file-editor-pane'
import { isTextFile } from './skill-detail-file-utils'
import { SkillContentUnavailable } from './skill-content-unavailable'
import { SkillDetailPackageFooter } from './skill-detail-package-footer'
import { SkillDetailPackageSidebar } from './skill-detail-package-sidebar'
import type { SkillDetailTabRender } from './skill-detail-tab-shell'
import { useSkillFileRemoteCache } from './use-skill-file-remote-cache'
import { useRegisterUnsavedOrgDraft } from '@/lib/org-scope/unsaved-drafts'

export function PackageSkillEditor({
  children,
  skillId,
  readOnly = false,
}: {
  readonly children: SkillDetailTabRender
  readonly skillId: string
  readonly readOnly?: boolean
}) {
  const t = useTranslations('skill.detailDialog')
  const { ask, dialog } = useConfirmDialog(skillId)
  const { data: skill } = useSkill(skillId)
  const listing = useSkillFiles(skillId)
  const { data: files, refetch } = listing
  const error = useSettledError(listing)
  const setFile = useSetSkillFile(skillId)
  const deleteFile = useDeleteSkillFile(skillId)
  const fileEntries = useMemo(() => (files ?? []).filter((file) => !file.is_dir), [files])
  const [selectedPath, setSelectedPath] = useState<string | null>(null)
  const [drafts, setDrafts] = useState<Map<string, string>>(new Map())
  const [written, setWritten] = useState<Map<string, string>>(new Map())
  const [confirmingFileDelete, setConfirmingFileDelete] = useState(false)
  const [adding, setAdding] = useState(false)
  const [newPath, setNewPath] = useState('')
  const handleLoadError = useCallback(
    (cause: unknown) => {
      if (isSkillHeldError(cause)) void refetch()
      else
        toast.error(
          t('loadFailed', { message: cause instanceof Error ? cause.message : 'unknown' }),
        )
    },
    [t, refetch],
  )
  const held = isSkillHeldError(error)
  const own = selectedPath ? (drafts.get(selectedPath) ?? written.get(selectedPath)) : undefined
  const { remoteCache, setRemoteCache } = useSkillFileRemoteCache({
    skillId,
    cacheKey: skill?.content_hash,
    selectedPath: held ? null : selectedPath,
    onLoadError: handleLoadError,
  })

  if (selectedPath === null && fileEntries.length > 0) {
    const skillMd = fileEntries.find((file) => file.path.endsWith('SKILL.md'))
    setSelectedPath(skillMd?.path ?? fileEntries[0].path)
  }

  const remote = selectedPath
    ? (remoteCache.get(selectedPath) ?? written.get(selectedPath))
    : undefined
  const loadingFile =
    !!selectedPath && isTextFile(selectedPath) && own === undefined && remote === undefined
  const dirtyPaths = useMemo(() => new Set(drafts.keys()), [drafts])
  useRegisterUnsavedOrgDraft(dirtyPaths.size > 0)
  const isDirty = (path: string) => dirtyPaths.has(path)
  const currentContent = (selectedPath ? drafts.get(selectedPath) : undefined) ?? remote ?? ''
  const currentDirty = selectedPath ? isDirty(selectedPath) : false
  const isSkillMd = selectedPath?.endsWith('SKILL.md') ?? false

  async function selectFile(path: string) {
    if (path === selectedPath) return
    if (currentDirty) {
      const ok = await ask(t('discardConfirm', { path: selectedPath ?? '' }))
      if (!ok) return
      setDrafts((prev) => {
        const next = new Map(prev)
        if (selectedPath) next.delete(selectedPath)
        return next
      })
    }
    setSelectedPath(path)
    setConfirmingFileDelete(false)
  }

  function handleEdit(value: string) {
    if (!selectedPath) return
    setDrafts((prev) => {
      const next = new Map(prev)
      if (value === (remote ?? '')) {
        next.delete(selectedPath)
      } else {
        next.set(selectedPath, value)
      }
      return next
    })
  }

  async function handleSave() {
    if (!selectedPath || !currentDirty) return
    const value = drafts.get(selectedPath) ?? ''
    try {
      await setFile.mutateAsync({ path: selectedPath, content: value })
      setRemoteCache((prev) => new Map(prev).set(selectedPath, value))
      setWritten((prev) => new Map(prev).set(selectedPath, value))
      setDrafts((prev) => {
        const next = new Map(prev)
        next.delete(selectedPath)
        return next
      })
      toast.success(t('fileSaved', { path: selectedPath }))
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t('saveFailed'))
    }
  }

  async function handleDeleteFile() {
    if (!selectedPath) return
    try {
      await deleteFile.mutateAsync(selectedPath)
      setWritten((prev) => {
        const next = new Map(prev)
        next.delete(selectedPath)
        return next
      })
      setRemoteCache((prev) => {
        const next = new Map(prev)
        next.delete(selectedPath)
        return next
      })
      setDrafts((prev) => {
        const next = new Map(prev)
        next.delete(selectedPath)
        return next
      })
      toast.success(t('fileDeleted', { path: selectedPath }))
      setConfirmingFileDelete(false)
      setSelectedPath(null)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t('deleteFailed'))
    }
  }

  async function handleAddFile() {
    const trimmed = newPath.trim().replace(/^\/+/, '')
    if (!trimmed) {
      toast.error(t('pathRequired'))
      return
    }
    if (fileEntries.some((file) => file.path === trimmed)) {
      toast.error(t('fileExists'))
      return
    }
    try {
      await setFile.mutateAsync({ path: trimmed, content: '' })
      toast.success(t('fileCreated', { path: trimmed }))
      setNewPath('')
      setAdding(false)
      setRemoteCache((prev) => new Map(prev).set(trimmed, ''))
      setWritten((prev) => new Map(prev).set(trimmed, ''))
      setSelectedPath(trimmed)
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t('createFailed'))
    }
  }

  const unavailable = (
    <SkillContentUnavailable skillId={skillId} error={error} onRetry={() => void refetch()} />
  )
  if (!files) {
    return children({
      body: error ? unavailable : <Skeleton className="h-full min-h-96" />,
      footer: null,
    })
  }

  return children({
    sidebar: (
      <SkillDetailPackageSidebar
        readOnly={readOnly}
        files={files}
        selectedPath={selectedPath}
        dirtyCount={dirtyPaths.size}
        adding={adding}
        newPath={newPath}
        addPending={setFile.isPending}
        onSelect={selectFile}
        onToggleAdding={() => setAdding((value) => !value)}
        onNewPathChange={setNewPath}
        onAddFile={handleAddFile}
        onCancelAdd={() => {
          setAdding(false)
          setNewPath('')
        }}
      />
    ),
    sidebarClassName: 'w-64',
    body:
      held && own === undefined ? (
        <>
          {dialog}
          {unavailable}
        </>
      ) : (
        <>
          {dialog}
          <FileEditorPane
            skillId={skillId}
            selectedPath={selectedPath}
            currentContent={currentContent}
            currentDirty={currentDirty}
            isSkillMd={isSkillMd}
            loadingFile={loadingFile}
            confirmingFileDelete={confirmingFileDelete}
            deletePending={deleteFile.isPending}
            onEdit={handleEdit}
            onAskDelete={() => setConfirmingFileDelete(true)}
            onCancelDelete={() => setConfirmingFileDelete(false)}
            onConfirmDelete={handleDeleteFile}
          />
        </>
      ),
    bodyClassName: 'flex flex-col gap-3 py-4',
    footer: (
      <SkillDetailPackageFooter
        savePending={setFile.isPending}
        saveDisabled={!currentDirty || setFile.isPending}
        sizeBytes={skill?.size_bytes ?? 0}
        version={skill?.version ?? null}
        usedByCount={skill?.used_by_count ?? 0}
        onSave={handleSave}
      />
    ),
  })
}
