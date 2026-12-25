'use client'

import { useMemo, useState } from 'react'
import Link from 'next/link'
import { FileCode2 } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Badge } from '@/components/ui/badge'
import { buttonVariants } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { useSkillRevisionFileContent, useSkillRevisionFiles } from '@/lib/hooks/use-skill-revisions'
import { cn } from '@/lib/utils'
import type {
  SkillRevisionDetail,
  SkillRevisionFilesResponse,
  SkillRevisionSummary,
} from '@/lib/types/skill-revision'

import {
  computeRevisionDiffLines,
  hasRevisionDiffChanges,
  type RevisionDiffLine,
} from './skill-revision-diff-lines'

const SKILL_MD = 'SKILL.md'

const MAX_DIFF_LINES = 5000

export function SkillRevisionDiffCard({
  skillId,
  revision,
  detail,
}: {
  readonly skillId: string
  readonly revision: SkillRevisionSummary
  readonly detail?: SkillRevisionDetail
}) {
  const t = useTranslations('skill.studio.versions')
  const pruned = Boolean(detail?.metadata_json?.snapshot_pruned)
  const parentRevisionId = detail?.parent_revision_id ?? null
  const contentEnabled = Boolean(detail) && !pruned
  const currentFiles = useSkillRevisionFiles(skillId, contentEnabled ? revision.id : null)
  const parentFiles = useSkillRevisionFiles(skillId, contentEnabled ? parentRevisionId : null)
  const [picked, setPicked] = useState<{ revisionId: string; path: string } | null>(null)
  const currentPaths = keptPaths(currentFiles.data)
  const parentPaths = parentRevisionId ? keptPaths(parentFiles.data) : []
  const recorded = changedPaths(detail)
  const paths = recorded.length
    ? recorded
    : [...new Set([SKILL_MD, ...(currentPaths ?? []), ...(parentPaths ?? [])])]
  const path = picked?.revisionId === revision.id ? picked.path : paths[0]
  const added = parentPaths !== undefined && !parentPaths.includes(path)
  const removed = currentPaths !== undefined && !currentPaths.includes(path)
  const current = useSkillRevisionFileContent(
    skillId,
    contentEnabled && currentPaths && !removed ? revision.id : null,
    path,
  )
  const parent = useSkillRevisionFileContent(
    skillId,
    contentEnabled && parentPaths && !added ? parentRevisionId : null,
    path,
  )

  return (
    <section
      className="space-y-2 rounded-lg border border-border/70 p-3"
      data-testid="revision-diff-card"
    >
      <div className="flex flex-wrap items-center gap-2">
        <FileCode2 className="size-4 text-muted-foreground" />
        <h3 className="text-sm font-semibold">{t('diffTitle')}</h3>
        {parentRevisionId === null && detail ? (
          <Badge variant="secondary" className="text-xs">
            {t('initialRevision')}
          </Badge>
        ) : null}
        <Link
          href={`/skills/${skillId}/source?revision=${revision.id}`}
          className={cn(buttonVariants({ variant: 'outline', size: 'sm' }), 'ml-auto')}
        >
          {t('viewRevisionSource')}
        </Link>
      </div>
      {!pruned && paths.length > 1 ? (
        <Select
          value={path}
          onValueChange={(next) => next && setPicked({ revisionId: revision.id, path: next })}
        >
          <SelectTrigger aria-label={t('diffFile')} className="max-w-full">
            <span className="truncate">{path}</span>
          </SelectTrigger>
          <SelectContent>
            {paths.map((item) => (
              <SelectItem key={item} value={item}>
                {item}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : null}
      <DiffBody
        path={path}
        pruned={pruned}
        detailLoaded={Boolean(detail)}
        currentText={removed ? '' : current.data?.content}
        currentError={currentFiles.isError || current.isError}
        currentLoading={currentFiles.isLoading || current.isLoading}
        parentText={added ? '' : parent.data?.content}
        parentError={parentFiles.isError || parent.isError}
        parentLoading={parentFiles.isLoading || parent.isLoading}
      />
    </section>
  )
}

function keptPaths(files: SkillRevisionFilesResponse | undefined): string[] | undefined {
  return files && !files.snapshot_pruned ? files.files.map((file) => file.path) : undefined
}

function changedPaths(detail: SkillRevisionDetail | undefined): string[] {
  return (detail?.changed_files ?? []).flatMap((file) =>
    file && typeof file === 'object' && 'path' in file && typeof file.path === 'string'
      ? [file.path]
      : [],
  )
}

function DiffBody({
  path,
  pruned,
  detailLoaded,
  currentText,
  currentError,
  currentLoading,
  parentText,
  parentError,
  parentLoading,
}: {
  readonly path: string
  readonly pruned: boolean
  readonly detailLoaded: boolean
  readonly currentText: string | undefined
  readonly currentError: boolean
  readonly currentLoading: boolean
  readonly parentText: string | undefined
  readonly parentError: boolean
  readonly parentLoading: boolean
}) {
  const t = useTranslations('skill.studio.versions')

  if (pruned) {
    return <DiffPlaceholder message={t('prunedPlaceholder')} />
  }
  if (!detailLoaded || currentLoading || parentLoading) {
    return <Skeleton className="h-24 w-full rounded-md" />
  }
  if (currentError || currentText === undefined) {
    return <DiffPlaceholder message={t('diffUnavailable', { path })} />
  }
  if (parentError || parentText === undefined) {
    return <DiffPlaceholder message={t('parentUnavailable')} />
  }

  return <DiffLines path={path} parentText={parentText} currentText={currentText} />
}

function DiffLines({
  path,
  parentText,
  currentText,
}: {
  readonly path: string
  readonly parentText: string
  readonly currentText: string
}) {
  const t = useTranslations('skill.studio.versions')
  const lines = useMemo(
    () => computeCappedRevisionDiffLines(parentText, currentText),
    [parentText, currentText],
  )
  if (lines === null) {
    return <DiffPlaceholder message={t('diffTooLarge')} />
  }
  if (!hasRevisionDiffChanges(lines)) {
    return <DiffPlaceholder message={t('noChanges', { path })} />
  }

  return (
    <pre className="max-h-96 overflow-auto rounded-md border border-border/60 bg-muted/30 p-2 font-mono text-xs">
      {lines.map((line, index) => (
        <DiffLineRow key={index} line={line} />
      ))}
    </pre>
  )
}

function DiffLineRow({ line }: { readonly line: RevisionDiffLine }) {
  const marker = line.type === 'added' ? '+' : line.type === 'removed' ? '-' : ' '
  return (
    <div
      className={cn(
        'whitespace-pre-wrap break-all px-1',
        line.type === 'added' && 'moldy-status-success moldy-status-soft',
        line.type === 'removed' && 'moldy-status-danger moldy-status-soft',
      )}
    >
      {marker} {line.text}
    </div>
  )
}

export function countInputLines(text: string): number {
  let count = 1
  for (let i = 0; i < text.length; i += 1) {
    if (text.charCodeAt(i) === 10) count += 1
  }
  return count
}

export function computeCappedRevisionDiffLines(
  parentText: string,
  currentText: string,
): readonly RevisionDiffLine[] | null {
  if (parentText === currentText) return []
  if (
    parentText !== '' &&
    currentText !== '' &&
    normalizeForIdentity(parentText) === normalizeForIdentity(currentText)
  ) {
    return []
  }
  if (
    countInputLines(parentText) > MAX_DIFF_LINES ||
    countInputLines(currentText) > MAX_DIFF_LINES
  ) {
    return null
  }
  const lines = computeRevisionDiffLines(parentText, currentText)
  return lines.length > MAX_DIFF_LINES ? null : lines
}

function normalizeForIdentity(text: string): string {
  const unified = text.includes('\r\n') ? text.split('\r\n').join('\n') : text
  return unified.endsWith('\n') ? unified : `${unified}\n`
}

function DiffPlaceholder({ message }: { readonly message: string }) {
  return (
    <div className="rounded-md border border-dashed p-4 text-center text-sm text-muted-foreground">
      {message}
    </div>
  )
}
