'use client'

import { useCanPublishMarketplace } from '@/components/marketplace/use-marketplace-publish'
import { createContext, useContext } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { Download, MoreHorizontal, Trash2, UploadCloud, UsersIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { getSkillExportUrl } from '@/lib/hooks/use-skills'
import type { Skill } from '@/lib/types/skill'

export type SkillPermissionCheck = (skill: Skill, permission: string) => boolean

export function canPublishSkill(skill: Skill): boolean {
  return (
    skill.is_owner !== false &&
    (!skill.publication_summary?.state || skill.publication_summary.state === 'not_published')
  )
}

export interface SkillRowActionHandlers {
  readonly remember?: (id: string, page: number) => void
  readonly can: SkillPermissionCheck
  readonly onImprove: (skillId: string) => void
  readonly improvePending: boolean
  readonly onPublish: (skill: Skill) => void
  readonly onDelete: (skill: Skill) => void
  readonly onShare: (skill: Skill) => void
}

export const SkillRowActionsContext = createContext<SkillRowActionHandlers | null>(null)

export function SkillName({ skill, page }: { skill: Skill; page: number }) {
  const handlers = useContext(SkillRowActionsContext)
  if (!handlers?.can(skill, 'can_view'))
    return <span className="text-sm font-medium">{skill.name}</span>
  return (
    <Link
      id={'skill-row-' + skill.id}
      href={'/skills/' + skill.id + '/source'}
      onClick={() => handlers.remember?.(skill.id, page)}
      className="inline-flex min-h-6 min-w-6 items-center break-all text-sm font-medium hover:underline pointer-coarse:min-h-11 pointer-coarse:min-w-11"
    >
      {skill.name}
    </Link>
  )
}

export function SkillRowActions({ skill }: { readonly skill: Skill }) {
  const handlers = useContext(SkillRowActionsContext)
  if (!handlers) throw new Error('SkillRowActions needs SkillRowActionsContext')
  const { can, onImprove, improvePending, onPublish, onDelete, onShare } = handlers
  const t = useTranslations('skill')
  const tSharing = useTranslations('sharing')
  const list = useTranslations('skill.studio.list')
  const router = useRouter()
  const canPublish = useCanPublishMarketplace()

  return (
    <div className="flex flex-wrap items-center justify-end gap-1">
      {skill.is_owner !== false && can(skill, 'can_edit') ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={improvePending}
          onClick={(event) => {
            event.stopPropagation()
            onImprove(skill.id)
          }}
          aria-label={list('rowImproveAria', { name: skill.name })}
        >
          {list('rowImprove')}
        </Button>
      ) : null}
      {can(skill, 'can_view') ? (
        <>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={(event) => {
              event.stopPropagation()
              router.push(`/skills/${skill.id}/evaluation`)
            }}
          >
            {list('rowEvaluation')}
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={(event) => {
              event.stopPropagation()
              router.push(`/skills/${skill.id}/versions`)
            }}
          >
            {list('rowVersions')}
          </Button>
        </>
      ) : null}
      {can(skill, 'can_view') && (
        <DropdownMenu>
          <DropdownMenuTrigger
            aria-label={list('rowMenuAria', { name: skill.name })}
            className="inline-flex size-8 items-center justify-center rounded-md hover:bg-muted"
            onClick={(event) => event.stopPropagation()}
          >
            <MoreHorizontal className="size-4" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onClick={() => router.push(`/skills/${skill.id}/source`)}>
              {list('rowViewSource')}
            </DropdownMenuItem>
            {can(skill, 'can_share') ? (
              <DropdownMenuItem onClick={() => onShare(skill)}>
                <UsersIcon className="size-4" />
                {tSharing('share')}
              </DropdownMenuItem>
            ) : null}
            {canPublish && canPublishSkill(skill) && can(skill, 'can_share') ? (
              <DropdownMenuItem onClick={() => onPublish(skill)}>
                <UploadCloud className="size-4" />
                {t('actions.publish')}
              </DropdownMenuItem>
            ) : null}
            {skill.kind === 'package' && can(skill, 'can_view') ? (
              <DropdownMenuItem
                render={
                  <a href={getSkillExportUrl(skill.id)} download aria-label={list('rowExport')} />
                }
              >
                <Download className="size-4" />
                {list('rowExport')}
              </DropdownMenuItem>
            ) : null}
            {can(skill, 'can_delete') ? (
              <DropdownMenuItem variant="destructive" onClick={() => onDelete(skill)}>
                <Trash2 className="size-4" />
                {list('rowDelete')}
              </DropdownMenuItem>
            ) : null}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </div>
  )
}
